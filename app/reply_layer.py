import re
from dataclasses import dataclass

import pandas as pd

from app.districts import SERVED_DISTRICT_AR
from app.i18n import (
    TYPE_AR_TO_EN,
    detect_lang,
    fit_out_en,
    floor_label_en,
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
    sort_listings,
)
from app.models import Conversation
from app.query_classifier import (
    QueryCriteria,
    extract_criteria,
    extract_property_selection,
    extract_unserved_district,
    is_budget_skip,
    is_more_info_request,
    is_paging_request,
)

# Business rule (README sheet): maximum 3 listings per reply.
PAGE_SIZE = 3

# Sentinel stored in Conversation.pref_budget meaning "customer said any budget".
BUDGET_ANY = 0.0

_MESSAGES: dict[str, dict[str, str]] = {
    "no_more_units": {
        "ar": "ما عندي وحدات إضافية في هالبحث. تحب نحجز لك موعد معاينة؟",
        "en": "I don't have any more units for this search. Would you like to book a viewing?",
    },
    "unserved_no_alt": {
        "ar": (
            "عذراً، ما عندنا حالياً عقارات متاحة في حي {district}. "
            "لو تحب، أرسل لي نوع الوحدة أو ميزانيتك عشان أرشّح لك البدائل."
        ),
        "en": (
            "Sorry, we don't currently have properties available in {district} district. "
            "If you'd like, send me the unit type or your budget and I'll suggest alternatives."
        ),
    },
    "unserved_with_alt": {
        "ar": "عذراً، ما عندنا حالياً عقارات متاحة في حي {district}.\n\nأقرب الوحدات المتوفرة لدينا:",
        "en": (
            "Sorry, we don't currently have properties available in {district} district.\n\n"
            "Here are the closest available units:"
        ),
    },
    "same_district_no_exact": {
        "ar": "ما عندي طلبك بالضبط في حي {district}، لكن هذا المتوفر في نفس الحي:",
        "en": "I don't have your exact request in {district} district, but here's what's available in the same district:",
    },
    "no_match_ask_district": {
        "ar": "حالياً ما عندي وحدة مطابقة لطلبك. أرسل لي الحي المفضل عشان أرسل لك المتاح فيه.",
        "en": "I don't currently have a unit matching your request. Send me your preferred district and I'll share what's available there.",
    },
    "alternatives_label": {
        "ar": "ما عندي {query}، لكن أقرب المتوفر:",
        "en": "I don't have {query}, but here's the closest match:",
    },
    "district_intro": {
        "ar": "الوحدات المتاحة في حي {district}:",
        "en": "Available units in {district} district:",
    },
    "ask_type": {
        "ar": (
            "أهلاً بك في بيت المنهاج 🏢\n\n"
            "عشان أرشّح لك أنسب وحدة، أي نوع تبحث عنه؟\n"
            "1️⃣ شقة سكنية 🏠\n2️⃣ مكتب 🏢\n3️⃣ معرض/محل تجاري 🏬"
        ),
        "en": (
            "Welcome to Bait Al-Minhaj 🏢\n\n"
            "To find the best unit for you, what type are you looking for?\n"
            "1️⃣ Apartment 🏠\n2️⃣ Office 🏢\n3️⃣ Showroom/Shop 🏬"
        ),
    },
    "ask_type_again": {
        "ar": "ممكن توضح نوع الوحدة؟ شقة 🏠 · مكتب 🏢 · معرض 🏬",
        "en": "Could you clarify the unit type? Apartment 🏠 · Office 🏢 · Showroom 🏬",
    },
    "ask_district": {
        "ar": "ممتاز! هذي الأحياء اللي فيها {type_label} متاحة:\n\n{districts}\n\nأي حي يناسبك؟",
        "en": "Great! These districts have available {type_label}s:\n\n{districts}\n\nWhich district suits you?",
    },
    "ask_district_again": {
        "ar": "ما قدرت أحدد الحي. اختر من الأحياء المتاحة:\n\n{districts}",
        "en": "I couldn't identify the district. Please pick one of the available districts:\n\n{districts}",
    },
    "ask_budget": {
        "ar": "وكم ميزانيتك السنوية تقريباً بالريال؟ (أو قل «مفتوح» وأعرض لك كل الخيارات)",
        "en": "And what's your approximate annual budget in SAR? (or say \"any\" and I'll show all options)",
    },
    "best_matches_intro": {
        "ar": "هذي أفضل الخيارات المناسبة لطلبك ({summary}):",
        "en": "Here are the best matches for your needs ({summary}):",
    },
    "which_property": {
        "ar": "أي وحدة تقصد؟ أرسل رقمها (1، 2 أو 3) أو رقم الوحدة نفسها.",
        "en": "Which unit do you mean? Send its number (1, 2 or 3) or the unit number itself.",
    },
    "more_info_escalation": {
        "ar": (
            "تم تسجيل اهتمامك بـ:\n{unit}\n\n"
            "وكيلنا بيتواصل معك قريباً بكل التفاصيل والصور 📸\n"
            "للتواصل المباشر: {phone}"
        ),
        "en": (
            "Noted your interest in:\n{unit}\n\n"
            "Our agent will contact you shortly with full details and photos 📸\n"
            "Direct contact: {phone}"
        ),
    },
}

