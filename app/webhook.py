import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from app.ai import generate_reply, should_escalate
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
    verify_signature,
)

logger = logging.getLogger(__name__)
router = APIRouter()


async def process_incoming_message(settings: Settings, incoming: dict) -> None:
    wa_id = incoming["wa_id"]
    text = incoming["text"]
    wa_message_id = incoming.get("wa_message_id")

    if not text:
        return

    db = SessionLocal()
    try:
        conversation = get_or_create_conversation(db, wa_id, incoming.get("customer_name"))
        saved = save_message(db, wa_id, "user", text, wa_message_id=wa_message_id)
        if saved is None:
            db.commit()
            return

        escalate = should_escalate(text, settings) or conversation.status == "human"
        if escalate and conversation.status != "human":
            conversation.status = "human"

        history = get_recent_messages(db, wa_id, limit=20)
        payload = generate_reply(settings, history[:-1], text, conversation, force_escalation=escalate)

        save_message(db, wa_id, "assistant", payload.text)
        db.commit()

        for image_url in payload.image_urls:
            try:
                await send_image_message(settings, wa_id, image_url)
            except Exception:
                logger.exception("Failed to send image %s to %s", image_url, wa_id)

        await send_text_message(settings, wa_id, payload.text)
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
