import asyncio
import logging
import re
from datetime import timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai import generate_reply
from app.crm import record_inquiry
from app.handover import team_alert_text
from app.intake import TEXT, finish, handle_intake, tenant_menu_for
from app.models import Conversation, Message, TenantRequest
from app.request_tracking import department_alert_text, get_setting
from app.timeutil import utcnow
from app.config import Settings, get_settings
from app.database import (
    SessionLocal,
    get_or_create_conversation,
    get_recent_messages,
    save_message,
)
from app.whatsapp import (
    extract_incoming_messages,
    send_document_message,
    send_image_message,
    send_text_message,
    send_video_message,
    transcribe_voice_note,
    verify_signature,
)

logger = logging.getLogger(__name__)
router = APIRouter()


_customer_locks: dict[str, asyncio.Lock] = {}


def _lock_for(wa_id: str) -> asyncio.Lock:
    """One message at a time per customer, so quick bursts get answers in order (no overlapping replies)."""
    lock = _customer_locks.get(wa_id)
    if lock is None:
        if len(_customer_locks) > 5000:
            _customer_locks.clear()
        lock = _customer_locks[wa_id] = asyncio.Lock()
    return lock


async def notify_leasing_team(settings: Settings, wa_id: str | None, name: str | None, handover: dict,
                              lead_id: int | None = None, channel: str = "whatsapp") -> None:
    """Alert the leasing team's WhatsApp number about a handed-over customer.

    WhatsApp only delivers this free-text message if the leasing number has
    messaged the business number in the last 24 hours. Either way the lead is
    saved in the CRM and the customer has a direct link to the team."""
    team = re.sub(r"\D", "", settings.handover_phone)
    if not team or (wa_id and team == re.sub(r"\D", "", wa_id)):
        return
    body = team_alert_text(settings, channel=channel, name=name, phone=wa_id, handover=handover, lead_id=lead_id)
    try:
        await send_text_message(settings, team, body)
    except Exception:
        logger.warning("Could not alert the leasing team about %s (24-hour window?)", wa_id)


async def notify_department(settings: Settings, request_id: int) -> None:
    """Alert the maintenance / tenant-services number set in the CRM (if any) about a new request."""
    db = SessionLocal()
    try:
        number = re.sub(r"\D", "", get_setting(db, "department_phone"))
        item = db.get(TenantRequest, request_id)
        body = department_alert_text(settings, item) if number and item else None
    finally:
        db.close()
    if body:
        try:
            await send_text_message(settings, number, body)
        except Exception:
            logger.warning("Could not alert the department about request %s (24-hour window?)", request_id)


async def end_idle_chats(settings: Settings) -> int:
    """End chats whose customer didn't answer the thank-you message (no main menu asked for)."""
    cutoff = utcnow() - timedelta(minutes=settings.closing_minutes)
    db = SessionLocal()
    try:
        ids = list(db.scalars(select(Conversation.wa_id).where(
            Conversation.intake_stage == "closing", Conversation.closing_at < cutoff).limit(100)))
    finally:
        db.close()
    ended = 0
    for wa_id in ids:
        async with _lock_for(wa_id):
            db = SessionLocal()
            try:
                conversation = db.scalar(select(Conversation).where(Conversation.wa_id == wa_id))
                if not conversation or conversation.intake_stage != "closing" or not conversation.closing_at or conversation.closing_at >= cutoff:
                    continue  # they wrote again in the meantime
                recent = utcnow() - conversation.closing_at < timedelta(hours=23)
                conversation.intake_stage = "closed"
                lang = conversation.pref_lang if conversation.pref_lang in {"ar", "en"} else "ar"
                tell = wa_id.isdigit() and recent
                if tell:
                    save_message(db, wa_id, "assistant", TEXT["ended"][lang])
                db.commit()
                ended += 1
                if tell:
                    await send_text_message(settings, wa_id, TEXT["ended"][lang])
            except Exception:
                logger.exception("Could not end the chat with %s", wa_id)
                db.rollback()
            finally:
                db.close()
    return ended


async def idle_chat_loop(settings: Settings) -> None:
    while True:
        await asyncio.sleep(30)
        try:
            await end_idle_chats(settings)
        except Exception:
            logger.exception("Ending idle chats failed; will try again")


