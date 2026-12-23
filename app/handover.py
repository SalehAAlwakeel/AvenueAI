"""Handing a customer to the leasing team: what the customer sees, the thank-you, and the team's alert."""

import re
from urllib.parse import quote

from app.config import Settings

HANDOVER_BLOCK = {
    "ar": "✅ حوّلنا طلبك لفريق التأجير وسيتواصلون معك قريباً.\nللتواصل معهم مباشرة على واتساب اضغط هنا:\n{link}",
    "en": "✅ We've passed your request to our leasing team and they'll contact you shortly.\nTo chat with them on WhatsApp now, tap here:\n{link}",
}
# Added after every completed step (hand-over or logged request).
THANK_YOU = {
    "ar": "شكراً لتواصلك معنا 🌟\nللرجوع للقائمة الرئيسية أرسل 1",
    "en": "Thank you for contacting us 🌟\nTo return to the main menu, send 1",
}


def handover_link(settings: Settings, lang: str, listing_ids: list[str]) -> str:
    digits = re.sub(r"\D", "", settings.handover_phone)
    if listing_ids:
        prefill = ("أرغب باستئجار الوحدة " if lang == "ar" else "I'd like to rent unit ") + "، ".join(listing_ids)
    else:
        prefill = "السلام عليكم، أرغب بالتواصل مع فريق التأجير" if lang == "ar" else "Hello, I'd like to talk to the leasing team"
    return f"https://wa.me/{digits}?text={quote(prefill)}"

REASON_AR = {
    "wants_to_rent": "يرغب بالاستئجار",
    "wants_viewing": "يرغب بمعاينة",
    "asked_for_person": "طلب التحدث مع موظف",
    "negotiation": "تفاوض على السعر",
    "question_for_team": "سؤال يحتاج الفريق",
    "special_request": "طلب خاص",
    "complaint": "شكوى",
}
CHANNEL_AR = {"whatsapp": "واتساب", "website": "الموقع"}


def team_alert_text(
    settings: Settings,
    *,
    channel: str,
    name: str | None,
    phone: str | None,
    handover: dict,
    lead_id: int | None = None,
) -> str:
    lines = [f"🔔 عميل محوَّل من المساعد الآلي ({CHANNEL_AR.get(channel, channel)})"]
    lines.append(f"الاسم: {name or 'غير معروف'}")
    lines.append(f"الرقم: +{phone}" if phone else "الرقم: غير متوفر (زائر الموقع)")
    lines.append(f"السبب: {REASON_AR.get(handover.get('reason') or '', handover.get('reason') or '-')}")
    if handover.get("summary"):
        lines.append(f"الملخص: {handover['summary']}")
    units = handover.get("units") or []
    if units:
        lines.append("")
        lines.append("الوحدة المطلوبة:" if len(units) == 1 else "الوحدات المطلوبة:")
        lines.extend(units)
    lines.append("")
    if phone:
        lines.append(f"للرد على العميل: https://wa.me/{phone}")
    if lead_id:
        lines.append(f"ملف العميل في CRM: {settings.public_base_url.rstrip('/')}/crm/lead/{lead_id}")
    return "\n".join(lines).strip()
