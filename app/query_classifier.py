import re
from dataclasses import dataclass, field

from app.districts import OTHER_DISTRICT_AR, OTHER_DISTRICT_KEYWORDS
from app.listings import (
    BUILDING_KEYWORDS,
    DISTRICT_KEYWORDS,
    TYPE_KEYWORDS,
    _extract_budget,
    district_ar_for_en,
    _mentions_riyadh,
    _normalize,
)

PAGING_KEYWORDS = [
    "send the rest",
    "send more",
    "the rest",
    "more units",
    "show more",
    "أرسل الباقي",
    "ارسل الباقي",
    "الباقي",
    "المزيد",
    "كمل",
    "باقي الوحدات",
    "ورّني الباقي",
]

BROAD_PHRASES = [
    "what do you have",
    "what's available",
    "whats available",
    "any vacancies",
    "any available",
    "وش المتوفر",
    "ايش المتوفر",
    "إيش المتوفر",
    "عندكم شواغر",
    "عندكم شاغر",
    "شو عندكم",
    "وش عندكم",
    "أبغى أستأجر",
    "ابغى استأجر",
    "أبي أستأجر",
    "ابي استاجر",
    "looking to rent",
    "want to rent",
]


@dataclass
class QueryCriteria:
    district_en: str | None = None
    district_ar: str | None = None
    city: str | None = None
    building_en: str | None = None
    unit_type: str | None = None
    budget: float | None = None
    bedrooms: int | None = None
    raw_text: str = ""
    signals: list[str] = field(default_factory=list)

    @property
    def is_specific(self) -> bool:
        return bool(self.signals)

    @property
    def query_key(self) -> str:
        parts = [
            self.district_en or "",
            self.city or "",
            self.building_en or "",
            self.unit_type or "",
            str(int(self.budget)) if self.budget else "",
            str(self.bedrooms or ""),
        ]
        return "|".join(parts)


def is_paging_request(text: str) -> bool:
    lowered = _normalize(text)
    return any(k in lowered for k in PAGING_KEYWORDS)


def is_listing_query(text: str) -> bool:
    lowered = _normalize(text)
    if is_paging_request(text):
        return True
    if any(p in lowered for p in BROAD_PHRASES):
        return True

    keywords = [
        "rent", "rental", "available", "vacancy", "vacancies", "listing", "listings", "property",
        "properties", "apartment", "office", "showroom", "price", "budget", "bedroom",
        "unit", "units", "inventory", "location", "locations", "area", "areas",
        "district", "districts", "how many", "where are", "do you have", "do you serve",
        "إيجار", "ايجار", "تأجير", "متاح", "شقة", "مكتب", "معرض", "سعر", "ميزانية",
        "غرف", "عقار", "وحدات", "وحدة", "مبنى", "شاغر", "شواغر", "متوفر", "متوفرة",
        "الرياض", "riyadh", "الأحياء", "احياء", "حي ", "فين", "وين",
    ]
    return any(k in lowered for k in keywords)


def extract_criteria(text: str) -> QueryCriteria:
    criteria = QueryCriteria(raw_text=text)
    lowered = _normalize(text)

    for district_en, keys in DISTRICT_KEYWORDS.items():
        if any(k in lowered or k in text for k in keys):
            criteria.district_en = district_en
            criteria.signals.append("district")
            break

    if any(k in lowered or k in text for k in ["kharj", "الخرج", "خرج"]):
        criteria.city = "Al Kharj"
        if "city" not in criteria.signals:
            criteria.signals.append("city")
    elif _mentions_riyadh(text):
        criteria.city = "Riyadh"
        criteria.signals.append("city")

    for building_en, keys in BUILDING_KEYWORDS.items():
        if any(k in lowered or k in text for k in keys):
            criteria.building_en = building_en
            criteria.signals.append("building")
            break

    for unit_type, keys in TYPE_KEYWORDS.items():
        if any(k in lowered or k in text for k in keys):
            criteria.unit_type = unit_type
            criteria.signals.append("type")
            break

    budget = _extract_budget(text)
    if budget is not None:
        criteria.budget = budget
        criteria.signals.append("budget")

    bedroom_match = re.search(r"(\d+)\s*(?:bedroom|bed|br|غرف|غرفة|غرفه)", lowered)
    if bedroom_match:
        criteria.bedrooms = int(bedroom_match.group(1))
        criteria.signals.append("bedrooms")
    else:
        arabic_digit = re.search(r"[١٢٣٤٥](?:\s*(?:غرف|غرفة|bedroom))", text)
        if arabic_digit:
            mapping = {"١": 1, "٢": 2, "٣": 3, "٤": 4, "٥": 5}
            criteria.bedrooms = mapping.get(arabic_digit.group(0)[0], int(arabic_digit.group(0)[0]))
            criteria.signals.append("bedrooms")

    if criteria.district_en:
        criteria.district_ar = district_ar_for_en(criteria.district_en)

    return criteria