def _idle_hours(db, wa_id: str) -> float | None:
    last = db.scalar(select(Message.created_at).where(Message.wa_id == wa_id).order_by(Message.created_at.desc()).limit(1))
    if not last:
        return None
    return max(0.0, (utcnow() - last).total_seconds() / 3600)


async def process_incoming_message(settings: Settings, incoming: dict) -> None:
    async with _lock_for(incoming["wa_id"]):
        await _process(settings, incoming)


async def _process(settings: Settings, incoming: dict) -> None:
    wa_id = incoming["wa_id"]
    text = incoming["text"]
    wa_message_id = incoming.get("wa_message_id")
    is_welcome = incoming.get("event") == "request_welcome"
    media_id = incoming.get("media_id")
    is_voice = incoming.get("event") == "audio"

    if not text and not is_welcome and not media_id:
        return

    db = SessionLocal()
    sent_reply = False
    try:
        conversation = get_or_create_conversation(db, wa_id, incoming.get("customer_name"))
        idle = _idle_hours(db, wa_id)
        logger.info("WA in %s stage=%s role=%s event=%s text=%r", wa_id, conversation.intake_stage,
                    conversation.intake_role, incoming.get("event"), (text or "")[:60])

        db.commit()  # never hold the database during a slow step, or other customers get no answer

        # Voice notes → text, then handled like a typed message.
        if is_voice and media_id:
            transcript = await transcribe_voice_note(settings, media_id)
            if not transcript:
                if save_message(db, wa_id, "user", "🎤 رسالة صوتية", wa_message_id=wa_message_id) is None:
                    db.commit()
                    return
                lang = conversation.pref_lang if conversation.pref_lang in {"ar", "en"} else "ar"
                sorry = ("عذراً، ما قدرت أسمع الرسالة الصوتية 🙏 ممكن تكتب طلبك؟" if lang == "ar"
                         else "Sorry, I couldn't hear that voice note 🙏 Could you type your request?")
                save_message(db, wa_id, "assistant", sorry)
                db.commit()
                await send_text_message(settings, wa_id, sorry)
                return
            text, media_id = transcript, None

        # Welcome events have no user-typed body; still persist a marker for history/dedupe.
        if is_voice:
            user_text = f"🎤 {text}"
        else:
            user_text = text if text else ("📎 مرفق" if media_id else "السلام عليكم")
        saved = save_message(db, wa_id, "user", user_text, wa_message_id=wa_message_id)
        if saved is None:
            db.commit()
            return

        # Welcome menu: language → tenant / renter → ...
        menu_reply = handle_intake(db, settings, conversation, wa_id, text, media_id=media_id,
                                   is_welcome=is_welcome, idle_hours=idle)
        ai_lang = None
        if menu_reply is not None and menu_reply.ai_question:
            # Language just chosen: answer the question they asked in their first message.
            text, ai_lang, menu_reply = menu_reply.ai_question, conversation.pref_lang, None
        if menu_reply is not None:
            save_message(db, wa_id, "assistant", menu_reply.text)
            if conversation.intake_role == "renter":
                try:
                    record_inquiry(db, settings, contact_key=wa_id, channel="whatsapp",
                                   text=text if text and not text.isdigit() else None, phone=wa_id,
                                   name=incoming.get("customer_name"), conversation=conversation)
                except Exception:
                    logger.exception("CRM lead update failed for %s", wa_id)
            db.commit()
            await send_text_message(settings, wa_id, menu_reply.text)
            sent_reply = True
            logger.info("WA out %s menu stage=%s", wa_id, conversation.intake_stage)
            if menu_reply.request_id:
                await notify_department(settings, menu_reply.request_id)
            return
        if media_id and not text:
            db.commit()
            return

        history = get_recent_messages(db, wa_id, limit=24)
        db.commit()  # release the database before the AI call
        # The AI call is slow (seconds): run it off the event loop so other customers aren't blocked.
        payload = await asyncio.to_thread(
            generate_reply, settings, history[:-1], text, conversation, False, "whatsapp", ai_lang
        )

        reply_text = payload.text
        if payload.tenant_switch:
            menu_text = tenant_menu_for(db, conversation, wa_id, text)
            reply_text = f"{reply_text}\n\n{menu_text}".strip() if reply_text else menu_text
        elif payload.handover:
            lang = conversation.pref_lang if conversation.pref_lang in {"ar", "en"} else "ar"
            reply_text = finish(conversation, reply_text, lang)

        save_message(db, wa_id, "assistant", reply_text)
        lead = None
        notes = []
        if payload.profile_note:
            notes.append(f"معلومات العميل: {payload.profile_note}")
        if payload.handover:
            notes.append("تم التحويل لفريق التأجير" + (f": {payload.handover.get('summary')}" if payload.handover.get("summary") else ""))
        try:
            lead = None if payload.tenant_switch else record_inquiry(
                db,
                settings,
                contact_key=wa_id,
                channel="whatsapp",
                text=None if is_welcome else (text if ai_lang else user_text),
                phone=wa_id,
                name=incoming.get("customer_name"),
                conversation=conversation,
                escalated=bool(payload.escalated),
                note="\n".join(notes) or None,
            )
            db.flush()
        except Exception:
            logger.exception("CRM lead update failed for %s", wa_id)
        db.commit()

        for video_url in payload.video_urls or []:
            try:
                await send_video_message(settings, wa_id, video_url)
            except Exception:
                logger.exception("Failed to send video %s to %s", video_url, wa_id)

        for image_url in payload.image_urls or []:
            try:
                await send_image_message(settings, wa_id, image_url)
            except Exception:
                logger.exception("Failed to send image %s to %s", image_url, wa_id)

        for item in payload.attachments or []:  # floor plans
            try:
                if item["kind"] == "document":
                    await send_document_message(settings, wa_id, item["url"], item["filename"])
                else:
                    await send_image_message(settings, wa_id, item["url"])
            except Exception:
                logger.exception("Failed to send floor plan %s to %s", item.get("filename"), wa_id)

        await send_text_message(settings, wa_id, reply_text)
        sent_reply = True
        logger.info("WA out %s ai handover=%s tools=%s", wa_id, bool(payload.handover), "tenant" if payload.tenant_switch else "")

        if payload.handover and settings.handover_phone:
            await notify_leasing_team(settings, wa_id, conversation.customer_name or incoming.get("customer_name"),
                                      payload.handover, lead_id=getattr(lead, "id", None))
    except Exception:
        logger.exception("Failed to process message from %s (text=%r)", wa_id, (text or "")[:80])
        db.rollback()
        if not sent_reply:
            await _send_apology(settings, wa_id)
    finally:
        db.close()


