"""Website chat + shared vacancy API, answered by the same brain as WhatsApp."""

import logging
import re
import time
from collections import defaultdict, deque

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.ai import generate_reply
from app.config import Settings, get_settings
from app.crm import find_phone_in_text, normalize_phone, record_inquiry
from app.database import SessionLocal, get_or_create_conversation, get_recent_messages, save_message
from app.listings import load_live_listings
from app.handover import team_alert_text
from app.intake import finish, handle_intake, tenant_menu_for
from app.models import Lead, TenantRequest
from app.reply_layer import ReplyPayload
from app.request_tracking import department_alert_text, get_setting
from app.whatsapp import send_text_message_sync

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

# Simple in-memory rate limit (per IP): enough to stop abuse of the public endpoint.
_HITS: dict[str, deque] = defaultdict(deque)
RATE_LIMIT = 20  # requests
RATE_WINDOW = 60  # seconds


def _rate_limit(request: Request) -> None:
    ip = (request.headers.get("fly-client-ip") or request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    ip = ip or (request.client.host if request.client else "unknown")
    now = time.time()
    hits = _HITS[ip]
    while hits and now - hits[0] > RATE_WINDOW:
        hits.popleft()
    if len(hits) >= RATE_LIMIT:
        raise HTTPException(status_code=429, detail="Too many messages, please wait a minute.")
    hits.append(now)


def _session_key(session_id: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9]", "", session_id or "")[:24]
    if len(clean) < 8:
        raise HTTPException(status_code=400, detail="Invalid session_id")
    return f"web:{clean}"


class ChatIn(BaseModel):
    session_id: str = Field(..., max_length=64)
    message: str = Field(..., min_length=1, max_length=1500)
    name: str | None = Field(None, max_length=120)
    phone: str | None = Field(None, max_length=32)


class CallbackIn(BaseModel):
    session_id: str = Field(..., max_length=64)
    name: str = Field(..., min_length=1, max_length=120)
    phone: str = Field(..., min_length=7, max_length=32)
    interest: str | None = Field(None, max_length=300)


WEBSITE_WHATSAPP = "+966 59 202 8028"
PHONE_ASK = {
    "ar": "فضلاً اكتب رقم جوالك ليتواصل معك الفريق.",
    "en": "Please type your mobile number so the team can reach you.",
}
PHONE_THANKS = {
    "ar": "✅ وصلنا رقمك وسيتواصل معك فريق التأجير قريباً.",
    "en": "✅ Got your number. Our leasing team will contact you soon.",
}


def _alert_team_sync(settings: Settings, name: str | None, phone: str | None, handover: dict, lead_id: int | None) -> None:
    team = re.sub(r"\D", "", settings.handover_phone)
    if not team:
        return
    try:
        send_text_message_sync(settings, team, team_alert_text(settings, channel="website", name=name, phone=phone,
                                                               handover=handover, lead_id=lead_id))
    except Exception:
        logger.warning("Could not alert the leasing team about a website visitor (24-hour window?)")


def _alert_department_sync(settings: Settings, request_id: int) -> None:
    db = SessionLocal()
    try:
        number = re.sub(r"\D", "", get_setting(db, "department_phone"))
        item = db.get(TenantRequest, request_id)
        body = department_alert_text(settings, item) if number and item else None
    finally:
        db.close()
    if body:
        try:
            send_text_message_sync(settings, number, body)
        except Exception:
            logger.warning("Could not alert the department about request %s (24-hour window?)", request_id)


@router.post("/chat")
def chat(body: ChatIn, request: Request, background: BackgroundTasks, settings: Settings = Depends(get_settings)) -> dict:
    _rate_limit(request)
    key = _session_key(body.session_id)
    text = body.message.strip()
    db = SessionLocal()
    try:
        conversation = get_or_create_conversation(db, key, body.name)
        phone = normalize_phone(body.phone) or find_phone_in_text(text)
        if phone:
            conversation.contact_phone = phone
        save_message(db, key, "user", text)
        db.flush()

        # Once the chat reached a menu step (tenant request, thank-you, main menu) the same menu as WhatsApp answers.
        ai_lang = None
        if conversation.intake_stage not in {None, "done"}:
            lang = conversation.pref_lang if conversation.pref_lang in {"ar", "en"} else "ar"
            lead = db.scalar(select(Lead).where(Lead.contact_key == key))
            if conversation.intake_stage == "closing" and conversation.intake_role != "tenant" and phone and lead is not None:
                # They sent their number after the hand-over: pass it on.
                record_inquiry(db, settings, contact_key=key, channel="website", phone=phone, conversation=conversation)
                units = [f"{lead.interest_unit} — {lead.interest_building}"] if lead.interest_unit else []
                handover = {"units": units, "reason": "wants_to_rent", "summary": f"أرسل رقم جواله بعد التحويل: +{phone}"}
                reply = finish(conversation, PHONE_THANKS[lang], lang)
                save_message(db, key, "assistant", reply)
                db.commit()
                background.add_task(_alert_team_sync, settings, lead.name, phone, handover, lead.id)
                return {"reply": reply, "images": [], "videos": []}
            menu = handle_intake(db, settings, conversation, key, text)
            if menu is not None and menu.ai_question:
                text, ai_lang, menu = menu.ai_question, conversation.pref_lang, None
            if menu is not None:
                save_message(db, key, "assistant", menu.text)
                db.commit()
                if menu.request_id:
                    background.add_task(_alert_department_sync, settings, menu.request_id)
                return {"reply": menu.text, "images": [], "videos": []}

        history = get_recent_messages(db, key, limit=24)
        db.commit()  # release the database before the AI call, or other customers get no answer
        try:
            payload = generate_reply(settings, history[:-1], text, conversation, False, "website", ai_lang)
        except Exception:
            # AI temporarily unavailable: still answer politely and keep the lead.
            logger.exception("AI reply failed for website chat")
            ar = bool(re.search(r"[\u0600-\u06FF]", text))
            payload = ReplyPayload(
                text=(f"عذراً، لم أتمكن من الإجابة الآن. يسعد فريقنا بخدمتك على واتساب {WEBSITE_WHATSAPP}"
                      if ar else f"Sorry, I couldn't answer just now. Our team can help on WhatsApp {WEBSITE_WHATSAPP}"),
            )
        reply = payload.text
        lang = conversation.pref_lang if conversation.pref_lang in {"ar", "en"} else "ar"
        images = payload.image_urls + [a["url"] for a in payload.attachments if a["kind"] == "image"]
        for item in payload.attachments:  # floor plans as links the visitor can open
            reply += f"\n📐 {item['filename']}: {item['url']}"
        if payload.tenant_switch:
            # Existing tenant writing on the website: the request is saved at once, then the same steps as WhatsApp.
            reply = f"{reply}\n\n{tenant_menu_for(db, conversation, key, text)}".strip()
            save_message(db, key, "assistant", reply)
            db.commit()
            return {"reply": reply, "images": images, "videos": payload.video_urls}
        if payload.handover:
            if not conversation.contact_phone:
                reply += f"\n\n{PHONE_ASK[lang]}"
            reply = finish(conversation, reply, lang)
        save_message(db, key, "assistant", reply)
        notes = []
        if payload.profile_note:
            notes.append(f"معلومات العميل: {payload.profile_note}")
        if payload.handover:
            notes.append("تم التحويل لفريق التأجير" + (f": {payload.handover.get('summary')}" if payload.handover.get("summary") else ""))
        lead = record_inquiry(
            db,
            settings,
            contact_key=key,
            channel="website",
            text=text,
            phone=phone or conversation.contact_phone,
            name=body.name or conversation.customer_name,
            conversation=conversation,
            escalated=bool(payload.escalated),
            note="\n".join(notes) or None,
        )
        db.flush()
        lead_id, lead_name, lead_phone = lead.id, lead.name, lead.phone
        db.commit()
        if payload.handover:
            background.add_task(_alert_team_sync, settings, lead_name, lead_phone, payload.handover, lead_id)
        return {"reply": reply, "images": images, "videos": payload.video_urls}
    except HTTPException:
        raise
    except Exception:
        db.rollback()
        logger.exception("website chat failed")
        raise HTTPException(status_code=500, detail="chat failed")
    finally:
        db.close()


@router.post("/chat/callback")
def callback(body: CallbackIn, request: Request, settings: Settings = Depends(get_settings)) -> dict:
    """'Call me back' form in the website chat: saves the visitor as a lead with their number."""
    _rate_limit(request)
    key = _session_key(body.session_id)
    phone = normalize_phone(body.phone)
    if not phone or len(phone) < 9:
        raise HTTPException(status_code=400, detail="Invalid phone")
    db = SessionLocal()
    try:
        conversation = get_or_create_conversation(db, key, body.name)
        record_inquiry(
            db,
            settings,
            contact_key=key,
            channel="website",
            phone=phone,
            name=body.name,
            conversation=conversation,
            interest=body.interest,
            note="طلب اتصال من الموقع" + (f": {body.interest}" if body.interest else ""),
        )
        db.commit()
        return {"ok": True}
    finally:
        db.close()


@router.get("/vacancies")
def vacancies(settings: Settings = Depends(get_settings)) -> dict:
    """Live vacancy list (the same file WhatsApp uses) for the website or other tools."""
    rows = load_live_listings(settings)
    keep = [
        "id", "building_ar", "building_en", "city", "district_ar", "district_en", "unit_ar",
        "type", "type_ar", "area_sqm", "bedrooms", "bathrooms", "rent_annual", "price_note",
        "payment_schedule",
    ]
    return {"count": len(rows), "units": [{k: r.get(k) for k in keep} for r in rows]}
