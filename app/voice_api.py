"""Phone calls via ElevenLabs Agents, sharing the same vacancy data and CRM.

ElevenLabs setup (agent → Tools → add "Webhook" server tools):
  * search_vacancies → POST {BASE}/api/voice/search   (header X-Api-Key: VOICE_API_KEY)
  * save_lead        → POST {BASE}/api/voice/lead     (header X-Api-Key: VOICE_API_KEY)
And in ElevenLabs Agents settings → Post-call webhook → {BASE}/api/voice/post-call (HMAC secret).
"""

import hashlib
import hmac
import json
import logging
import time

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.crm import find_tenant, normalize_phone, record_inquiry
from app.database import SessionLocal, save_message
from app.listings import load_live_listings

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/voice")

_TYPE_WORDS = {
    "office": ["office", "مكتب", "مكاتب"],
    "showroom": ["showroom", "معرض", "معارض", "shop", "محل"],
    "apartment": ["apartment", "flat", "شقة", "شقق", "سكني"],
}


def _check_key(settings: Settings, x_api_key: str | None, authorization: str | None) -> None:
    if not settings.voice_api_key:
        raise HTTPException(status_code=503, detail="Voice API not configured")
    token = x_api_key or (authorization or "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(token or "", settings.voice_api_key):
        raise HTTPException(status_code=401, detail="Unauthorized")


class SearchIn(BaseModel):
    unit_type: str | None = Field(None, description="office, showroom or apartment")
    district: str | None = Field(None, description="district or building name, Arabic or English")
    max_rent: float | None = Field(None, description="maximum annual rent in SAR")
    query: str | None = Field(None, description="the caller's request in their own words")


def _matches_type(row: dict, wanted: str | None) -> bool:
    if not wanted:
        return True
    wanted_l = wanted.lower()
    for key, words in _TYPE_WORDS.items():
        if any(w in wanted_l for w in words):
            return str(row.get("type") or "").lower() == key
    return True


def _matches_place(row: dict, place: str | None) -> bool:
    if not place:
        return True
    p = place.strip().lower().replace("ال", "", 1)
    hay = " ".join(str(row.get(k) or "") for k in ("district_ar", "district_en", "building_ar", "building_en", "city")).lower()
    return p in hay or place.strip().lower() in hay


@router.post("/search")
def search(
    body: SearchIn,
    settings: Settings = Depends(get_settings),
    x_api_key: str | None = Header(None),
    authorization: str | None = Header(None),
) -> dict:
    _check_key(settings, x_api_key, authorization)
    rows = load_live_listings(settings)
    text = (body.query or "")
    unit_type = body.unit_type or text
    found = [
        r for r in rows
        if _matches_type(r, unit_type)
        and (_matches_place(r, body.district) if body.district else True)
        and (not body.max_rent or float(r.get("rent_annual") or 0) <= body.max_rent)
    ]
    found.sort(key=lambda r: float(r.get("rent_annual") or 0))
    if not found:
        return {"count": 0, "result": "No matching vacant units right now. Offer to take the caller's name and number for a callback."}
    lines = []
    for r in found[:6]:
        size = f", {int(r['area_sqm'])} m²" if r.get("area_sqm") else ""
        beds = f", {int(r['bedrooms'])} bedrooms" if r.get("bedrooms") else ""
        rent = f"{float(r.get('rent_annual') or 0):,.0f} SAR/year" if r.get("rent_annual") else "price on request"
        note = f" ({r['price_note']})" if r.get("price_note") else ""
        lines.append(f"- {r.get('building_ar')} / {r.get('building_en')}, {r.get('district_ar')}: {r.get('unit_ar')} ({r.get('type_ar')}{size}{beds}) — {rent}{note}")
    more = f"\n…and {len(found) - 6} more." if len(found) > 6 else ""
    return {"count": len(found), "result": "\n".join(lines) + more}


class LeadIn(BaseModel):
    caller_phone: str | None = Field(None, description="caller's phone number")
    name: str | None = None
    interest: str | None = Field(None, description="building/unit or type the caller wants")
    question: str | None = Field(None, description="what the caller asked")
    notes: str | None = None


@router.post("/lead")
def save_lead(
    body: LeadIn,
    settings: Settings = Depends(get_settings),
    x_api_key: str | None = Header(None),
    authorization: str | None = Header(None),
) -> dict:
    _check_key(settings, x_api_key, authorization)
    phone = normalize_phone(body.caller_phone)
    if not phone:
        return {"ok": False, "message": "Ask the caller for their mobile number first."}
    db = SessionLocal()
    try:
        record_inquiry(
            db, settings, contact_key=phone, channel="phone", text=body.question, phone=phone,
            name=body.name, interest=body.interest, note=("اتصال هاتفي: " + body.notes) if body.notes else "اتصال هاتفي",
        )
        db.commit()
        return {"ok": True, "message": "Saved. Tell the caller the team will contact them soon."}
    finally:
        db.close()


def _verify_elevenlabs(raw: bytes, header: str | None, secret: str) -> bool:
    if not header:
        return False
    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    ts, sig = parts.get("t"), parts.get("v0")
    if not ts or not sig:
        return False
    try:
        if abs(time.time() - int(ts)) > 30 * 60:
            return False
    except ValueError:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.{raw.decode('utf-8')}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


def _find(obj, *names):
    """Depth-first search for the first non-empty value under any of the given keys."""
    if isinstance(obj, dict):
        for name in names:
            if obj.get(name):
                return obj[name]
        for value in obj.values():
            found = _find(value, *names)
            if found:
                return found
    elif isinstance(obj, list):
        for value in obj:
            found = _find(value, *names)
            if found:
                return found
    return None


@router.post("/post-call")
async def post_call(request: Request, settings: Settings = Depends(get_settings)) -> dict:
    raw = await request.body()
    if settings.elevenlabs_webhook_secret and not _verify_elevenlabs(
        raw, request.headers.get("elevenlabs-signature"), settings.elevenlabs_webhook_secret
    ):
        raise HTTPException(status_code=401, detail="Invalid signature")
    try:
        event = json.loads(raw or b"{}")
    except json.JSONDecodeError:
        return {"status": "ignored"}
    if event.get("type") != "post_call_transcription":
        return {"status": "ignored"}

    data = event.get("data") or {}
    phone = normalize_phone(_find(data, "system__caller_id", "external_number", "caller_id", "from_number"))
    summary = _find(data.get("analysis") or {}, "transcript_summary") or ""
    transcript = data.get("transcript") or []
    key = phone or f"call:{str(data.get('conversation_id') or '')[:24]}"

    db = SessionLocal()
    try:
        for turn in transcript:
            msg = (turn.get("message") or "").strip()
            if not msg:
                continue
            role = "assistant" if turn.get("role") == "agent" else "user"
            save_message(db, key, role, "📞 " + msg)
        if phone and find_tenant(db, phone):
            note = "مكالمة من مستأجر" + (f": {summary}" if summary else "")
        else:
            note = "ملخص المكالمة: " + summary if summary else "مكالمة هاتفية"
        last_user = next((t.get("message") for t in reversed(transcript) if t.get("role") == "user" and t.get("message")), None)
        record_inquiry(db, settings, contact_key=key, channel="phone", text=last_user, phone=phone, note=note)
        db.commit()
    finally:
        db.close()
    return {"status": "received"}
