"""CRM helpers shared by WhatsApp, the website chat and phone calls.

Every channel funnels through here so the CRM shows one consistent record per
client: who they are, what they asked, and which property they were interested in.
"""

import json
import logging
import re
from datetime import datetime, timezone

from openai import OpenAI
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.listings import load_live_listings
from app.models import Conversation, Lead, Message, Tenant, TenantRequest

logger = logging.getLogger(__name__)

LEAD_STATUSES = ["new", "contacted", "viewing", "rented", "lost"]
LEAD_STATUS_AR = {
    "new": "جديد",
    "contacted": "تم التواصل",
    "viewing": "معاينة",
    "rented": "تم التأجير",
    "lost": "غير مهتم",
}
CHANNEL_AR = {"whatsapp": "واتساب", "website": "الموقع", "phone": "اتصال"}
REQUEST_STATUSES = ["open", "in_progress", "done"]
REQUEST_STATUS_AR = {"open": "مفتوح", "in_progress": "قيد التنفيذ", "done": "مكتمل"}
REQUEST_CATEGORY_AR = {"maintenance": "عطل / صيانة", "inquiry": "استفسار", "payment": "دفعات", "contract": "عقد", "other": "أخرى"}
TYPE_AR = {"office": "مكتب", "showroom": "معرض", "apartment": "شقة", "shop": "محل", "land": "أرض"}

_PHONE_RE = re.compile(r"(?:\+?966|00966|0)?5\d{8}")


def normalize_phone(raw: str | None) -> str | None:
    """Return a Saudi mobile as 9665XXXXXXXX, or other numbers as plain digits."""
    if not raw:
        return None
    digits = re.sub(r"\D", "", str(raw))
    if not digits:
        return None
    if digits.startswith("00"):
        digits = digits[2:]
    if digits.startswith("05") and len(digits) == 10:
        digits = "966" + digits[1:]
    elif digits.startswith("5") and len(digits) == 9:
        digits = "966" + digits
    return digits


def find_phone_in_text(text: str) -> str | None:
    match = _PHONE_RE.search(re.sub(r"[\s\-]", "", text or ""))
    return normalize_phone(match.group(0)) if match else None


def find_tenant(db: Session, phone: str | None) -> Tenant | None:
    phone = normalize_phone(phone)
    if not phone:
        return None
    return db.scalar(select(Tenant).where(Tenant.phone == phone))


def _listing_by_id(settings: Settings, listing_id: str | None) -> dict | None:
    if not listing_id:
        return None
    try:
        for row in load_live_listings(settings):
            if str(row.get("id")) == listing_id:
                return row
    except Exception:  # listings file missing in tests / dev
        logger.debug("listing lookup failed", exc_info=True)
    return None


def _add_key(lead: Lead, key: str | None) -> None:
    if not key:
        return
    keys = [k for k in (lead.wa_ids or "").split(",") if k]
    if key not in keys:
        keys.append(key)
        lead.wa_ids = ",".join(keys)


def get_or_create_lead(db: Session, contact_key: str, channel: str) -> Lead:
    lead = db.scalar(select(Lead).where(Lead.contact_key == contact_key))
    if lead is None:
        lead = Lead(contact_key=contact_key, channel=channel, status="new", question_count=0)
        db.add(lead)
        db.flush()
    return lead


def record_inquiry(
    db: Session,
    settings: Settings,
    *,
    contact_key: str,
    channel: str,
    text: str | None = None,
    phone: str | None = None,
    name: str | None = None,
    conversation: Conversation | None = None,
    history_key: str | None = None,
    escalated: bool = False,
    interest: str | None = None,
    note: str | None = None,
) -> Lead:
    """Create or update the client's CRM record after they contact us."""
    lead = get_or_create_lead(db, contact_key, channel)
    phone = normalize_phone(phone)
    if phone:
        lead.phone = phone
    if name and not lead.name:
        lead.name = name.strip()[:255]
    lead.channel = channel
    _add_key(lead, history_key or contact_key)

    if text:
        lead.last_question = text.strip()[:2000]
        lead.question_count = (lead.question_count or 0) + 1
    if escalated:
        lead.escalated = True
    if interest:
        lead.interest_unit = interest.strip()[:128]
    if note and note.strip() and note.strip() not in (lead.notes or ""):
        stamp = datetime.now(timezone.utc).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M")
        lead.notes = ((lead.notes + "\n") if lead.notes else "") + f"[{stamp}] {note.strip()}"

    if conversation is not None:
        lead.language = conversation.pref_lang or lead.language
        if conversation.pref_unit_type:
            lead.interest_type = conversation.pref_unit_type
        if conversation.pref_district_en:
            lead.interest_district = conversation.pref_district_en
        if not lead.phone and getattr(conversation, "contact_phone", None):
            lead.phone = normalize_phone(conversation.contact_phone)
        if conversation.customer_name and not lead.name:
            lead.name = conversation.customer_name[:255]
        ids = [i for i in (conversation.listing_match_ids or "").split(",") if i]
        chosen = getattr(conversation, "chosen_listing_id", None)
        pick = chosen or (ids[0] if len(ids) == 1 else None)
        if pick:
            row = _listing_by_id(settings, pick)
            if row:
                lead.interest_listing_id = str(row.get("id"))
                lead.interest_building = row.get("building_ar") or row.get("building_en")
                lead.interest_unit = row.get("unit_ar") or lead.interest_unit
                lead.interest_type = row.get("type") or lead.interest_type
                lead.interest_district = row.get("district_en") or lead.interest_district

    lead.last_contact_at = datetime.now(timezone.utc).replace(tzinfo=None)
    return lead


