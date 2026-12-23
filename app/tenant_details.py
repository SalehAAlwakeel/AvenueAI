"""Read "tenant name, building, unit number, contact number" from whatever the tenant typed."""

import json
import re

from app.crm import normalize_phone

FIELDS = ("name", "building", "unit", "contact")
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_PHONES = [re.compile(p) for p in (
    r"(?<!\d)(?:(?:\+|00)?966[ \-]?0?5|05|5)(?:[ \-]?\d){8}(?!\d)",            # Saudi mobile
    r"(?<!\d)(?:(?:\+|00)?966[ \-]?|0)1[1-7](?:[ \-]?\d){7}(?!\d)",             # Saudi landline
    r"(?<!\d)(?:\+|00)\d(?:[ \-]?\d){7,13}(?!\d)",                              # international
    r"(?<!\d)\d{8,14}(?!\d)",                                                  # any long number, e.g. 9200…
)]
_UNIT = re.compile(
    r"(?:رقم\s+)?(?:ال)?(?:شقة|شقه|مكتب|معرض|محل|وحدة|وحده|unit|office|showroom|shop|apartment|apt|flat)"
    r"\s*(?:رقم|no\.?|number)?\s*[:#]?\s*[A-Za-z]?\d+(?:\s?[-/]\s?\d+)?[A-Za-zأ-ي]?(?![\w])", re.IGNORECASE)
_BUILDING = re.compile(
    r"(?:(?:مبنى|مبني|عمارة|برج|building)\s+)?(?:al[\s-])?[A-Za-z\u0600-\u06FF]+(?:\s*[12])?\s+(?:افنيو|أفنيو|أڤنيو|افينيو|أفينيو|avenue)(?:\s+(?:المكتبية|building))?"
    r"|(?:مبنى|مبني|عمارة|برج)\s+[\u0600-\u06FFA-Za-z]+(?:\s+[12])?", re.IGNORECASE)
_LABELS = {
    "name": r"(?:اسم\s+(?:المستأجر|المستاجر|الشركة|الشركه)|الاسم|الإسم|اسمي|المستأجر|tenant(?:\s+name)?|name)",
    "building": r"(?:اسم\s+المبنى|المبنى|المبني|building(?:\s+name)?)",
    "unit": r"(?:رقم\s+(?:الوحدة|الوحده|الشقة|المكتب|المعرض)|الوحدة|الوحده|unit(?:\s+(?:no\.?|number))?)",
    "contact": r"(?:رقم\s+(?:التواصل|الجوال|الهاتف|جوالي|الاتصال)|التواصل|الجوال|جوالي|جوال|الهاتف|contact(?:\s+(?:no\.?|number))?|mobile|phone)",
}
_SAME_NUMBER = re.compile(r"نفس (?:الرقم|رقم|هذا)|هذا الرقم|على هذا|same number|this number", re.IGNORECASE)


def _tidy(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip(" \t:،,;.-–—•*|/")


def parse_details(text: str, own_number: str | None = None) -> dict[str, str]:
    """Best reading of a free-form message; only the fields that were found."""
    text = (text or "").translate(_DIGITS)
    found: dict[str, str] = {}

    phone = next((m for m in (p.search(text) for p in _PHONES) if m), None)
    if phone:
        found["contact"] = normalize_phone(phone.group(0)) or ""
        text = text[: phone.start()] + "\n" + text[phone.end():]
    elif own_number and _SAME_NUMBER.search(text):
        found["contact"] = own_number
        text = _SAME_NUMBER.sub("\n", text)

    leftovers: list[str] = []
    for segment in re.split(r"[\n،,;|]+|\s+[-–—]\s+|[–—]", text):
        segment = _tidy(segment)
        if not segment:
            continue
        labelled = False
        for key, label in _LABELS.items():
            match = re.match(rf"{label}\s*[:=\-]\s*(.+)$", segment, re.IGNORECASE)
            if match and key not in found:
                found[key] = _tidy(match.group(1))[:255]
                labelled = True
                break
        if labelled:
            continue
        # drop a bare label ("رقم التواصل") left after removing its value
        if any(re.fullmatch(rf"{label}", segment, re.IGNORECASE) for label in _LABELS.values()):
            continue
        for key, pattern in (("unit", _UNIT), ("building", _BUILDING)):
            match = pattern.search(segment)
            if match and key not in found:
                found[key] = _tidy(match.group(0))[:128]
                segment = _tidy(segment[: match.start()] + " " + segment[match.end():])
        if segment:
            leftovers.append(segment)

    rest: list[str] = []
    for segment in leftovers:
        # "انا المستأجر خالد من … وجوالي" → "خالد"
        segment = _tidy(re.sub(r"(?:^|\s)(?:انا|أنا|اسمي|المستأجر|المستاجر|من|وجوالي|جوالي|ورقمي|رقمي|في|my name is|i am|i'm|from|at)(?=\s|$)",
                               " ", segment, flags=re.IGNORECASE)) or segment
        if "unit" not in found and re.fullmatch(r"(?:رقم\s*)?[A-Za-z]?\d{1,4}[A-Za-zأ-ي]?", segment):
            found["unit"] = segment
        else:
            rest.append(segment)
    if "name" not in found and rest:
        found["name"] = rest.pop(0)[:255]
    if "building" not in found and rest:
        found["building"] = rest.pop(0)[:128]
    return {k: v for k, v in found.items() if v}


def missing(details: dict) -> list[str]:
    return [f for f in FIELDS if not details.get(f)]


def load(raw: str | None) -> dict:
    try:
        data = json.loads(raw or "{}")
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def dump(details: dict) -> str:
    return json.dumps(details, ensure_ascii=False)


def summary(details: dict) -> str:
    contact = details.get("contact")
    parts = [details.get("name"), details.get("building"), details.get("unit"),
             (f"+{contact}" if contact and contact.startswith("966") else contact)]
    return " – ".join(p for p in parts if p)
