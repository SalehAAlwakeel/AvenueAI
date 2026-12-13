"""Language detection and English-side formatting helpers.

The source data (Excel) only carries Arabic unit descriptions (unit_ar,
fit_out), so English replies re-derive a label from that text instead of
requiring a parallel English column.
"""

import re

_ARABIC_RE = re.compile(r"[؀-ۿ]")
_LATIN_RE = re.compile(r"[A-Za-z]")

TYPE_EN: dict[str, str] = {
    "apartment": "Apartment",
    "office": "Office",
    "showroom": "Showroom",
}

_FLOOR_EN: dict[str, str] = {
    "الأرضي": "Ground Floor",
    "الأول": "1st Floor",
    "الثاني": "2nd Floor",
    "الثالث": "3rd Floor",
    "الرابع": "4th Floor",
    "الخامس": "5th Floor",
}

_ROOF_ANNEX_AR = "ملحق السطح"
_ROOF_ANNEX_EN = "Roof Annex"

_FIT_OUT_EN: dict[str, str] = {
    "مجهز بالكامل": "Fully fitted",
    "غير مجهز": "Unfitted (shell & core)",
    "مجهز جزئيًا": "Partially fitted",
    "مجهز بالكامل بدون مكيفات، دورين": "Fully fitted (no A/C), two floors",
    "مجهز بالكامل كمقهى، جاهز للتشغيل فورًا": "Fully fitted as a cafe, ready to operate immediately",
}

TYPE_AR_TO_EN: dict[str, str] = {
    "مكتب": "Office",
    "شقة": "Apartment",
    "معرض": "Showroom",
    "وحدة": "Unit",
}


def detect_lang(text: str) -> str:
    """Best-effort language detection: Arabic script wins, else Latin, else Arabic default."""
    if not text:
        return "ar"
    if _ARABIC_RE.search(text):
        return "ar"
    if _LATIN_RE.search(text):
        return "en"
    return "ar"


def is_lang_ambiguous(text: str) -> bool:
    """True when the message has no clear Arabic/Latin script (numbers, yes/ok, emoji)."""
    if not text or not text.strip():
        return True
    return not _ARABIC_RE.search(text) and not _LATIN_RE.search(text)


def resolve_lang(text: str, conversation=None, *, default: str = "ar") -> str:
    """Prefer sticky conversation language for ambiguous messages (e.g. '200', 'yes')."""
    detected = detect_lang(text)
    pref = getattr(conversation, "pref_lang", None) if conversation is not None else None
    if is_lang_ambiguous(text) and pref in {"ar", "en"}:
        return pref
    # Clear script signal — update sticky preference when a conversation is provided.
    if conversation is not None and not is_lang_ambiguous(text):
        conversation.pref_lang = detected
    if not is_lang_ambiguous(text):
        return detected
    return pref if pref in {"ar", "en"} else default


def lang_name(lang: str) -> str:
    return "English" if lang == "en" else "Arabic"


def fit_out_en(value: str | None) -> str | None:
    if not value:
        return value
    return _FIT_OUT_EN.get(value, value)


def floor_label_en(unit_ar: str | None) -> str | None:
    if not unit_ar:
        return None
    if _ROOF_ANNEX_AR in unit_ar:
        return _ROOF_ANNEX_EN
    match = re.search(r"الدور\s+([\w؀-ۿ]+)", unit_ar)
    if not match:
        return None
    return _FLOOR_EN.get(match.group(1))


def unit_label_en(row: dict) -> str:
    unit_ar = str(row.get("unit_ar") or "")
    type_en = TYPE_EN.get(row.get("type"), str(row.get("type") or "Unit").title())

    number_match = re.search(r"(\d[\d٠-٩\-أ-ي]*)", unit_ar)
    number = number_match.group(1) if number_match else None

    label = f"{type_en} No. {number}" if number else type_en
    floor = floor_label_en(unit_ar)
    if floor:
        label += f" - {floor}"
    return label
