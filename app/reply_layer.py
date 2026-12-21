import re
from urllib.parse import quote
from dataclasses import dataclass

import pandas as pd

from app.districts import SERVED_DISTRICT_AR
from app.i18n import (
    TYPE_AR_TO_EN,
    fit_out_en,
    floor_label_en,
    resolve_lang,
    unit_label_en,
)
from app.listings import (
    district_ar_for_en,
    filter_listings,
    find_alternatives,
    find_closest_to_district,
    get_effective_rent,
    get_served_districts,
    load_live_listings,
)
from app.models import Conversation
from app.query_classifier import (
    QueryCriteria,
    extract_area_sqm,
    extract_bedrooms,
    extract_criteria,
    extract_property_selection,
    extract_unserved_district,
    is_affirmative,
    is_detail_skip,
    is_more_info_request,
    is_unit_choice,
    is_unit_followup,
    is_paging_request,
    is_rent_intent,
    is_visit_request,
)

# Business rule (README sheet): maximum 3 listings per reply.
PAGE_SIZE = 3

# Sentinel meaning "customer said any / مفتوح" for bedrooms or area.
DETAIL_ANY = 0.0

_MESSAGES: dict[str, dict[str, str]] = {
    "no_more_units": {
        "ar": "ما عندي وحدات إضافية في هذا البحث. هل تحتاج أي معلومات إضافية؟",
        "en": "I don't have any more units for this search. Do you need any more info?",
    },
    "unserved_no_alt": {
        "ar": (
            "عذراً، لا تتوفر لدينا حالياً عقارات في حي {district}. "
            "إذا رغبت، أرسل لي نوع الوحدة أو الحي المفضل لأقترح عليك بدائل مناسبة."
        ),
        "en": (
            "Sorry, we don't currently have properties available in {district} district. "
            "If you'd like, send me the unit type or preferred area and I'll suggest alternatives."
        ),
    },
    "unserved_with_alt": {
        "ar": "عذراً، لا تتوفر لدينا حالياً عقارات في حي {district}.\n\nأقرب الوحدات المتوفرة لدينا:",
        "en": (
            "Sorry, we don't currently have properties available in {district} district.\n\n"
            "Here are the closest available units:"
        ),
    },
    "same_district_no_exact": {
        "ar": "لم أجد طلبك بالضبط في حي {district}، لكن هذا المتوفر في نفس الحي:",
        "en": "I don't have your exact request in {district} district, but here's what's available in the same district:",
    },
    "no_match_ask_district": {
        "ar": "حالياً لا تتوفر وحدة مطابقة لطلبك. أرسل لي الحي المفضل لأعرض عليك المتاح فيه.",
        "en": "I don't currently have a unit matching your request. Send me your preferred district and I'll share what's available there.",
    },
    "alternatives_label": {
        "ar": "لم أجد {query}، لكن أقرب المتوفر:",
        "en": "I don't have {query}, but here's the closest match:",
    },
    "district_intro": {
        "ar": "الوحدات المتاحة في حي {district}:",
        "en": "Available units in {district} district:",
    },
    "ask_type": {
        "ar": (
            "السلام عليكم ورحمة الله وبركاته.\n\n"
            "هل تبحث عن سكن، معارض أو مكاتب؟\n"
            "1️⃣ سكن (شقة) 🏠\n"
            "2️⃣ معارض 🏬\n"
            "3️⃣ مكاتب 🏢"
        ),
        "en": (
            "Assalamu alaikum.\n\n"
            "Are you looking for housing, showrooms, or offices?\n"
            "1️⃣ Housing (apartment) 🏠\n"
            "2️⃣ Showrooms 🏬\n"
            "3️⃣ Offices 🏢"
        ),
    },
    "ask_type_again": {
        "ar": "ممكن توضح نوع الوحدة؟ سكن 🏠 · معارض 🏬 · مكاتب 🏢",
        "en": "Could you clarify the unit type? Housing 🏠 · Showrooms 🏬 · Offices 🏢",
    },
    "ask_district": {
        "ar": (
            "تمام. في أي حي أو مدينة تبحث عن {type_label}؟\n\n"
            "{districts}\n\n"
            "أرسل اسم الحي أو المدينة."
        ),
        "en": (
            "Great. Which neighborhood or city are you looking in for {type_label}?\n\n"
            "{districts}\n\n"
            "Please send the district or city name."
        ),
    },
    "ask_district_again": {
        "ar": "لم أستطع تحديد الحي. اختر من الأحياء أو المدن المتاحة:\n\n{districts}",
        "en": "I couldn't identify the area. Please pick one of the available districts or cities:\n\n{districts}",
    },
    "ask_bedrooms": {
        "ar": "كم عدد غرف النوم التي تفضلها؟ (مثلاً: 2 — أو قل «مفتوح» لعرض كل الخيارات)",
        "en": "How many bedrooms do you prefer? (e.g. 2 — or say \"any\" to see all options)",
    },
    "ask_bedrooms_again": {
        "ar": "فضلاً أرسل عدد غرف النوم برقم واضح (مثل: 1 أو 2 أو 3)، أو قل «مفتوح».",
        "en": "Please send a clear bedroom count (e.g. 1, 2, or 3), or say \"any\".",
    },
    "ask_area": {
        "ar": "ما المساحة التقريبية التي تحتاجها بالمتر المربع؟ (مثلاً: 100 — أو قل «مفتوح» لعرض الكل)",
        "en": "What approximate area do you need in square meters? (e.g. 100 — or say \"any\" to see all)",
    },
    "ask_area_again": {
        "ar": "فضلاً أرسل المساحة بالمتر المربع برقم واضح (مثل: 120)، أو قل «مفتوح».",
        "en": "Please send the area in square meters as a clear number (e.g. 120), or say \"any\".",
    },
    "best_matches_intro": {
        "ar": "هذه أفضل الخيارات المناسبة لطلبك ({summary}):",
        "en": "Here are the best matches for your needs ({summary}):",
    },
    "which_property": {
        "ar": "أي وحدة تقصد؟ أرسل رقمها (1، 2 أو 3) أو رقم الوحدة نفسها.",
        "en": "Which unit do you mean? Send its number (1, 2 or 3) or the unit number itself.",
    },
    "more_info_with_video": {
        "ar": (
            "تفضل — هذه معلومات إضافية عن الوحدة:\n{unit}\n\n"
            "إذا رغبت بزيارة الوحدة، تواصل مع مدير المبنى:\n{manager_phone}\n\n"
            "وإذا رغبت بالاستئجار، تواصل مع الإدارة:\n{ceo_phone}"
        ),
        "en": (
            "Here is more info about the unit:\n{unit}\n\n"
            "To visit the unit, contact the building manager:\n{manager_phone}\n\n"
            "To rent it, contact management:\n{ceo_phone}"
        ),
    },
    "more_info_no_video": {
        "ar": (
            "تفضل — هذه معلومات إضافية عن الوحدة:\n{unit}\n\n"
            "الفيديو غير متوفر حالياً لهذه الوحدة.\n\n"
            "إذا رغبت بزيارة الوحدة، تواصل مع مدير المبنى:\n{manager_phone}\n\n"
            "وإذا رغبت بالاستئجار، تواصل مع الإدارة:\n{ceo_phone}"
        ),
        "en": (
            "Here is more info about the unit:\n{unit}\n\n"
            "A video is not available for this unit yet.\n\n"
            "To visit the unit, contact the building manager:\n{manager_phone}\n\n"
            "To rent it, contact management:\n{ceo_phone}"
        ),
    },
    "visit_contact": {
        "ar": (
            "للزيارة والمعاينة، تفضل بالتواصل مع مدير المبنى:\n{manager_phone}\n\n"
            "الوحدة:\n{unit}"
        ),
        "en": (
            "For a visit, please contact the building manager:\n{manager_phone}\n\n"
            "Unit:\n{unit}"
        ),
    },
    "rent_contact": {
        "ar": (
            "للاستئجار، تفضل بالتواصل مع الإدارة:\n{ceo_phone}\n\n"
            "الوحدة:\n{unit}"
        ),
        "en": (
            "To proceed with renting, please contact management:\n{ceo_phone}\n\n"
            "Unit:\n{unit}"
        ),
    },
    "handover": {
        "ar": (
            "اخترت هذه الوحدة:\n{unit}\n\n"
            "ممتاز! 🤝 حوّلنا طلبك إلى فريق التأجير وسيتواصلون معك قريباً.\n\n"
            "وللتواصل معهم مباشرة على واتساب الآن، اضغط هنا:\n{link}"
        ),
        "en": (
            "You chose this unit:\n{unit}\n\n"
            "Great! 🤝 We've passed your request to our leasing team and they'll contact you shortly.\n\n"
            "To chat with them on WhatsApp right now, tap here:\n{link}"
        ),
    },
    "handover_prefill": {
        "ar": "أرغب باستئجار الوحدة {id}",
        "en": "I'd like to rent unit {id}",
    },
    "manager_missing": {
        "ar": "رقم مدير المبنى غير متوفر حالياً. للتواصل مع الإدارة: {ceo_phone}",
        "en": "Building manager number is not available yet. Contact management: {ceo_phone}",
    },
}

