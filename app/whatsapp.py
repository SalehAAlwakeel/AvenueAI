import hashlib
import hmac
import logging

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

GRAPH_API_BASE = "https://graph.facebook.com/v21.0"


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


def extract_incoming_messages(payload: dict) -> list[dict]:
    messages: list[dict] = []

    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            contacts = {c.get("wa_id"): c.get("profile", {}).get("name") for c in value.get("contacts", [])}

            for message in value.get("messages", []):
                msg_type = message.get("type")
                if msg_type != "text":
                    continue

                wa_id = message.get("from")
                if not wa_id:
                    continue

                messages.append(
                    {
                        "wa_id": wa_id,
                        "wa_message_id": message.get("id"),
                        "customer_name": contacts.get(wa_id),
                        "text": message.get("text", {}).get("body", "").strip(),
                    }
                )

    return messages
