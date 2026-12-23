"""One chosen unit, step by step: location on Google Maps → details and floor plan → "does it suit you?"
→ hand over to the leasing team. Everything here is rendered by code from the vacancy sheet and the CRM."""

import re

from app.config import Settings
from app.handover import HANDOVER_BLOCK, handover_link
from app.i18n import fit_out_en, unit_label_en
from app.models import Conversation
from app.property_info import PropertyInfo, load_property_info, plan_attachments
from app.reply_layer import ReplyPayload, _safe_int, format_price_line, format_unit_card

ASK = {
    "ar": "هل تناسبك هذه الوحدة؟\n1️⃣ نعم، حوّلني لفريق التأجير\n2️⃣ أبغى خيارات أخرى",
    "en": "Does this unit suit you?\n1️⃣ Yes, connect me to the leasing team\n2️⃣ Show me other options",
}
OTHER_OPTIONS = {
    "ar": "هذه الوحدة لا تناسبني، أبغى خيارات أخرى",
    "en": "This unit doesn't suit me, show me other options",
}


def _place(row: dict, lang: str) -> str:
    building = row.get(f"building_{lang}") or row.get("building_ar") or row.get("building_en")
    district = row.get(f"district_{lang}") or row.get("district_ar") or row.get("district_en")
    return ("، " if lang == "ar" else ", ").join(str(p) for p in (building, district) if p)


def location_text(info: PropertyInfo, row: dict, lang: str) -> str:
    text = f"📍 {'الموقع' if lang == 'ar' else 'Location'}: {_place(row, lang)}"
    url = info.map_url(row)
    return f"{text}\n{url}" if url else text


def locations_block(info: PropertyInfo, rows: list[dict], lang: str) -> str:
    """Google Maps link of each building in a list of units (only the ones we have)."""
    lines, seen = [], set()
    for row in rows:
        url = info.map_url(row)
        if url and url not in seen:
            seen.add(url)
            lines.append(f"📍 {_place(row, lang)}\n{url}")
    return "\n".join(lines)


def unit_details(row: dict, lang: str) -> str:
    ar = lang == "ar"
    area, beds, baths = (_safe_int(row.get(k)) for k in ("area_sqm", "bedrooms", "bathrooms"))
    unit = row.get("unit_ar") if ar else unit_label_en(row)
    lines = [f"📋 {'التفاصيل' if ar else 'Details'}: {unit or row.get('id')}"]

    def add(label_ar: str, label_en: str, value) -> None:
        if value not in (None, ""):
            lines.append(f"• {label_ar if ar else label_en}: {value}")

    add("المساحة", "Area", (f"{area} م²" if ar else f"{area} sqm") if area is not None else None)
    add("غرف النوم", "Bedrooms", beds)
    add("دورات المياه", "Bathrooms", baths)
    add("التجهيز", "Fit-out", row.get("fit_out") if ar else fit_out_en(row.get("fit_out")))
    if ar:
        add("الوصف", "Description", row.get("description_ar"))
    price = format_price_line(row, lang)
    add("الإيجار", "Rent", price)
    schedule = str(row.get("payment_schedule") or "").strip()
    if ar and schedule and schedule != "سنوي" and "دفع" not in price:
        add("السداد", "Payment", schedule)
    return "\n".join(lines)


def present_unit(settings: Settings, conversation: Conversation, row: dict, lang: str,
                 intro: str = "", info: PropertyInfo | None = None) -> ReplyPayload:
    info = info or load_property_info()
    plans = plan_attachments(settings, info.plans_for(row))
    conversation.presented_listing_id = str(row["id"])
    conversation.chosen_listing_id = str(row["id"])
    conversation.pref_unit_type = row.get("type") or conversation.pref_unit_type
    conversation.pref_district_en = row.get("district_en") or conversation.pref_district_en
    parts = [intro.strip(), location_text(info, row, lang), unit_details(row, lang)]
    if plans:
        parts.append("📐 المسقط الأفقي مرفق لك." if lang == "ar" else "📐 The floor plan is attached.")
    parts.append(ASK[lang])
    return ReplyPayload(text="\n\n".join(p for p in parts if p), attachments=plans)


def handover_payload(settings: Settings, conversation: Conversation, row: dict, lang: str) -> ReplyPayload:
    """The customer saw the location and details and said yes."""
    rid = str(row["id"])
    conversation.chosen_listing_id = rid
    unit = row.get("unit_ar") if lang == "ar" else unit_label_en(row)
    text = f"{'ممتاز 👍' if lang == 'ar' else 'Great 👍'} {unit} — {_place(row, lang)}"
    block = HANDOVER_BLOCK[lang].format(link=handover_link(settings, lang, [rid]))
    return ReplyPayload(
        text=f"{text}\n\n{block}",
        escalated=True,
        handover={"listing_ids": [rid], "units": [format_unit_card(row, "ar")], "reason": "wants_to_rent",
                  "summary": "اطّلع على الموقع والتفاصيل ووافق على الوحدة"},
    )


# ---------------------------------------------------------------------------
# Answers to "does this unit suit you?"
# ---------------------------------------------------------------------------
_YES = {"1", "نعم", "ايوه", "ايوا", "ايه", "اي", "اجل", "تمام", "موافق", "موافقه", "اوكي", "اوك", "حولني", "ابيها", "ابيه",
        "ابغاها", "ابغاه", "تناسبني", "مناسبه", "مناسب", "اكيد", "yes", "yep", "yeah", "ok", "okay", "sure", "confirm", "agreed"}
_NO = {"2", "لا", "لأ", "no", "nope", "other", "others", "غيرها", "غيره"}
_BUT = {"بس", "لكن", "but", "كم", "وين", "متى", "هل"}


def _clean(text: str) -> str:
    t = (text or "").strip().lower().translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    t = re.sub(r"[\u064B-\u0652\u0640]", "", t)
    t = t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ة", "ه")
    return re.sub(r"[^\w\s?؟]", " ", t).strip()


def answer_to_offer(text: str) -> str | None:
    """'yes' / 'other' for a short, clear answer; None when the assistant should read it."""
    words = _clean(text).split()
    if not words or len(words) > 3 or "?" in text or "؟" in text or any(w in _BUT for w in words):
        return None
    if words[0] in _NO or " ".join(words) in {"خيارات اخرى", "شي ثاني", "شيء اخر", "وحده ثانيه"}:
        return "other"
    if words[0] in _YES and not any(ch.isdigit() for w in words[1:] for ch in w):
        return "yes"
    return None