_TYPE_LABEL = {
    "apartment": {"ar": "سكن", "en": "housing"},
    "office": {"ar": "مكاتب", "en": "offices"},
    "showroom": {"ar": "معارض", "en": "showrooms"},
}

# Menu order matches the welcome wording: سكن → معارض → مكاتب
_TYPE_CHOICE_MAP = {
    "1": "apartment",
    "١": "apartment",
    "2": "showroom",
    "٢": "showroom",
    "3": "office",
    "٣": "office",
}


def _msg(key: str, lang: str, **kwargs) -> str:
    template = _MESSAGES[key].get(lang, _MESSAGES[key]["ar"])
    return template.format(**kwargs)


@dataclass
class ListingReplyState:
    match_ids: list[str]
    offset: int
    query_key: str
    awaiting_district: bool = False


@dataclass
class ReplyPayload:
    text: str
    image_urls: list[str] = None  # type: ignore[assignment]
    video_urls: list[str] = None  # type: ignore[assignment]
    escalated: bool = False
    # Set when the customer chose a unit and is handed over to the leasing team.
    handover: dict | None = None
    # The person turned out to be an existing tenant → send the tenant menu.
    tenant_switch: bool = False
    # What the assistant learnt about the customer this turn (for CRM notes).
    profile_note: str | None = None
    # Menu step done; the assistant should now answer this earlier question.
    ai_question: str | None = None

    def __post_init__(self):
        if self.image_urls is None:
            self.image_urls = []
        if self.video_urls is None:
            self.video_urls = []