_TYPE_LABEL = {
    "apartment": {"ar": "شقق", "en": "apartment"},
    "office": {"ar": "مكاتب", "en": "office"},
    "showroom": {"ar": "معارض", "en": "showroom"},
}

_TYPE_CHOICE_MAP = {"1": "apartment", "١": "apartment", "2": "office", "٢": "office", "3": "showroom", "٣": "showroom"}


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
    escalated: bool = False

    def __post_init__(self):
        if self.image_urls is None:
            self.image_urls = []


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
        detail = " · ".join(parts) if parts else "—"
    else:
        area = _safe_int(row.get("area_sqm"))
        fit_out = row.get("fit_out") or "—"
        detail = f"{area} م² · {fit_out}" if area is not None else f"— · {fit_out}"

    return f"{header}\n{detail}\n{format_price_line(row)}"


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
        detail = " · ".join(parts) if parts else "—"
    else:
        area = _safe_int(row.get("area_sqm"))
        fit_out = fit_out_en(row.get("fit_out")) or "—"
        detail = f"{area} sqm · {fit_out}" if area is not None else f"— · {fit_out}"

    return f"{header}\n{detail}\n{_format_price_line_en(row)}"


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

    lines.append("أي حي تفضل؟ أرسل اسم الحي عشان أرسل لك الوحدات المتاحة فيه.")
    return "\n".join(lines).strip()


def _closing_line(remaining: int, lang: str = "ar") -> str:
    if lang == "en":
        if remaining > 0:
            return f"I have {remaining} more matching units. Want me to send them, or shall we book a viewing?"
        return "Would you like to book a viewing for one of these?"

    if remaining > 0:
        return f"عندي {remaining} وحدة ثانية مطابقة. تحب أرسلها، ولا نحجز لك موعد معاينة؟"
    return "تحب نحجز لك موعد معاينة لوحدة من هذي؟"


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


def _slot_summary(conversation: Conversation, lang: str) -> str:
    type_label = _TYPE_LABEL.get(conversation.pref_unit_type or "", {}).get(lang, conversation.pref_unit_type or "")
    district = _district_label(
        conversation.pref_district_en,
        district_ar_for_en(conversation.pref_district_en),
        lang,
    )
    budget = conversation.pref_budget
    if lang == "en":
        parts = [type_label, district]
        if budget and budget > 0:
            parts.append(f"up to SAR {_fmt_price(budget)}")
        return " · ".join(p for p in parts if p)
    parts = [type_label, f"حي {district}" if district else ""]
    if budget and budget > 0:
        parts.append(f"بميزانية {_fmt_price(budget)} ريال")
    return " · ".join(p for p in parts if p)


def _sort_by_budget_fit(rows: list[dict], budget: float | None) -> list[dict]:
    if budget and budget > 0:
        return sorted(rows, key=lambda row: abs(get_effective_rent(row) - budget))
    return sorted(rows, key=get_effective_rent)


