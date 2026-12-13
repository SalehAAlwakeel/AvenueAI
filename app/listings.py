from pathlib import Path

import pandas as pd

from app.config import Settings

TYPE_KEYWORDS: dict[str, list[str]] = {
    "apartment": ["apartment", "flat", "شقة", "شقه", "شقق", "استوديو", "سكن", "سكني", "سكنية"],
    "office": ["office", "مكتب", "مكاتب"],
    "showroom": ["showroom", "shop", "معرض", "معارض", "محل", "محلات", "تجاري"],
}

DISTRICT_KEYWORDS: dict[str, list[str]] = {
    "Al Olaya": ["olaya", "العليا"],
    "Al Izdihar": ["izdihar", "الازدهار", "ازدهار"],
    "Al Mursalat": ["mursalat", "المرسلات", "مرسلات"],
    "Al Malaz": ["malaz", "الملز", "ملز"],
    "Al Nuzha": ["nuzha", "النزهة", "نزهة", "nada", "ندى"],
    "Al Kharj (city)": ["kharj", "الخرج", "خرج"],
}

DISTRICT_AR_MAP: dict[str, str] = {
    "Al Olaya": "العليا",
    "Al Izdihar": "الازدهار",
    "Al Mursalat": "المرسلات",
    "Al Malaz": "الملز",
    "Al Nuzha": "النزهة",
    "Al Kharj (city)": "الخرج",
}

BUILDING_KEYWORDS: dict[str, list[str]] = {
    "Olaya Avenue": ["olaya avenue", "العليا افنيو", "عليا افنيو"],
    "Izdihar Avenue": ["izdihar avenue", "الازدهار افنيو", "ازدهار افنيو"],
    "Mursalat Avenue": ["mursalat avenue", "المرسلات افنيو"],
    "Nada Avenue": ["nada avenue", "ندى افنيو", "ندا افنيو"],
    "Saleh Avenue": ["saleh avenue", "صالح افنيو"],
    "Waha Avenue": ["waha avenue", "الواحة افنيو", "واحة افنيو", "waha office"],
    "Tuwaiq Avenue": ["tuwaiq avenue", "طويق افنيو"],
}

_listings_cache: tuple[float, list[dict]] | None = None
_rules_cache: tuple[float, str] | None = None


def _normalize(text: str) -> str:
    return text.lower().strip()


def district_ar_for_en(district_en: str | None) -> str | None:
    if not district_en:
        return None
    return DISTRICT_AR_MAP.get(district_en)


def _mentions_riyadh(text: str) -> bool:
    lowered = _normalize(text)
    return "riyadh" in lowered or "الرياض" in lowered or "رياض" in lowered


def _extract_budget(text: str) -> float | None:
    import re

    matches = re.findall(r"\d{4,7}", text.replace(",", ""))
    if not matches:
        return None
    return float(max(int(value) for value in matches))


def get_effective_rent(row: dict) -> float:
    return float(row.get("rent_annual") or 0)


def load_live_listings(settings: Settings) -> list[dict]:
    global _listings_cache

    path = Path(settings.listings_file)
    mtime = path.stat().st_mtime
    if _listings_cache and _listings_cache[0] == mtime:
        return _listings_cache[1]

    df = pd.read_excel(path, sheet_name="listings")
    live = df[df["bot_ready"].astype(str).str.lower() == "yes"].copy()
    records = live.to_dict(orient="records")
    cleaned: list[dict] = []
    for row in records:
        cleaned.append(
            {
                key: None if value is None or (isinstance(value, float) and pd.isna(value)) else value
                for key, value in row.items()
            }
        )
    _listings_cache = (mtime, cleaned)
    return cleaned


def load_bot_rules(settings: Settings) -> str:
    global _rules_cache

    path = Path(settings.listings_file)
    mtime = path.stat().st_mtime
    if _rules_cache and _rules_cache[0] == mtime:
        return _rules_cache[1]

    df = pd.read_excel(path, sheet_name="README", header=None)
    lines = [str(value).strip() for value in df.iloc[:, 0].dropna() if str(value).strip() and str(value) != "nan"]
    rules = "\n".join(lines)
    _rules_cache = (mtime, rules)
    return rules


def _score_listing(text: str, row: dict, criteria) -> int:
    lowered = _normalize(text)
    score = 0

    if criteria.district_en and row.get("district_en") == criteria.district_en:
        score += 10
    if criteria.building_en and row.get("building_en") == criteria.building_en:
        score += 8
    if criteria.unit_type and row.get("type") == criteria.unit_type:
        score += 5
    if criteria.bedrooms and row.get("bedrooms") is not None:
        if int(row["bedrooms"]) == criteria.bedrooms:
            score += 4
    area_target = getattr(criteria, "area_sqm", None)
    if area_target and row.get("area_sqm") is not None:
        diff = abs(float(row["area_sqm"]) - float(area_target))
        if diff <= 20:
            score += 4
        elif diff <= 50:
            score += 2

    for district, keys in DISTRICT_KEYWORDS.items():
        if district == row.get("district_en") and any(key in lowered or key in text for key in keys):
            score += 4

    for building, keys in BUILDING_KEYWORDS.items():
        if building == row.get("building_en") and any(key in lowered or key in text for key in keys):
            score += 5

    for unit_type, keys in TYPE_KEYWORDS.items():
        if row.get("type") == unit_type and any(key in lowered or key in text for key in keys):
            score += 3

    if row.get("building_ar") and str(row["building_ar"]) in text:
        score += 5
    if row.get("district_ar") and str(row["district_ar"]) in text:
        score += 4

    return score