def _fmt_price(amount: float) -> str:
    return f"{int(amount):,}"


def _extract_floor(unit_ar: str | None) -> str | None:
    if not unit_ar:
        return None
    match = re.search(r"الدور\s+[\w\u0600-\u06FF]+", unit_ar)
    return match.group(0) if match else None


def _is_waha(row: dict) -> bool:
    building_en = str(row.get("building_en") or "").lower()
    building_ar = str(row.get("building_ar") or "")
    return "waha" in building_en or "واحة" in building_ar


def format_price_line(row: dict, lang: str = "ar") -> str:
    if lang == "en":
        return _format_price_line_en(row)

    model = row.get("price_model")
    rent = int(float(row.get("rent_annual") or 0))
    rent_2 = row.get("rent_2_payments")
    service_fee = row.get("service_fee")

    if model == "excl_fees":
        line = f"{_fmt_price(rent)} ريال سنوياً — لا يشمل رسوم التأجير والخدمات"
    elif model == "incl_all":
        line = f"{_fmt_price(rent)} ريال سنوياً — شامل الكهرباء والمياه والخدمات"
    elif model == "plans":
        rent_2_val = int(float(rent_2)) if rent_2 is not None else rent
        fee = int(float(service_fee)) if service_fee is not None else 1800
        line = f"دفعة واحدة {_fmt_price(rent)} · دفعتين {_fmt_price(rent_2_val)} ريال — + رسوم خدمات {_fmt_price(fee)}"
    elif model == "excl_vat_fees":
        line = f"{_fmt_price(rent)} ريال سنوياً — لا يشمل الضريبة والرسوم · قابل للتفاوض · يُسدد على 4 دفعات"
    else:
        line = f"{_fmt_price(rent)} ريال سنوياً"

    if _is_waha(row):
        line += "\nللتأكد من الرسوم يرجى التواصل مع الوكيل"
    return line


def _format_price_line_en(row: dict) -> str:
    model = row.get("price_model")
    rent = int(float(row.get("rent_annual") or 0))
    rent_2 = row.get("rent_2_payments")
    service_fee = row.get("service_fee")

    if model == "excl_fees":
        line = f"SAR {_fmt_price(rent)} / year — excludes leasing & service fees"
    elif model == "incl_all":
        line = f"SAR {_fmt_price(rent)} / year — includes electricity, water & services"
    elif model == "plans":
        rent_2_val = int(float(rent_2)) if rent_2 is not None else rent
        fee = int(float(service_fee)) if service_fee is not None else 1800
        line = (
            f"One payment SAR {_fmt_price(rent)} · Two payments SAR {_fmt_price(rent_2_val)} "
            f"— + SAR {_fmt_price(fee)} service fee"
        )
    elif model == "excl_vat_fees":
        line = f"SAR {_fmt_price(rent)} / year — excludes VAT & fees · negotiable · payable in 4 installments"
    else:
        line = f"SAR {_fmt_price(rent)} / year"

    if _is_waha(row):
        line += "\nPlease contact the agent to confirm fees"
    return line