def handle_more_info(settings, text: str, conversation: Conversation) -> ReplyPayload | None:
    """Customer wants details/photos on a shown unit → photos (if any) + agent handoff."""
    if not conversation.listing_match_ids:
        return None

    lang = detect_lang(text)
    listings = load_live_listings(settings)
    ids = conversation.listing_match_ids.split(",")
    rows = _ids_to_rows(listings, ids)
    offset = conversation.listing_offset or 0
    last_page = rows[max(0, offset - PAGE_SIZE) : offset] or rows[:PAGE_SIZE]
    shown_so_far = rows[:offset] or rows[:PAGE_SIZE]

    # Ordinals ("the first one") refer to the latest page; explicit unit
    # numbers may refer to any unit already shown in this search.
    row = extract_property_selection(text, last_page) or extract_property_selection(text, shown_so_far)
    if row is None:
        return ReplyPayload(text=_msg("which_property", lang))

    image_urls: list[str] = []
    raw_urls = row.get("image_urls")
    if raw_urls and str(raw_urls).strip() and str(raw_urls).lower() != "nan":
        image_urls = [u.strip() for u in re.split(r"[,\s]+", str(raw_urls)) if u.strip().startswith("http")]

    unit_summary = format_unit_card(row, lang)
    conversation.status = "human"
    reset_flow(conversation)
    return ReplyPayload(
        text=_msg("more_info_escalation", lang, unit=unit_summary, phone=settings.agent_phone),
        image_urls=image_urls,
        escalated=True,
    )


def _merge_criteria(criteria: QueryCriteria, override: QueryCriteria | None) -> QueryCriteria:
    if override:
        for field in ("district_en", "district_ar", "city", "building_en", "unit_type", "budget", "bedrooms"):
            override_value = getattr(override, field)
            if override_value is not None:
                setattr(criteria, field, override_value)
        for signal in override.signals:
            if signal not in criteria.signals:
                criteria.signals.append(signal)
        if not criteria.district_ar and criteria.district_en:
            criteria.district_ar = district_ar_for_en(criteria.district_en)
    return criteria


def generate_listing_reply(
    settings,
    text: str,
    conversation: Conversation,
    criteria_override: QueryCriteria | None = None,
) -> tuple[str, ListingReplyState | None]:
    listings = load_live_listings(settings)
    lang = detect_lang(text)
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

    # Unserved district named at any point → apologise + closest alternatives.
    unserved_key, unserved_ar = extract_unserved_district(text)
    if unserved_key:
        criteria.unit_type = criteria.unit_type or conversation.pref_unit_type
        criteria.budget = criteria.budget or (conversation.pref_budget or None)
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
        if conversation.pref_district_en and conversation.pref_district_en not in _districts_with_type(
            listings, criteria.unit_type
        ) and not criteria.district_en:
            # District from a previous search doesn't offer the new type — re-ask.
            conversation.pref_district_en = None
    if criteria.district_en:
        conversation.pref_district_en = criteria.district_en
    if criteria.budget:
        conversation.pref_budget = criteria.budget
    elif stage == "budget" and is_budget_skip(text):
        conversation.pref_budget = BUDGET_ANY

    # Ask for the next missing slot: type → district → budget.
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
    if conversation.pref_budget is None:
        conversation.flow_stage = "budget"
        return _msg("ask_budget", lang), ListingReplyState([], 0, "awaiting", awaiting_district=False)

    # All slots known → best matches.
    conversation.flow_stage = "shown"
    search = QueryCriteria(
        district_en=conversation.pref_district_en,
        district_ar=district_ar_for_en(conversation.pref_district_en),
        unit_type=conversation.pref_unit_type,
        budget=conversation.pref_budget if conversation.pref_budget else None,
        bedrooms=criteria.bedrooms,
        raw_text=text,
        signals=["district", "type"],
    )

    matches = _sort_by_budget_fit(filter_listings(listings, search), search.budget)

    if matches:
        intro = _msg("best_matches_intro", lang, summary=_slot_summary(conversation, lang))
        reply, state = build_cards_reply(matches, offset=0, lang=lang)
        reply = f"{intro}\n\n{reply}"
        state.query_key = search.query_key
        return reply, state

    # Nothing matches exactly → same district, other types/budgets first.
    district_label = _district_label(search.district_en, search.district_ar, lang)
    in_district = [row for row in listings if row.get("district_en") == search.district_en]
    if in_district:
        label = _msg("same_district_no_exact", lang, district=district_label)
        district_units = _sort_by_budget_fit(
            [row for row in in_district if not search.budget or get_effective_rent(row) <= search.budget],
            search.budget,
        ) or _sort_by_budget_fit(in_district, search.budget)
        reply, state = build_cards_reply(district_units, offset=0, alternatives_label=label, lang=lang)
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
