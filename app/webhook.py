import logging
import re

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from app.ai import generate_reply, should_escalate
from app.crm import record_inquiry
from app.intake import handle_intake
from app.config import Settings, get_settings
from app.database import (
    SessionLocal,
    get_or_create_conversation,
    get_recent_messages,
    save_message,
)
from app.whatsapp import (
    extract_incoming_messages,
    send_image_message,
    send_text_message,
    send_video_message,
    verify_signature,
)

logger = logging.getLogger(__name__)
router = APIRouter()


async def notify_leasing_team(settings: Settings, wa_id: str, name: str | None, handover: dict) -> None:
    """Tell the leasing team's WhatsApp number that a customer chose a unit.

    WhatsApp only delivers this free-text message if the leasing number has
    messaged the business number in the last 24 hours. Either way the lead is
    saved in the CRM and the customer has a direct link to the team."""
    team = re.sub(r"\D", "", settings.handover_phone)
    if not team or team == re.sub(r"\D", "", wa_id):
        return
    body = (
        "🔔 عميل مهتم بالاستئجار\n"
        f"الاسم: {name or 'غير معروف'}\n"
        f"الرقم: +{wa_id}\n\n"
        f"الوحدة:\n{handover.get('unit', '')}\n\n"
        f"للرد على العميل: https://wa.me/{wa_id}"
    )
    try:
        await send_text_message(settings, team, body)
    except Exception:
        logger.warning("Could not notify leasing team %s about %s (24-hour window?)", team, wa_id)


async def process_incoming_message(settings: Settings, incoming: dict) -> None:
    wa_id = incoming["wa_id"]
    text = incoming["text"]
    wa_message_id = incoming.get("wa_message_id")
    is_welcome = incoming.get("event") == "request_welcome"
    media_id = incoming.get("media_id")

    if not text and not is_welcome and not media_id:
        return

    db = SessionLocal()
    try:
        conversation = get_or_create_conversation(db, wa_id, incoming.get("customer_name"))
        # Welcome events have no user-typed body; still persist a marker for history/dedupe.
        user_text = text if text else ("📷 صورة" if media_id else "السلام عليكم")
        saved = save_message(db, wa_id, "user", user_text, wa_message_id=wa_message_id)
        if saved is None:
            db.commit()
            return

        # Welcome menu: language → tenant / renter → ...
        menu_reply = handle_intake(db, settings, conversation, wa_id, text, media_id=media_id, is_welcome=is_welcome)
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
            return
        if media_id and not text:
            db.commit()
            return

        escalate = (not is_welcome) and (
            should_escalate(user_text, settings) or conversation.status == "human"
        )
        if escalate and conversation.status != "human":
            conversation.status = "human"

        history = get_recent_messages(db, wa_id, limit=20)
        payload = generate_reply(
            settings, history[:-1], user_text, conversation, force_escalation=escalate
        )

        save_message(db, wa_id, "assistant", payload.text)
        try:
            record_inquiry(
                db,
                settings,
                contact_key=wa_id,
                channel="whatsapp",
                text=None if is_welcome else user_text,
                phone=wa_id,
                name=incoming.get("customer_name"),
                conversation=conversation,
                escalated=bool(getattr(payload, "escalated", False)) or escalate,
            )
        except Exception:
            logger.exception("CRM lead update failed for %s", wa_id)
        db.commit()

        for video_url in getattr(payload, "video_urls", None) or []:
            try:
                await send_video_message(settings, wa_id, video_url)
            except Exception:
                logger.exception("Failed to send video %s to %s", video_url, wa_id)

        for image_url in payload.image_urls:
            try:
                await send_image_message(settings, wa_id, image_url)
            except Exception:
                logger.exception("Failed to send image %s to %s", image_url, wa_id)

        await send_text_message(settings, wa_id, payload.text)

        handover = getattr(payload, "handover", None)
        if handover and settings.handover_phone:
            await notify_leasing_team(settings, wa_id, incoming.get("customer_name"), handover)
    except Exception:
        logger.exception("Failed to process message from %s", wa_id)
        db.rollback()
    finally:
        db.close()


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