def _unit_emoji(unit_type: str | None) -> str:
    if unit_type == "apartment":
        return "🏠"
    if unit_type == "office":
        return "🏢"
    return "🏬"


def _safe_int(value) -> int | None:
    if value is None:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    return int(value)


def format_district_summary(bucket: dict, lang: str = "ar") -> str:
    if lang == "en":
        type_parts = [f"{count} {TYPE_AR_TO_EN.get(label, label)}" for label, count in sorted(bucket["types"].items())]
        type_text = ", ".join(type_parts) if type_parts else f"{bucket['count']} units"
        district_label = bucket.get("district_en") or bucket["district_ar"]
        return f"• {district_label} district — {type_text}"

    type_parts = [f"{count} {label}" for label, count in sorted(bucket["types"].items())]
    type_text = "، ".join(type_parts) if type_parts else f"{bucket['count']} وحدة"
    return f"• حي {bucket['district_ar']} — {type_text}"


def format_unit_card(row: dict, lang: str = "ar") -> str:
    if lang == "en":
        return _format_unit_card_en(row)

    emoji = _unit_emoji(row.get("type"))
    unit = row.get("unit_ar") or row.get("id")
    building = row.get("building_ar") or row.get("building_en")
    district = row.get("district_ar") or row.get("district_en")
    header = f"{emoji} {unit} — {building}، {district}"

    if row.get("type") == "apartment":
        bedrooms = _safe_int(row.get("bedrooms"))
        bathrooms = _safe_int(row.get("bathrooms"))
        floor = _extract_floor(row.get("unit_ar"))
        parts = []
        if bedrooms is not None:
            parts.append(f"{bedrooms} غرف")
        if bathrooms is not None:
            parts.append(f"{bathrooms} دورات مياه")
        if floor:
            parts.append(floor)
        detail = " · ".join(parts)
    else:
        area = _safe_int(row.get("area_sqm"))
        detail = " · ".join(p for p in [f"{area} م²" if area is not None else None, row.get("fit_out")] if p)

    note = str(row.get("description_ar") or "").strip()
    lines = [header, detail, note if note and len(note) <= 80 else None, format_price_line(row)]
    return "\n".join(line for line in lines if line)


def _format_unit_card_en(row: dict) -> str:
    emoji = _unit_emoji(row.get("type"))
    unit = unit_label_en(row)
    building = row.get("building_en") or row.get("building_ar")
    district = row.get("district_en") or row.get("district_ar")
    header = f"{emoji} {unit} — {building}, {district}"

    if row.get("type") == "apartment":
        bedrooms = _safe_int(row.get("bedrooms"))
        bathrooms = _safe_int(row.get("bathrooms"))
        floor = floor_label_en(row.get("unit_ar"))
        parts = []
        if bedrooms is not None:
            parts.append(f"{bedrooms} BR")
        if bathrooms is not None:
            parts.append(f"{bathrooms} bath")
        if floor:
            parts.append(floor)
        detail = " · ".join(parts)
    else:
        area = _safe_int(row.get("area_sqm"))
        detail = " · ".join(p for p in [f"{area} sqm" if area is not None else None, fit_out_en(row.get("fit_out"))] if p)

    lines = [header, detail, _format_price_line_en(row)]
    return "\n".join(line for line in lines if line)