def extract_unserved_district(text: str) -> tuple[str | None, str | None]:
    """Return (district_key, district_ar_label) for a district we do not inventory."""
    lowered = _normalize(text)
    for district_key, keys in OTHER_DISTRICT_KEYWORDS.items():
        if any(key in lowered or key in text for key in keys):
            return district_key, OTHER_DISTRICT_AR.get(district_key, district_key)
    return None, None


MORE_INFO_KEYWORDS = [
    "more info", "more details", "more information", "tell me more", "know more",
    "info about", "details about", "interested in",
    "تفاصيل", "تفاصيل اكثر", "تفاصيل أكثر", "معلومات اكثر", "معلومات أكثر",
    "أبغى أعرف", "ابغى اعرف", "أبي أعرف", "ابي اعرف", "مهتم في", "مهتم ب",
    "اعرف اكثر", "أعرف أكثر", "زودني", "صور", "الصور", "photos", "pictures", "images",
]

BUDGET_SKIP_KEYWORDS = [
    "any", "no budget", "open budget", "doesn't matter", "dont care", "don't care",
    "flexible", "skip", "whatever",
    "مفتوح", "ما يهم", "مايهم", "ما عندي ميزانية", "اي شي", "أي شي", "مو مهم", "عادي",
]

_ORDINAL_MAP = {
    "first": 0, "1st": 0, "الأول": 0, "الاول": 0, "الأولى": 0, "الاولى": 0,
    "second": 1, "2nd": 1, "الثاني": 1, "الثانية": 1,
    "third": 2, "3rd": 2, "الثالث": 2, "الثالثة": 2,
}


def is_more_info_request(text: str) -> bool:
    lowered = _normalize(text)
    return any(k in lowered for k in MORE_INFO_KEYWORDS)


def is_budget_skip(text: str) -> bool:
    lowered = _normalize(text)
    return any(k in lowered for k in BUDGET_SKIP_KEYWORDS)


def extract_property_selection(text: str, shown_rows: list[dict]) -> dict | None:
    """Figure out which of the recently shown units the customer means.

    Matches by ordinal (first/الأول), plain choice number (1-3), unit number
    (e.g. "رقم 8" / "unit 8"), or falls back to the only shown unit.
    """
    if not shown_rows:
        return None
    lowered = _normalize(text)

    for word, idx in _ORDINAL_MAP.items():
        if word in lowered and idx < len(shown_rows):
            return shown_rows[idx]

    numbers = re.findall(r"\d+", text)
    if numbers:
        # Unit number as written in unit_ar (e.g. "شقة رقم 8") takes priority.
        for row in shown_rows:
            unit_ar = str(row.get("unit_ar") or "")
            unit_numbers = re.findall(r"\d+", unit_ar)
            if unit_numbers and numbers[0] in unit_numbers:
                return row
        choice = int(numbers[0])
        if 1 <= choice <= len(shown_rows):
            return shown_rows[choice - 1]

    if len(shown_rows) == 1:
        return shown_rows[0]
    return None


def needs_district_selection(criteria: QueryCriteria) -> bool:
    """True when the customer has not narrowed to a district or building yet."""
    return not criteria.district_en and not criteria.building_en


def is_district_only_reply(text: str) -> bool:
    criteria = extract_criteria(text)
    if criteria.district_en and len(criteria.signals) == 1:
        return True
    unserved_key, _ = extract_unserved_district(text)
    return unserved_key is not None and len(text.strip()) < 40


def classify_query(text: str) -> str:
    if any(p in _normalize(text) for p in BROAD_PHRASES) and not extract_criteria(text).is_specific:
        return "BROAD"
    criteria = extract_criteria(text)
    return "SPECIFIC" if criteria.is_specific else "BROAD"
