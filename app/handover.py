"""Alert the leasing team when a customer is handed over (WhatsApp or website)."""

from app.config import Settings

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