def build_ask_district_prompt(listings: list[dict], criteria=None, lang: str = "ar") -> str:
    districts = get_served_districts(listings)
    if criteria is not None:
        from app.listings import _mentions_riyadh

        if criteria.city == "Al Kharj":
            districts = [bucket for bucket in districts if str(bucket.get("city", "")).lower() != "riyadh"]
        elif criteria.city == "Riyadh" or _mentions_riyadh(criteria.raw_text):
            districts = [bucket for bucket in districts if str(bucket.get("city", "")).lower() == "riyadh"]
    riyadh = [bucket for bucket in districts if str(bucket.get("city", "")).lower() == "riyadh"]
    kharj = [bucket for bucket in districts if str(bucket.get("city", "")).lower() != "riyadh"]

    if lang == "en":
        lines = [
            "Welcome to Bait Al-Minhaj Avenue 🏢",
            "",
            f"We have {len(districts)} districts/areas with available units:",
            "",
        ]
        if riyadh:
            lines.append("📍 Riyadh:")
            lines.extend(format_district_summary(bucket, lang="en") for bucket in riyadh)
            lines.append("")
        if kharj:
            lines.append("📍 Al Kharj:")
            lines.extend(format_district_summary(bucket, lang="en") for bucket in kharj)
            lines.append("")
        lines.append("Which district do you prefer? Send the district name and I'll share the available units there.")
        return "\n".join(lines).strip()

    lines = [
        "أهلاً بك في بيت المنهاج أفنيو 🏢",
        "",
        f"لدينا {len(districts)} أحياء/مناطق بها وحدات شاغرة:",
        "",
    ]

    if riyadh:
        lines.append("📍 الرياض:")
        lines.extend(format_district_summary(bucket) for bucket in riyadh)
        lines.append("")

    if kharj:
        lines.append("📍 الخرج:")
        lines.extend(format_district_summary(bucket) for bucket in kharj)
        lines.append("")

    lines.append("أي حي تفضل؟ أرسل اسم الحي لأعرض عليك الوحدات المتاحة فيه.")
    return "\n".join(lines).strip()


def _closing_line(remaining: int, lang: str = "ar") -> str:
    if lang == "en":
        if remaining > 0:
            return (
                f"I have {remaining} more matching units. "
                "Want me to send them, or do you need any more info?"
            )
        return "Do you need any more info?"

    if remaining > 0:
        return (
            f"لديّ {remaining} وحدة أخرى مطابقة. "
            "هل تحب أن أرسلها، أم تحتاج أي معلومات إضافية؟"
        )
    return "هل تحتاج أي معلومات إضافية؟"


def _ids_to_rows(listings: list[dict], ids: list[str]) -> list[dict]:
    lookup = {row["id"]: row for row in listings}
    return [lookup[item_id] for item_id in ids if item_id in lookup]


def build_cards_reply(
    matches: list[dict],
    *,
    offset: int = 0,
    alternatives_label: str | None = None,
    awaiting_district: bool = False,
    lang: str = "ar",
) -> tuple[str, ListingReplyState]:
    page = matches[offset : offset + PAGE_SIZE]
    remaining = max(len(matches) - offset - len(page), 0)
    cards = [format_unit_card(row, lang) for row in page]

    parts: list[str] = []
    if alternatives_label:
        parts.append(alternatives_label)
    if cards:
        parts.append("\n\n".join(cards))
    parts.append(_closing_line(remaining, lang))

    reply = "\n\n".join(part for part in parts if part)
    state = ListingReplyState(
        match_ids=[row["id"] for row in matches],
        offset=offset + len(page),
        query_key="stored",
        awaiting_district=awaiting_district,
    )
    return reply, state


def _district_label(district_en: str | None, district_ar: str | None = None, lang: str = "ar") -> str:
    if lang == "en":
        return district_en or district_ar or ""
    return district_ar or district_ar_for_en(district_en) or SERVED_DISTRICT_AR.get(district_en or "", district_en or "")


def reset_flow(conversation: Conversation) -> None:
    conversation.flow_stage = None
    conversation.pref_unit_type = None
    conversation.pref_district_en = None
    conversation.pref_budget = None
    conversation.pref_bedrooms = None
    conversation.pref_area_sqm = None


def build_ask_district_for_type(listings: list[dict], unit_type: str, lang: str) -> str:
    """District options limited to those that actually have the chosen unit type."""
    counts: dict[tuple[str, str, str], int] = {}
    for row in listings:
        if row.get("type") != unit_type or not row.get("district_en"):
            continue
        key = (
            row["district_en"],
            row.get("district_ar") or district_ar_for_en(row["district_en"]) or row["district_en"],
            str(row.get("city") or "Riyadh"),
        )
        counts[key] = counts.get(key, 0) + 1

    lines = []
    for (district_en, district_ar, city), count in sorted(counts.items(), key=lambda kv: -kv[1]):
        if lang == "en":
            label = district_en if city.lower() == "riyadh" else f"{city} city"
            lines.append(f"• {label} — {count} available")
        else:
            label = f"حي {district_ar}" if city.lower() == "riyadh" else "مدينة الخرج"
            lines.append(f"• {label} — {count} متاح")
    return "\n".join(lines)


def _districts_with_type(listings: list[dict], unit_type: str) -> set[str]:
    return {row["district_en"] for row in listings if row.get("type") == unit_type and row.get("district_en")}


