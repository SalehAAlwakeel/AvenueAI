"""Follow-up of tenant requests: received → responded → closed, SLA, and WhatsApp updates to the tenant.

SLA = service level agreement: the time the team commits to for responding to and for closing a
request. Targets are hours around the clock and are edited in the CRM. The tenant's 1–5 rating
measures satisfaction separately.
"""

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import AppSetting, Conversation, Message, TenantRequest
from app.timeutil import fmt_in_arabic, utcnow
from app.whatsapp import send_template_message_sync, send_text_message_sync

logger = logging.getLogger(__name__)

# Default targets in hours: (response, closure). Edited in the CRM.
SLA_DEFAULTS = {"maintenance": (4, 48), "inquiry": (24, 72)}
WHATSAPP_WINDOW = timedelta(hours=23, minutes=30)  # free-form messages are allowed for 24 h after the customer's last one


# ---------------------------------------------------------------------------
# Settings edited in the CRM
# ---------------------------------------------------------------------------
def get_setting(db: Session, key: str, default: str = "") -> str:
    item = db.get(AppSetting, key)
    return item.value if item else default


def set_setting(db: Session, key: str, value: str) -> None:
    item = db.get(AppSetting, key)
    if item:
        item.value = value
    else:
        db.add(AppSetting(key=key, value=value))


def sla_targets(db: Session) -> dict[str, tuple[float, float]]:
    out = {}
    for category, (response, closure) in SLA_DEFAULTS.items():
        values = []
        for name, default in (("response", response), ("closure", closure)):
            try:
                hours = float(get_setting(db, f"sla_{category}_{name}", str(default)))
            except ValueError:
                hours = default
            values.append(hours if hours > 0 else default)
        out[category] = (values[0], values[1])
    return out


def _target(targets: dict, item: TenantRequest) -> tuple[float, float]:
    return targets["maintenance" if item.category == "maintenance" else "inquiry"]


# ---------------------------------------------------------------------------
# SLA
# ---------------------------------------------------------------------------
@dataclass
class Sla:
    response_hours: float | None  # None = not responded yet
    closure_hours: float | None
    response_ok: bool | None  # None = still in time, or unknown
    closure_ok: bool | None

    @property
    def late(self) -> bool:
        return self.response_ok is False or self.closure_ok is False


def _hours(start: datetime | None, end: datetime | None) -> float | None:
    return max(0.0, (end - start).total_seconds() / 3600) if start and end else None


def sla_of(item: TenantRequest, targets: dict, now: datetime | None = None) -> Sla:
    now = now or utcnow()
    response_target, closure_target = _target(targets, item)
    response = _hours(item.created_at, item.responded_at)
    closure = _hours(item.created_at, item.closed_at)
    waiting = _hours(item.created_at, now) or 0.0

    def judge(value: float | None, target: float, untracked: bool) -> bool | None:
        if value is not None:
            return value <= target
        if untracked:  # handled before times were recorded
            return None
        return False if waiting > target else None

    return Sla(
        response, closure,
        judge(response, response_target, item.status != "open"),
        judge(closure, closure_target, item.status == "done"),
    )


def sla_summary(items: list[TenantRequest], targets: dict, now: datetime | None = None) -> dict:
    slas = [sla_of(i, targets, now) for i in items]

    def percent(values: list[bool | None]) -> int | None:
        known = [v for v in values if v is not None]
        return round(100 * sum(known) / len(known)) if known else None

    def average(values: list[float | None]) -> float | None:
        known = [v for v in values if v is not None]
        return sum(known) / len(known) if known else None

    ratings = [i.rating for i in items if i.rating]
    return {
        "response_pct": percent([s.response_ok for s in slas]),
        "closure_pct": percent([s.closure_ok for s in slas]),
        "avg_response": average([s.response_hours for s in slas]),
        "avg_closure": average([s.closure_hours for s in slas]),
        "late_open": sum(1 for i, s in zip(items, slas) if i.status != "done" and s.late),
        "rating": sum(ratings) / len(ratings) if ratings else None,
        "rating_count": len(ratings),
    }


def fmt_duration(hours: float | None) -> str:
    if hours is None:
        return "-"
    minutes = round(hours * 60)
    if minutes < 60:
        return f"{minutes} دقيقة"
    if minutes < 48 * 60:
        h, m = divmod(minutes, 60)
        return f"{h} س {m} د" if m else f"{h} ساعة"
    d, rest = divmod(minutes, 24 * 60)
    return f"{d} يوم {rest // 60} س" if rest >= 60 else f"{d} يوم"


# ---------------------------------------------------------------------------
# Status changes
# ---------------------------------------------------------------------------
def change_status(item: TenantRequest, status: str, now: datetime | None = None) -> str | None:
    """Move the request and stamp the time. Returns "responded" / "closed" when the tenant should hear about it."""
    now = now or utcnow()
    if status == item.status:
        return None
    previous, item.status = item.status, status
    if status == "open":  # undo
        item.responded_at = item.closed_at = None
        item.notify_responded = item.notify_closed = None
        return None
    if status == "in_progress":
        item.closed_at, item.notify_closed = None, None
        if previous == "done":  # reopened: the first response still counts
            return None
        item.responded_at = item.responded_at or now
        return "responded"
    item.closed_at = now
    if previous == "open":
        item.responded_at = item.responded_at or now
    return "closed"