def filter_listings(listings: list[dict], criteria) -> list[dict]:
    filtered: list[dict] = []

    for row in listings:
        if criteria.city == "Riyadh" and row.get("district_en") == "Al Kharj (city)":
            continue
        if criteria.city == "Al Kharj" and row.get("district_en") != "Al Kharj (city)":
            continue
        if _mentions_riyadh(criteria.raw_text) and row.get("district_en") == "Al Kharj (city)":
            continue

        if criteria.district_en and row.get("district_en") != criteria.district_en:
            continue
        if criteria.building_en and row.get("building_en") != criteria.building_en:
            continue
        if criteria.unit_type and row.get("type") != criteria.unit_type:
            continue
        if criteria.bedrooms is not None:
            if row.get("bedrooms") is None or int(row["bedrooms"]) != criteria.bedrooms:
                continue
        area_target = getattr(criteria, "area_sqm", None)
        if area_target is not None:
            if row.get("area_sqm") is None:
                continue
            row_area = float(row["area_sqm"])
            # Soft match: within 25% or 40 sqm of the requested size.
            if abs(row_area - area_target) > max(40.0, area_target * 0.25):
                continue
        if criteria.budget is not None and get_effective_rent(row) > criteria.budget:
            continue

        filtered.append(row)

    return filtered


def sort_listings(listings: list[dict], criteria, text: str) -> list[dict]:
    area_target = getattr(criteria, "area_sqm", None)
    if area_target is not None:
        return sorted(
            listings,
            key=lambda row: abs(float(row.get("area_sqm") or 0) - area_target),
        )
    if criteria.budget is not None:
        return sorted(listings, key=get_effective_rent)
    return sorted(listings, key=lambda row: _score_listing(text, row, criteria), reverse=True)


def find_alternatives(listings: list[dict], criteria) -> list[dict]:
    attempts = [
        criteria,
        _without(criteria, "unit_type"),
        _without(criteria, "district_en", "district_ar"),
        _with_relaxed_budget(criteria, 1.15),
    ]

    seen: set[str] = set()
    alternatives: list[dict] = []

    for attempt in attempts:
        matches = sort_listings(filter_listings(listings, attempt), attempt, criteria.raw_text)
        for row in matches:
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            alternatives.append(row)
            if len(alternatives) >= 5:
                return alternatives

    return alternatives


def _without(criteria, *fields: str):
    from dataclasses import replace

    updates = {field: None for field in fields}
    if "district_en" in fields:
        updates["district_ar"] = None
    updated = replace(criteria, **updates)
    updated.signals = [signal for signal in criteria.signals if signal not in fields]
    return updated


def _with_relaxed_budget(criteria, factor: float):
    from dataclasses import replace

    if criteria.budget is None:
        return criteria
    return replace(criteria, budget=criteria.budget * factor)


def get_served_districts(listings: list[dict]) -> list[dict]:
    buckets: dict[str, dict] = {}
    for row in listings:
        district_en = row.get("district_en")
        if not district_en:
            continue
        district_ar = row.get("district_ar") or district_ar_for_en(district_en) or district_en
        bucket_key = f"{row.get('city')}|{district_en}|{district_ar}"
        bucket = buckets.setdefault(
            bucket_key,
            {
                "district_en": district_en,
                "district_ar": district_ar,
                "city": row.get("city") or "Riyadh",
                "count": 0,
                "types": {},
            },
        )
        bucket["count"] += 1
        unit_type = row.get("type_ar") or row.get("type") or "وحدة"
        bucket["types"][unit_type] = bucket["types"].get(unit_type, 0) + 1

    def sort_key(item: dict) -> tuple:
        city = str(item.get("city") or "")
        return (0 if city.lower() == "riyadh" else 1, str(item["district_ar"]))

    return sorted(buckets.values(), key=sort_key)


def count_units_in_district(listings: list[dict], district_en: str) -> int:
    return sum(1 for row in listings if row.get("district_en") == district_en)


def find_closest_to_district(
    listings: list[dict],
    unserved_key: str,
    criteria,
) -> list[dict]:
    from app.districts import PROXIMITY_TO_SERVED

    served_order = PROXIMITY_TO_SERVED.get(unserved_key, [])
    chosen: list[dict] = []
    seen: set[str] = set()

    for district_en in served_order:
        for row in listings:
            if row.get("district_en") != district_en or row["id"] in seen:
                continue
            if criteria.unit_type and row.get("type") != criteria.unit_type:
                continue
            if criteria.budget is not None and get_effective_rent(row) > criteria.budget:
                continue
            seen.add(row["id"])
            chosen.append(row)
            if len(chosen) >= 5:
                return chosen

    for row in sort_listings(listings, criteria, criteria.raw_text):
        if row["id"] in seen:
            continue
        if criteria.city == "Riyadh" and row.get("district_en") == "Al Kharj (city)":
            continue
        seen.add(row["id"])
        chosen.append(row)
        if len(chosen) >= 5:
            break

    return chosen