def _detail_ready(conversation: Conversation) -> bool:
    unit_type = conversation.pref_unit_type
    if unit_type == "apartment":
        return conversation.pref_bedrooms is not None
    if unit_type in {"office", "showroom"}:
        return conversation.pref_area_sqm is not None
    return True


def _slot_summary(conversation: Conversation, lang: str) -> str:
    type_label = _TYPE_LABEL.get(conversation.pref_unit_type or "", {}).get(
        lang, conversation.pref_unit_type or ""
    )
    district = _district_label(
        conversation.pref_district_en,
        district_ar_for_en(conversation.pref_district_en),
        lang,
    )
    if lang == "en":
        parts = [type_label, district]
        if conversation.pref_unit_type == "apartment":
            beds = conversation.pref_bedrooms
            if beds and beds > 0:
                parts.append(f"{int(beds)} BR")
        else:
            area = conversation.pref_area_sqm
            if area and area > 0:
                parts.append(f"~{int(area)} sqm")
        return " · ".join(p for p in parts if p)

    parts = [type_label]
    if district:
        parts.append(
            "مدينة الخرج"
            if conversation.pref_district_en == "Al Kharj (city)"
            else f"حي {district}"
        )
    if conversation.pref_unit_type == "apartment":
        beds = conversation.pref_bedrooms
        if beds and beds > 0:
            parts.append(f"{int(beds)} غرف نوم")
    else:
        area = conversation.pref_area_sqm
        if area and area > 0:
            parts.append(f"حوالي {int(area)} م²")
    return " · ".join(p for p in parts if p)


def _sort_matches(rows: list[dict], search: QueryCriteria) -> list[dict]:
    if search.area_sqm is not None:
        return sorted(rows, key=lambda row: abs(float(row.get("area_sqm") or 0) - search.area_sqm))
    if search.budget is not None and search.budget > 0:
        return sorted(rows, key=lambda row: abs(get_effective_rent(row) - search.budget))
    return sorted(rows, key=get_effective_rent)


def _split_urls(raw) -> list[str]:
    if raw is None:
        return []
    text = str(raw).strip()
    if not text or text.lower() == "nan":
        return []
    return [u.strip() for u in re.split(r"[,\s]+", text) if u.strip().startswith("http")]


def _manager_phone(row: dict, settings) -> str | None:
    for key in ("building_manager_phone", "manager_phone", "agent_phone"):
        value = row.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text and text.lower() != "nan":
            if not text.startswith("+") and text.isdigit():
                return f"+{text}"
            return text
    return None


def _resolve_shown_unit(text: str, conversation: Conversation, listings: list[dict]) -> dict | None:
    ids = conversation.listing_match_ids.split(",") if conversation.listing_match_ids else []
    rows = _ids_to_rows(listings, ids)
    offset = conversation.listing_offset or 0
    last_page = rows[max(0, offset - PAGE_SIZE) : offset] or rows[:PAGE_SIZE]
    shown_so_far = rows[:offset] or rows[:PAGE_SIZE]
    return extract_property_selection(text, last_page) or extract_property_selection(text, shown_so_far)


def handle_more_info(settings, text: str, conversation: Conversation) -> ReplyPayload | None:
    """Backward-compatible alias for unit follow-up after listings were shown."""
    return handle_unit_followup(settings, text, conversation)


def _wa_digits(phone: str) -> str:
    return re.sub(r"\D", "", phone or "")


def handover_link(settings, row: dict, lang: str) -> str:
    unit = row.get("unit_ar") if lang == "ar" else (row.get("unit_en") or row.get("unit_ar"))
    building = row.get("building_ar") if lang == "ar" else (row.get("building_en") or row.get("building_ar"))
    prefill = _msg("handover_prefill", lang, unit=unit or row.get("id"), building=building or "", id=row.get("id"))
    return f"https://wa.me/{_wa_digits(settings.handover_phone)}?text={quote(prefill)}"


def handle_unit_followup(settings, text: str, conversation: Conversation) -> ReplyPayload | None:
    """After units are shown, the customer picks one (number, "the second", "I want
    to rent it", more info, visit). We confirm the unit, send its video if there is
    one, and hand the chat over to the leasing team's WhatsApp number."""
    if not conversation.listing_match_ids:
        return None
    if not (is_unit_followup(text) or is_unit_choice(text)):
        return None

    lang = resolve_lang(text, conversation)
    listings = load_live_listings(settings)
    row = _resolve_shown_unit(text, conversation, listings)
    if row is None:
        return ReplyPayload(text=_msg("which_property", lang))

    # Keep focus on the chosen unit.
    conversation.listing_match_ids = str(row["id"])
    conversation.listing_offset = 1
    conversation.flow_stage = "shown"

    unit_summary = format_unit_card(row, lang)
    video_urls = _split_urls(row.get("video_urls"))
    image_urls = _split_urls(row.get("image_urls")) if not video_urls else []
    return ReplyPayload(
        text=_msg("handover", lang, unit=unit_summary, link=handover_link(settings, row, lang)),
        video_urls=video_urls,
        image_urls=image_urls,
        escalated=True,
        handover={"listing_ids": [str(row["id"])], "units": [format_unit_card(row, "ar")],
                  "reason": "wants_to_rent", "summary": ""},
    )