# ---------------------------------------------------------------------------
# WhatsApp updates to the tenant
# ---------------------------------------------------------------------------
def update_text(event: str, item: TenantRequest, lang: str, note: str = "", ask_rating: bool = False) -> str:
    ar = lang != "en"
    note = note.strip()
    if event == "responded":
        text = (f"🔧 تمت الاستجابة لطلبك رقم #{item.id}، وفريقنا يعمل عليه الآن." if ar
                else f"🔧 We've responded to your request #{item.id} and our team is working on it.")
    else:
        text = (f"✅ تم إنهاء طلبك رقم #{item.id}." if ar else f"✅ Your request #{item.id} has been completed.")
    if note:
        text += f"\n{'ملاحظة الفريق' if ar else 'Note from the team'}: {note}"
    text += "\n\n" + ("شكراً لتواصلك معنا 🌟" if ar else "Thank you for contacting us 🌟")
    if ask_rating:
        text += ("\nنسعد بتقييمك للخدمة: أرسل رقماً من 1 إلى 5 (5 = ممتاز)." if ar
                 else "\nPlease rate our service: send a number from 1 to 5 (5 = excellent).")
    return text


def _whatsapp_number(item: TenantRequest) -> str | None:
    digits = re.sub(r"\D", "", item.phone or "")
    return digits if len(digits) >= 9 else None


def tenant_lang(db: Session, item: TenantRequest) -> str:
    conversation = db.scalar(select(Conversation).where(Conversation.wa_id == (_whatsapp_number(item) or "-")))
    return conversation.pref_lang if conversation and conversation.pref_lang in {"ar", "en"} else "ar"


def notify_tenant(settings: Settings, db: Session, item: TenantRequest, event: str, note: str = "") -> str:
    """Tell the tenant on WhatsApp. Returns sent | window | no_phone | failed (saved on the request too)."""
    phone = _whatsapp_number(item)
    result = "no_phone"
    if phone:
        conversation = db.scalar(select(Conversation).where(Conversation.wa_id == phone))
        lang = tenant_lang(db, item)
        last = db.scalar(select(Message.created_at).where(Message.wa_id == phone, Message.role == "user")
                         .order_by(Message.created_at.desc()).limit(1))
        now = utcnow()
        in_window = bool(last and now - last < WHATSAPP_WINDOW)
        # Ask for a rating only when they aren't in the middle of another chat with the assistant.
        idle = bool(conversation) and (
            conversation.intake_stage in {"closing", "closed", "rating"} or not last or now - last > timedelta(hours=1))
        ask_rating = event == "closed" and idle
        text = update_text(event, item, lang, note, ask_rating)
        template = settings.wa_template_closed if event == "closed" else settings.wa_template_responded
        db.commit()  # never hold the database while waiting for WhatsApp
        try:
            if in_window:
                send_text_message_sync(settings, phone, text)
                result = "sent"
            elif template:
                send_template_message_sync(settings, phone, template, lang, [str(item.id)])
                result = "sent"
            else:
                result = "window"
        except Exception:
            logger.exception("Could not send the %s update for request %s", event, item.id)
            result = "failed"
        if result == "sent":
            db.add(Message(wa_id=phone, role="assistant", content=text))
            if ask_rating:
                conversation.intake_stage = "rating"
                conversation.last_request_id = item.id
    if event == "closed":
        item.notify_closed = result
    else:
        item.notify_responded = result
    item.staff_note = note.strip()[:1000] or item.staff_note
    return result


def manual_link(db: Session, item: TenantRequest, event: str) -> str | None:
    """wa.me link with the message ready, for the team to send from their own phone."""
    phone = _whatsapp_number(item)
    if not phone:
        return None
    return f"https://wa.me/{phone}?text={quote(update_text(event, item, tenant_lang(db, item), item.staff_note or ''))}"


# ---------------------------------------------------------------------------
# Alert to the department that handles requests
# ---------------------------------------------------------------------------
def department_alert_text(settings: Settings, item: TenantRequest) -> str:
    from app.crm import REQUEST_CATEGORY_AR

    contact = item.req_contact or item.phone
    lines = [
        f"🔔 طلب مستأجر جديد رقم #{item.id} ({REQUEST_CATEGORY_AR.get(item.category, item.category)})",
        f"المستأجر: {item.req_name or '-'}",
        f"المبنى: {item.req_building or '-'}",
        f"الوحدة: {item.req_unit or '-'}",
        f"رقم التواصل: {('+' + contact) if contact and contact.startswith('966') else contact or '-'}",
        f"وقت الاستلام: {fmt_in_arabic(item.created_at)}",
        "",
        f"الطلب: {item.text}",
        "",
        f"لتسجيل الاستجابة: {settings.public_base_url.rstrip('/')}/crm/request/{item.id}",
    ]
    return "\n".join(lines)
