import hashlib
import hmac
import logging
import time

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

GRAPH_API_BASE = "https://graph.facebook.com/v21.0"

# Ignore Meta retries / delayed deliveries older than this.
MAX_INBOUND_AGE_SECONDS = 15 * 60


def verify_signature(payload: bytes, signature_header: str | None, app_secret: str) -> bool:
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), payload, hashlib.sha256).hexdigest()
    received = signature_header.removeprefix("sha256=")
    return hmac.compare_digest(expected, received)


async def send_text_message(settings: Settings, to: str, body: str) -> None:
    url = f"{GRAPH_API_BASE}/{settings.whatsapp_phone_number_id}/messages"
    headers = {
        "Authorization": f"Bearer {settings.whatsapp_access_token}",
        "Content-Type": "application/json",
    }
    payload = {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "text",
        "text": {"body": body},
    }

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(url, headers=headers, json=payload)
        if response.is_error:
            logger.error("WhatsApp send failed: %s %s", response.status_code, response.text)
            response.raise_for_status()


async def send_image_message(settings: Settings, to: str, image_url: str, caption: str | None = None) -> None:
    url = f"{GRAPH_API_BASE}/{settings.whatsapp_phone_number_id}/messages"
    headers = {
        "Authorization": f"Bearer {settings.whatsapp_access_token}",
        "Content-Type": "application/json",
    }
    image: dict = {"link": image_url}
    if caption:
        image["caption"] = caption
    payload = {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "image",
        "image": image,
    }

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(url, headers=headers, json=payload)
        if response.is_error:
            logger.error("WhatsApp image send failed: %s %s", response.status_code, response.text)
            response.raise_for_status()


async def send_video_message(settings: Settings, to: str, video_url: str, caption: str | None = None) -> None:
    url = f"{GRAPH_API_BASE}/{settings.whatsapp_phone_number_id}/messages"
    headers = {
        "Authorization": f"Bearer {settings.whatsapp_access_token}",
        "Content-Type": "application/json",
    }
    video: dict = {"link": video_url}
    if caption:
        video["caption"] = caption
    payload = {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "video",
        "video": video,
    }

    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(url, headers=headers, json=payload)
        if response.is_error:
            logger.error("WhatsApp video send failed: %s %s", response.status_code, response.text)
            response.raise_for_status()


def extract_incoming_messages(payload: dict) -> list[dict]:
    messages: list[dict] = []
    now = int(time.time())

    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            contacts = {c.get("wa_id"): c.get("profile", {}).get("name") for c in value.get("contacts", [])}

            for message in value.get("messages", []):
                msg_type = message.get("type")
                wa_id = message.get("from")
                if not wa_id:
                    continue

                # Drop stale deliveries (Meta retries hours later would otherwise
                # look like the bot messaging "for no reason").
                raw_ts = message.get("timestamp")
                try:
                    ts = int(raw_ts) if raw_ts is not None else now
                except (TypeError, ValueError):
                    ts = now
                if now - ts > MAX_INBOUND_AGE_SECONDS:
                    logger.info(
                        "Skipping stale inbound message %s from %s (age=%ss)",
                        message.get("id"),
                        wa_id,
                        now - ts,
                    )
                    continue

                # First-time chat open (Conversational Components → Welcome Message).
                if msg_type == "request_welcome":
                    messages.append(
                        {
                            "wa_id": wa_id,
                            "wa_message_id": message.get("id"),
                            "customer_name": contacts.get(wa_id),
                            "text": "السلام عليكم",
                            "event": "request_welcome",
                        }
                    )
                    continue

                if msg_type != "text":
                    continue

                messages.append(
                    {
                        "wa_id": wa_id,
                        "wa_message_id": message.get("id"),
                        "customer_name": contacts.get(wa_id),
                        "text": message.get("text", {}).get("body", "").strip(),
                        "event": "text",
                    }
                )

    return messages