async def _send_apology(settings: Settings, wa_id: str) -> None:
    """Something broke: never leave the customer without an answer."""
    digits = re.sub(r"\D", "", settings.handover_phone)
    text = (
        "عذراً، حدث خلل بسيط ولم أتمكن من معالجة رسالتك 🙏 فضلاً أعد إرسالها، أو أرسل 0 للقائمة الرئيسية.\n"
        f"وللتواصل مع فريقنا مباشرة: https://wa.me/{digits}\n\n"
        "Sorry, something went wrong. Please send your message again, or 0 for the main menu."
    )
    try:
        await send_text_message(settings, wa_id, text)
    except Exception:
        logger.exception("Could not send the apology to %s", wa_id)


@router.get("/webhook/whatsapp")
async def verify_webhook(
    request: Request,
    settings: Settings = Depends(get_settings),
):
    params = request.query_params
    if (
        params.get("hub.mode") == "subscribe"
        and params.get("hub.verify_token") == settings.whatsapp_verify_token
    ):
        return Response(content=params.get("hub.challenge", ""), media_type="text/plain")
    raise HTTPException(status_code=403, detail="Verification failed")


@router.post("/webhook/whatsapp")
async def receive_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    settings: Settings = Depends(get_settings),
):
    body = await request.body()
    signature = request.headers.get("X-Hub-Signature-256")

    if not verify_signature(body, signature, settings.whatsapp_app_secret):
        raise HTTPException(status_code=403, detail="Invalid signature")

    payload = await request.json()
    for incoming in extract_incoming_messages(payload):
        background_tasks.add_task(process_incoming_message, settings, incoming)

    return {"status": "ok"}