def lead_messages(db: Session, lead: Lead, limit: int = 200) -> list[Message]:
    keys = [k for k in (lead.wa_ids or lead.contact_key).split(",") if k]
    if lead.phone and lead.phone not in keys:
        keys.append(lead.phone)
    stmt = (
        select(Message)
        .where(or_(*[Message.wa_id == k for k in keys]))
        .order_by(Message.created_at.asc(), Message.id.asc())
        .limit(limit)
    )
    return list(db.scalars(stmt))


# ---------------------------------------------------------------------------
# Tenant mode
# ---------------------------------------------------------------------------
_TENANT_SYSTEM = """You are the WhatsApp assistant of {business} for EXISTING TENANTS.
The person writing is a current tenant:
- Name: {name}
- Building: {building}
- Unit: {unit}
- Lease: {lease_start} → {lease_end}
- Annual rent: {rent}

Rules:
- Reply in the tenant's language (Arabic or English), warmly and briefly (2-5 sentences), plain WhatsApp text.
- Answer only from the facts above. Never invent amounts, dates, or policies.
- If the tenant reports a problem or asks for something the team must act on (maintenance, payment, contract,
  renewal, documents, complaints), confirm that you have logged it and that the team will follow up.
- For urgent matters give the office number: {phone}.

Return JSON only: {{"reply": "...", "request": null}} or
{{"reply": "...", "request": {{"category": "maintenance|payment|contract|other", "summary": "short summary in Arabic"}}}}"""

_TENANT_KEYWORDS = {
    "maintenance": ["صيانة", "عطل", "تسريب", "مكيف", "كهرباء", "سباكة", "خراب", "leak", "repair", "broken", "maintenance", "ac "],
    "payment": ["دفع", "دفعة", "سداد", "فاتورة", "ايصال", "إيصال", "payment", "invoice", "receipt"],
    "contract": ["عقد", "تجديد", "إخلاء", "اخلاء", "contract", "renew", "lease"],
}


def _fallback_category(text: str) -> str | None:
    lowered = (text or "").lower()
    for category, words in _TENANT_KEYWORDS.items():
        if any(w in lowered for w in words):
            return category
    return None


def tenant_reply(settings: Settings, history: list[Message], text: str, tenant: Tenant) -> tuple[str, dict | None]:
    """Answer a tenant and return (reply_text, request_or_None)."""
    is_ar = bool(re.search(r"[؀-ۿ]", text or ""))
    first = (tenant.name or "").split(" ")[0]
    if settings.smart_ai_enabled:
        try:
            client = OpenAI(api_key=settings.openai_api_key, timeout=20.0, max_retries=1)
            system = _TENANT_SYSTEM.format(
                business=settings.business_name,
                name=tenant.name or "-",
                building=tenant.building or "-",
                unit=tenant.unit or "-",
                lease_start=tenant.lease_start or "-",
                lease_end=tenant.lease_end or "-",
                rent=f"{tenant.annual_rent:,.0f} SAR" if tenant.annual_rent else "-",
                phone=settings.agent_phone,
            )
            msgs = [{"role": "system", "content": system}]
            for m in history[-8:]:
                if m.role in {"user", "assistant"}:
                    msgs.append({"role": m.role, "content": m.content[:1500]})
            msgs.append({"role": "user", "content": text})
            resp = client.chat.completions.create(
                model=settings.openai_model,
                messages=msgs,
                response_format={"type": "json_object"},
            )
            data = json.loads(resp.choices[0].message.content or "{}")
            reply = (data.get("reply") or "").strip()
            request = data.get("request") or None
            if reply:
                return reply, request
        except Exception:
            logger.exception("Tenant AI reply failed; using fallback")

    category = _fallback_category(text)
    if category:
        reply = (
            f"أهلاً {first}، تم تسجيل طلبك ({REQUEST_CATEGORY_AR[category]}) وسيتواصل معك فريقنا قريباً. للحالات العاجلة: {settings.agent_phone}"
            if is_ar
            else f"Hi {first}, your request has been logged and our team will follow up shortly. Urgent: {settings.agent_phone}"
        )
        return reply, {"category": category, "summary": text[:500]}
    reply = (
        f"أهلاً {first} 👋 كيف نقدر نخدمك بخصوص {tenant.unit or 'وحدتك'} في {tenant.building or 'المبنى'}؟"
        if is_ar
        else f"Hi {first} 👋 How can we help with {tenant.unit or 'your unit'} at {tenant.building or 'your building'}?"
    )
    return reply, None


def create_tenant_request(db: Session, tenant: Tenant, request: dict, original_text: str) -> TenantRequest:
    category = request.get("category") if request.get("category") in REQUEST_CATEGORY_AR else "other"
    item = TenantRequest(
        tenant_id=tenant.id,
        phone=tenant.phone,
        category=category,
        text=(request.get("summary") or original_text or "").strip()[:2000],
        status="open",
    )
    db.add(item)
    return item