def _merge_criteria(criteria: QueryCriteria, override: QueryCriteria | None) -> QueryCriteria:
    if override:
        for field in (
            "district_en",
            "district_ar",
            "city",
            "building_en",
            "unit_type",
            "budget",
            "bedrooms",
            "area_sqm",
        ):
            override_value = getattr(override, field)
            if override_value is not None:
                setattr(criteria, field, override_value)
        for signal in override.signals:
            if signal not in criteria.signals:
                criteria.signals.append(signal)
        if not criteria.district_ar and criteria.district_en:
            criteria.district_ar = district_ar_for_en(criteria.district_en)
    return criteria


def _ask_detail_prompt(unit_type: str, lang: str, *, again: bool) -> str:
    if unit_type == "apartment":
        return _msg("ask_bedrooms_again" if again else "ask_bedrooms", lang)
    return _msg("ask_area_again" if again else "ask_area", lang)


def generate_listing_reply(
    settings,
    text: str,
    conversation: Conversation,
    criteria_override: QueryCriteria | None = None,
) -> tuple[str, ListingReplyState | None]:
    listings = load_live_listings(settings)
    lang = resolve_lang(text, conversation)
    stage = conversation.flow_stage

    if is_paging_request(text) and conversation.listing_match_ids:
        ids = conversation.listing_match_ids.split(",")
        rows = _ids_to_rows(listings, ids)
        offset = conversation.listing_offset or 0
        if offset >= len(rows):
            return _msg("no_more_units", lang), None
        reply, state = build_cards_reply(rows, offset=offset, lang=lang)
        return reply, state

    criteria = _merge_criteria(extract_criteria(text), criteria_override)

    # Numeric menu answer for the type question (1/2/3).
    if stage == "type" and not criteria.unit_type:
        choice = _TYPE_CHOICE_MAP.get(text.strip())
        if choice:
            criteria.unit_type = choice
            criteria.signals.append("type")

    # During the detail step, prefer bare-number parsing for bedrooms/area.
    if stage == "detail" and conversation.pref_unit_type == "apartment" and criteria.bedrooms is None:
        beds = extract_bedrooms(text)
        if beds is not None:
            criteria.bedrooms = beds
            criteria.signals.append("bedrooms")
    if (
        stage == "detail"
        and conversation.pref_unit_type in {"office", "showroom"}
        and criteria.area_sqm is None
    ):
        area = extract_area_sqm(text)
        if area is not None:
            criteria.area_sqm = area
            criteria.signals.append("area")

    # Unserved district named at any point → apologise + closest alternatives.
    unserved_key, unserved_ar = extract_unserved_district(text)
    if unserved_key:
        criteria.unit_type = criteria.unit_type or conversation.pref_unit_type
        criteria.bedrooms = criteria.bedrooms or (
            int(conversation.pref_bedrooms)
            if conversation.pref_bedrooms and conversation.pref_bedrooms > 0
            else None
        )
        criteria.area_sqm = criteria.area_sqm or (
            conversation.pref_area_sqm
            if conversation.pref_area_sqm and conversation.pref_area_sqm > 0
            else None
        )
        closest = find_closest_to_district(listings, unserved_key, criteria)
        unserved_label = unserved_key if lang == "en" else unserved_ar
        if not closest:
            return _msg("unserved_no_alt", lang, district=unserved_label), None
        label = _msg("unserved_with_alt", lang, district=unserved_label)
        conversation.flow_stage = "shown"
        reply, state = build_cards_reply(closest, offset=0, alternatives_label=label, lang=lang)
        return reply, state

    # Update stored slots with anything this message (or the router) provided.
    if criteria.unit_type:
        conversation.pref_unit_type = criteria.unit_type
        if (
            conversation.pref_district_en
            and conversation.pref_district_en not in _districts_with_type(listings, criteria.unit_type)
            and not criteria.district_en
        ):
            conversation.pref_district_en = None
            conversation.pref_bedrooms = None
            conversation.pref_area_sqm = None
    if criteria.district_en:
        conversation.pref_district_en = criteria.district_en

    if criteria.bedrooms is not None:
        conversation.pref_bedrooms = float(criteria.bedrooms)
    elif stage == "detail" and conversation.pref_unit_type == "apartment" and is_detail_skip(text):
        conversation.pref_bedrooms = DETAIL_ANY

    if criteria.area_sqm is not None:
        conversation.pref_area_sqm = float(criteria.area_sqm)
    elif (
        stage == "detail"
        and conversation.pref_unit_type in {"office", "showroom"}
        and is_detail_skip(text)
    ):
        conversation.pref_area_sqm = DETAIL_ANY

    # Optional budget if the customer volunteers it (we no longer ask for it).
    if criteria.budget:
        conversation.pref_budget = criteria.budget

    # Ask for the next missing slot: type → district/city → bedrooms or area.
    if not conversation.pref_unit_type:
        already_asked = stage == "type"
        conversation.flow_stage = "type"
        conversation.awaiting_district = False
        key = "ask_type_again" if already_asked else "ask_type"
        return _msg(key, lang), ListingReplyState([], 0, "awaiting", awaiting_district=False)

    if not conversation.pref_district_en:
        already_asked = stage == "district"
        conversation.flow_stage = "district"
        conversation.awaiting_district = True
        districts_text = build_ask_district_for_type(listings, conversation.pref_unit_type, lang)
        type_label = _TYPE_LABEL[conversation.pref_unit_type][lang]
        key = "ask_district_again" if already_asked else "ask_district"
        prompt = _msg(key, lang, type_label=type_label, districts=districts_text)
        return prompt, ListingReplyState([], 0, "awaiting", awaiting_district=True)

    conversation.awaiting_district = False
    if not _detail_ready(conversation):
        already_asked = stage == "detail"
        conversation.flow_stage = "detail"
        return (
            _ask_detail_prompt(conversation.pref_unit_type, lang, again=already_asked),
            ListingReplyState([], 0, "awaiting", awaiting_district=False),
        )

    # All slots known → best matches.
    conversation.flow_stage = "shown"
    bedrooms = None
    if conversation.pref_bedrooms and conversation.pref_bedrooms > 0:
        bedrooms = int(conversation.pref_bedrooms)
    area_sqm = None
    if conversation.pref_area_sqm and conversation.pref_area_sqm > 0:
        area_sqm = float(conversation.pref_area_sqm)
    budget = conversation.pref_budget if conversation.pref_budget and conversation.pref_budget > 0 else None

    search = QueryCriteria(
        district_en=conversation.pref_district_en,
        district_ar=district_ar_for_en(conversation.pref_district_en),
        unit_type=conversation.pref_unit_type,
        budget=budget,
        bedrooms=bedrooms,
        area_sqm=area_sqm,
        raw_text=text,
        signals=["district", "type"],
    )

    matches = _sort_matches(filter_listings(listings, search), search)

    if matches:
        intro = _msg("best_matches_intro", lang, summary=_slot_summary(conversation, lang))
        reply, state = build_cards_reply(matches, offset=0, lang=lang)
        reply = f"{intro}\n\n{reply}"
        state.query_key = search.query_key
        return reply, state

    # Nothing matches exactly → same district, same type, relaxed size first.
    district_label = _district_label(search.district_en, search.district_ar, lang)
    in_district = [
        row
        for row in listings
        if row.get("district_en") == search.district_en
        and (not search.unit_type or row.get("type") == search.unit_type)
    ]
    if in_district:
        label = _msg("same_district_no_exact", lang, district=district_label)
        reply, state = build_cards_reply(
            _sort_matches(in_district, search),
            offset=0,
            alternatives_label=label,
            lang=lang,
        )
        state.query_key = search.query_key
        return reply, state

    closest = find_closest_to_district(listings, search.district_en, search)
    if closest:
        label = _msg("unserved_with_alt", lang, district=district_label)
        reply, state = build_cards_reply(closest, offset=0, alternatives_label=label, lang=lang)
        return reply, state

    alternatives = find_alternatives(listings, search)
    if not alternatives:
        reset_flow(conversation)
        return _msg("no_match_ask_district", lang), ListingReplyState([], 0, "awaiting", awaiting_district=True)
    label = _msg("alternatives_label", lang, query=criteria.raw_text.strip())
    reply, state = build_cards_reply(alternatives, offset=0, alternatives_label=label, lang=lang)
    return reply, state
