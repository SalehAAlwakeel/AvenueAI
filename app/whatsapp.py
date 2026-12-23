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


async def send_document_message(settings: Settings, to: str, url_link: str, filename: str) -> None:
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(
            f"{GRAPH_API_BASE}/{settings.whatsapp_phone_number_id}/messages",
            headers={"Authorization": f"Bearer {settings.whatsapp_access_token}", "Content-Type": "application/json"},
            json={"messaging_product": "whatsapp", "to": to, "type": "document",
                  "document": {"link": url_link, "filename": filename}},
        )
        if response.is_error:
            logger.error("WhatsApp document send failed: %s %s", response.status_code, response.text)
            response.raise_for_status()


def send_template_message_sync(settings: Settings, to: str, name: str, lang: str, params: list[str]) -> None:
    """Approved template: the only kind of message WhatsApp delivers after 24 hours of silence."""
    response = httpx.post(
        f"{GRAPH_API_BASE}/{settings.whatsapp_phone_number_id}/messages",
        headers={"Authorization": f"Bearer {settings.whatsapp_access_token}", "Content-Type": "application/json"},
        json={"messaging_product": "whatsapp", "to": to, "type": "template", "template": {
            "name": name, "language": {"code": lang},
            "components": [{"type": "body", "parameters": [{"type": "text", "text": p} for p in params]}]}},
        timeout=30.0,
    )
    if response.is_error:
        logger.error("WhatsApp template send failed: %s %s", response.status_code, response.text)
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

                # Photos / documents (e.g. a tenant showing a problem): keep the media id + caption.
                if msg_type in {"image", "document"}:
                    media = message.get(msg_type, {}) or {}
                    messages.append(
                        {
                            "wa_id": wa_id,
                            "wa_message_id": message.get("id"),
                            "customer_name": contacts.get(wa_id),
                            "text": (media.get("caption") or "").strip(),
                            "media_id": media.get("id"),
                            "event": msg_type,
                        }
                    )
                    continue

                # Voice notes: transcribed to text later.
                if msg_type == "audio":
                    media = message.get("audio", {}) or {}
                    messages.append(
                        {
                            "wa_id": wa_id,
                            "wa_message_id": message.get("id"),
                            "customer_name": contacts.get(wa_id),
                            "text": "",
                            "media_id": media.get("id"),
                            "event": "audio",
                        }
                    )
                    continue

                # Quick-reply template buttons
                if msg_type == "button":
                    title = (message.get("button") or {}).get("text", "")
                    if title:
                        messages.append({"wa_id": wa_id, "wa_message_id": message.get("id"),
                                         "customer_name": contacts.get(wa_id), "text": title.strip(), "event": "text"})
                    continue

                # Tapped reply buttons / list items arrive as "interactive" or "button".
                if msg_type == "interactive":
                    inter = message.get("interactive", {}) or {}
                    title = (inter.get("button_reply") or inter.get("list_reply") or {}).get("title", "")
                    if title:
                        messages.append({"wa_id": wa_id, "wa_message_id": message.get("id"),
                                         "customer_name": contacts.get(wa_id), "text": title.strip(), "event": "text"})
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


async def download_media(settings: Settings, media_id: str) -> tuple[bytes, str]:
    """Fetch a WhatsApp media file (for showing tenant photos in the CRM)."""
    headers = {"Authorization": f"Bearer {settings.whatsapp_access_token}"}
    async with httpx.AsyncClient(timeout=30) as client:
        meta = await client.get(f"{GRAPH_API_BASE}/{media_id}", headers=headers)
        meta.raise_for_status()
        info = meta.json()
        file = await client.get(info["url"], headers=headers)
        file.raise_for_status()
        return file.content, info.get("mime_type") or file.headers.get("content-type", "application/octet-stream")


def send_text_message_sync(settings: Settings, to: str, body: str) -> None:
    """Same as send_text_message, for code that isn't async (website chat alerts)."""
    response = httpx.post(
        f"{GRAPH_API_BASE}/{settings.whatsapp_phone_number_id}/messages",
        headers={"Authorization": f"Bearer {settings.whatsapp_access_token}", "Content-Type": "application/json"},
        json={"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": body}},
        timeout=30.0,
    )
    if response.is_error:
        logger.error("WhatsApp send failed: %s %s", response.status_code, response.text)
        response.raise_for_status()


def _transcribe(settings: Settings, data: bytes, mime: str) -> str | None:
    from openai import OpenAI

    client = OpenAI(api_key=settings.openai_api_key, timeout=60.0, max_retries=1)
    ext = "ogg" if "ogg" in mime else ("mp4" if "mp4" in mime else ("mpeg" if "mpeg" in mime else "ogg"))
    models = [settings.openai_transcribe_model] + [m.strip() for m in settings.openai_transcribe_fallbacks.split(",") if m.strip()]
    for model in models:
        try:
            result = client.audio.transcriptions.create(model=model, file=(f"voice.{ext}", data, mime))
            text = (getattr(result, "text", "") or "").strip()
            return text or None
        except Exception as exc:  # noqa: BLE001
            logger.warning("Transcription with %s failed: %s", model, str(exc)[:200])
    return None


async def transcribe_voice_note(settings: Settings, media_id: str) -> str | None:
    """Download a WhatsApp voice note and turn it into text (None if that isn't possible)."""
    try:
        data, mime = await download_media(settings, media_id)
    except Exception:
        logger.exception("Could not download voice note %s", media_id)
        return None
    if len(data) > 20 * 1024 * 1024:
        return None
    import asyncio

    return await asyncio.to_thread(_transcribe, settings, data, mime or "audio/ogg")
