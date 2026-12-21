"""WhatsApp welcome menu.

1. Language (Arabic / English)
2. Current tenant, or looking to rent?
   • Rent  → showroom / office / apartment → available units are sent → normal assistant takes over
   • Tenant → (registered by phone, or asked for name + building + unit)
              → report an issue  or  send an inquiry (text only; the team follows up for details)
              → saved as a request in the CRM with a reference number

Send 0 / "menu" / "القائمة" at any time to return to the main menu.
"""

import re
from sqlalchemy.orm import Session

from app.ai import apply_listing_state
from app.config import Settings
from app.crm import find_tenant
from app.i18n import detect_lang, is_lang_ambiguous
from app.query_classifier import is_greeting_message
from app.listings import load_live_listings
from app.models import Conversation, Tenant, TenantRequest
from app.reply_layer import ReplyPayload, build_cards_reply, build_ask_district_for_type, reset_flow

MENU_WORDS = {"0", "٠", "menu", "main menu", "start", "restart", "القائمة", "قائمة", "القائمه", "رجوع", "البداية", "ابدأ"}

TEXT = {
    "lang": (
        "أهلاً بك في بيت المنهاج 👋\nWelcome to Bait Al-Minhaj 👋\n\n"
        "اختر اللغة / Choose your language:\n1️⃣ العربية\n2️⃣ English"
    ),
    "role": {
        "ar": "كيف نقدر نخدمك؟\n1️⃣ أنا مستأجر حالي لدى بيت المنهاج\n2️⃣ أبحث عن عقار للإيجار",
        "en": "How can we help?\n1️⃣ I'm a current Bait Al-Minhaj tenant\n2️⃣ I'm looking to rent",
    },
    "rent_type": {
        "ar": "ما نوع العقار الذي تبحث عنه؟\n1️⃣ معرض\n2️⃣ مكتب\n3️⃣ شقة سكنية",
        "en": "What are you looking for?\n1️⃣ Showroom\n2️⃣ Office\n3️⃣ Apartment",
    },
    "tenant_id": {
        "ar": "أهلاً بك 🌟 فضلاً اكتب اسمك واسم المبنى ورقم الوحدة.\nمثال: محمد أحمد – العليا أفنيو – مكتب 16",
        "en": "Welcome 🌟 Please type your name, the building and your unit number.\nExample: Mohammed Ahmed – Olaya Avenue – Office 16",
    },
    "tenant_menu": {
        "ar": "{hello}\nاختر الخدمة:\n1️⃣ الإبلاغ عن عطل أو مشكلة\n2️⃣ استفسار أو طلب\n\n(للقائمة الرئيسية أرسل 0)",
        "en": "{hello}\nChoose a service:\n1️⃣ Report a problem or something broken\n2️⃣ Send an inquiry or request\n\n(Send 0 for the main menu)",
    },
    "tenant_issue": {
        "ar": "فضلاً اكتب وصفاً مختصراً لما حدث (مثال: تسريب مياه في دورة المياه).",
        "en": "Please write a short description of what happened (e.g. water leak in the bathroom).",
    },
    "tenant_inquiry": {
        "ar": "تفضل، اكتب استفسارك أو طلبك وسيصل مباشرة لفريقنا.",
        "en": "Please type your inquiry or request and it will go straight to our team.",
    },
    "logged": {
        "ar": "✅ تم تسجيل {what} برقم #{id} وسيتواصل معك فريقنا قريباً.\n\nلإضافة بلاغ آخر أرسل 1، لاستفسار آخر أرسل 2، وللقائمة الرئيسية أرسل 0.",
        "en": "✅ Your {what} has been logged as #{id} and our team will contact you soon.\n\nSend 1 to report another issue, 2 for another inquiry, or 0 for the main menu.",
    },
    "text_only": {
        "ar": "فضلاً اكتب طلبك نصاً فقط ✍️ وسيتواصل معك فريقنا لاحقاً لأي تفاصيل إضافية.",
        "en": "Please type your request as text only ✍️ Our team will contact you later for any extra details.",
    },
    "tenant_id_again": {
        "ar": "حتى نوصل طلبك للفريق، فضلاً اكتب اسمك واسم المبنى ورقم الوحدة في رسالة واحدة ✍️\nمثال: محمد أحمد – العليا أفنيو – مكتب 16\n(للقائمة الرئيسية أرسل 0)",
        "en": "So we can pass your request to the team, please type your name, the building and your unit number in one message ✍️\nExample: Mohammed Ahmed – Olaya Avenue – Office 16\n(Send 0 for the main menu)",
    },
    "welcome_back": {
        "ar": "حياك الله من جديد 👋\nكيف نقدر نخدمك؟\n1️⃣ أنا مستأجر حالي لدى بيت المنهاج\n2️⃣ أبحث عن عقار للإيجار",
        "en": "Welcome back 👋\nHow can we help?\n1️⃣ I'm a current Bait Al-Minhaj tenant\n2️⃣ I'm looking to rent",
    },
    "renter_media": {
        "ar": "وصلني المرفق 👍 فضلاً اكتب طلبك نصاً (أو أرسل رسالة صوتية) وأخدمك مباشرة.",
        "en": "Got your attachment 👍 Please type your request (or send a voice note) and I'll help right away.",
    },
    "logged_pending": {
        "ar": "شكراً لك 🌟\n✅ تم تسجيل {what} برقم #{id} وسيتواصل معك فريقنا قريباً.\n\nلإضافة بلاغ آخر أرسل 1، لاستفسار آخر أرسل 2، وللقائمة الرئيسية أرسل 0.",
        "en": "Thank you 🌟\n✅ Your {what} has been logged as #{id} and our team will contact you soon.\n\nSend 1 to report another issue, 2 for another inquiry, or 0 for the main menu.",
    },
    "tenant_id_pending": {
        "ar": "أهلاً بك 🌟 سجّلنا ملاحظتك برقم #{id} ✅\nوحتى يتواصل معك الفريق بسرعة، فضلاً اكتب اسمك واسم المبنى ورقم الوحدة.\nمثال: محمد أحمد – العليا أفنيو – مكتب 16",
        "en": "Welcome 🌟 We've logged your message as #{id} ✅\nSo the team can reach you quickly, please type your name, the building and your unit number.\nExample: Mohammed Ahmed – Olaya Avenue – Office 16",
    },
    "none_of_type": {
        "ar": "لا توجد حالياً {kind} متاحة. اختر نوعاً آخر:\n1️⃣ معرض\n2️⃣ مكتب\n3️⃣ شقة سكنية",
        "en": "There are no {kind} available right now. Choose another type:\n1️⃣ Showroom\n2️⃣ Office\n3️⃣ Apartment",
    },
    "type_intro": {
        "ar": "المتاح حالياً من {kind}: {n} وحدة\n{districts}\n\nهذه بعض الخيارات:",
        "en": "Available {kind} right now: {n}\n{districts}\n\nHere are some options:",
    },
    "type_tail": {
        "ar": "\n\nلتضييق البحث اكتب الحي أو المساحة أو الميزانية، أو أرسل 0 للقائمة الرئيسية.",
        "en": "\n\nTo narrow down, type a district, size or budget, or send 0 for the main menu.",
    },
}
KIND = {
    "showroom": {"ar": "المعارض", "en": "showrooms"},
    "office": {"ar": "المكاتب", "en": "offices"},
    "apartment": {"ar": "الشقق السكنية", "en": "apartments"},
}


def _norm(text: str) -> str:
    t = (text or "").strip().lower()
    t = t.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    return re.sub(r"[\s\.\-\)]+$", "", t)


def _choice(text: str, options: dict[str, list[str]]) -> str | None:
    t = _norm(text)
    for key, words in options.items():
        if any(t == w or (len(w) > 2 and w in t) for w in words):
            return key
    return None


TENANT_WORDS = [
    "مستأجر", "مستاجر", "ساكن عندكم", "أسكن عندكم", "اسكن عندكم", "عقدي", "تجديد العقد", "تجديد عقد",
    "عطل", "خراب", "خربان", "خربانه", "تسريب", "صيانة", "صيانه", "المكيف", "مكيف", "انقطاع", "مكسور",
    "مقطوع", "مقطوعة", "مقطوعه", "معطل", "معطلة", "خربت",
    "شقتي", "مكتبي", "معرضي", "محلي", "وحدتي", "دفعة الإيجار", "سداد الإيجار",
    "ابلغ عن", "أبلغ عن", "ابلاغ", "إبلاغ", "بلاغ", "مشكلة في", "مشكله في", "عندي مشكلة", "عندي مشكله",
    "report a problem", "report an issue", "report a fault", "i have a problem", "i have an issue",
    "tenant", "my lease", "my unit", "my apartment", "my office", "my showroom", "maintenance", "broken",
    "leak", "not working", "repair", "renewal", "renew my",
]
ISSUE_WORDS = [
    "مقطوع", "مقطوعة", "مقطوعه", "معطل", "معطلة", "خربت", "خرب", "طافي", "طافية", "يسرب", "تسرب", "تهريب",
    "الكهرباء", "كهرباء", "الماء", "المياه", "مويه", "موية", "المكيف", "التكييف", "الباب", "القفل", "المصعد", "الإنارة", "الانارة",
    "power", "electric", "water", "door", "lock", "elevator", "lift", "air condition", "a/c", " ac ",
    "مشكلة", "مشكله", "عطل", "خراب", "خربان", "تسريب", "صيانة", "صيانه", "مكيف", "انقطاع", "مكسور", "ما يشتغل", "مايشتغل",
    "broken", "leak", "not working", "repair", "maintenance", "a/c", "ac ",
]
RENTER_WORDS = [
    "ايجار", "إيجار", "استئجار", "استأجر", "استاجر", "للإيجار", "للايجار", "متاح", "متوفر", "شاغر", "فاضي",
    "معرض", "معارض", "محل", "مكتب", "مكاتب", "شقة", "شقه", "شقق", "سكن", "عندكم", "أبحث", "ابحث", "ابي", "أبي", "ابغى", "أبغى",
    "rent", "lease", "looking", "available", "vacant", "showroom", "shop", "office", "apartment", "flat", "price",
]
_TYPE_WORDS = {
    "showroom": ["showroom", "show room", "shop", "retail", "معرض", "معارض", "محل", "محلات"],
    "office": ["office", "مكتب", "مكاتب"],
    "apartment": ["apartment", "flat", "شقة", "شقه", "شقق", "سكن", "سكني", "سكنية"],
}


def _has_any(text: str, words: list[str]) -> bool:
    t = f" {(text or '').lower()} "
    return any(w in t for w in words)


def _detect_type(text: str) -> str | None:
    for key, words in _TYPE_WORDS.items():
        if _has_any(text, words):
            return key
    return None


def _is_pure_greeting(text: str) -> bool:
    return is_greeting_message(text) and not _has_any(text, RENTER_WORDS + TENANT_WORDS)


def _is_substantive(text: str) -> bool:
    t = (text or "").strip()
    return len(t.split()) >= 3 or _has_any(t, RENTER_WORDS + TENANT_WORDS)


def _tenant_entry(db: Session, conversation: Conversation, wa_id: str, lang: str, pending: str | None = None) -> ReplyPayload:
    """Switch to tenant services; a problem the tenant already described is logged without asking twice."""
    conversation.intake_role = "tenant"
    tenant = find_tenant(db, wa_id)
    if pending:
        category = "maintenance" if _has_any(pending, ISSUE_WORDS) else "inquiry"
        if tenant:
            item = _log_request(db, conversation, tenant, wa_id, category, pending)
            conversation.intake_stage = "tenant_menu"
            what = ("بلاغك" if category == "maintenance" else "استفسارك") if lang == "ar" else ("report" if category == "maintenance" else "inquiry")
            return _pay(_tenant_hello(tenant, conversation, lang) + "\n" + TEXT["logged"][lang].format(what=what, id=item.id))
        # Save it in the CRM right away, so it isn't lost if they never send their details.
        item = _log_request(db, conversation, None, wa_id, category, pending)
        conversation.pending_request = f"req:{item.id}"
        conversation.intake_stage = "tenant_id"
        return _pay(TEXT["tenant_id_pending"][lang].format(id=item.id))
    if tenant:
        conversation.intake_stage = "tenant_menu"
        return _pay(TEXT["tenant_menu"][lang].format(hello=_tenant_hello(tenant, conversation, lang)))
    conversation.intake_stage = "tenant_id"
    return _pay(TEXT["tenant_id"][lang])


def tenant_menu_for(db: Session, conversation: Conversation, wa_id: str) -> str:
    """Used when the assistant realises it is talking to an existing tenant."""
    return _tenant_entry(db, conversation, wa_id, _lang(conversation)).text


def _route_free_text(db: Session, conversation: Conversation, wa_id: str, text: str) -> ReplyPayload | None:
    """Someone wrote a real message instead of picking a menu number: understand it instead of repeating the menu."""
    if not is_lang_ambiguous(text):
        conversation.pref_lang = detect_lang(text)
    lang = _lang(conversation)
    if _has_any(text, TENANT_WORDS) and not _has_any(text, ["ابي استأجر", "أبي أستأجر", "want to rent", "looking to rent"]):
        return _tenant_entry(db, conversation, wa_id, lang, pending=text)
    if _is_substantive(text):
        conversation.intake_role = "renter"
        conversation.intake_stage = "done"
        unit_type = _detect_type(text)
        if unit_type:
            conversation.pref_unit_type = unit_type
        return None  # the assistant answers the message itself
    conversation.intake_stage = "role"
    return _pay(TEXT["role"][lang])


def _lang(conversation: Conversation) -> str:
    return conversation.pref_lang if conversation.pref_lang in {"ar", "en"} else "ar"


def _pay(text: str) -> ReplyPayload:
    return ReplyPayload(text=text)


def _tenant_hello(tenant: Tenant | None, conversation: Conversation, lang: str) -> str:
    if tenant:
        first = (tenant.name or "").split(" ")[0]
        place = " – ".join(p for p in [tenant.building, tenant.unit] if p)
        return (f"أهلاً {first} 👋" + (f" ({place})" if place else "")) if lang == "ar" else (f"Hi {first} 👋" + (f" ({place})" if place else ""))
    return "شكراً لك 🌟" if lang == "ar" else "Thank you 🌟"


def _show_type(settings: Settings, conversation: Conversation, unit_type: str, lang: str) -> ReplyPayload:
    listings = load_live_listings(settings)
    matches = sorted((r for r in listings if r.get("type") == unit_type), key=lambda r: float(r.get("rent_annual") or 0))
    kind = KIND[unit_type][lang]
    if not matches:
        return _pay(TEXT["none_of_type"][lang].format(kind=kind))
    reset_flow(conversation)
    conversation.pref_unit_type = unit_type
    conversation.flow_stage = "shown"
    cards, state = build_cards_reply(matches, lang=lang)
    apply_listing_state(conversation, state)
    intro = TEXT["type_intro"][lang].format(kind=kind, n=len(matches), districts=build_ask_district_for_type(listings, unit_type, lang))
    return _pay(intro + "\n\n" + cards + TEXT["type_tail"][lang])


def _log_request(db: Session, conversation: Conversation, tenant: Tenant | None, phone: str, category: str,
                 text: str) -> TenantRequest:
    item = TenantRequest(
        tenant_id=tenant.id if tenant else None,
        phone=phone,
        category=category,
        text=(text or "").strip()[:2000] or "-",
        status="open",
        tenant_note=None if tenant else conversation.tenant_note,
    )
    db.add(item)
    db.flush()
    return item


def handle_intake(
    db: Session,
    settings: Settings,
    conversation: Conversation,
    wa_id: str,
    text: str,
    media_id: str | None = None,
    is_welcome: bool = False,
    idle_hours: float | None = None,
) -> ReplyPayload | None:
    """Return the menu reply, or None to let the assistant answer (renters, and anyone who wrote a real question)."""
    stage = conversation.intake_stage
    t = _norm(text)

    # Explicit "menu" / "0", or the WhatsApp welcome event
    if is_welcome or (t in MENU_WORDS and not media_id):
        if is_welcome or stage is None or conversation.pref_lang not in {"ar", "en"}:
            conversation.intake_stage = "lang"
            return _pay(TEXT["lang"])
        conversation.intake_stage = "role"
        conversation.intake_role = None
        apply_listing_state(conversation, None)
        reset_flow(conversation)
        return _pay(TEXT["role"][_lang(conversation)])

    # First message ever: always the Arabic + English greeting with the language choice.
    # If they already asked something, remember it and answer it once the language is chosen.
    if stage is None:
        conversation.intake_stage = "lang"
        conversation.pending_request = (text or "").strip()[:2000] if (t and _is_substantive(text) and not _is_pure_greeting(text)) else None
        return _pay(TEXT["lang"])

    if stage == "lang":
        choice = _choice(text, {"ar": ["1", "ar", "arabic", "عربي", "العربية", "عربية"], "en": ["2", "en", "english", "انجليزي", "إنجليزي", "الانجليزية"]})
        if choice:
            conversation.pref_lang = choice
            pending = conversation.pending_request
            conversation.pending_request = None
            if pending:
                if _has_any(pending, TENANT_WORDS) and not _has_any(pending, ["ابي استأجر", "أبي أستأجر", "want to rent", "looking to rent"]):
                    return _tenant_entry(db, conversation, wa_id, choice, pending=pending)
                # A renter's question: the assistant answers it now, in the chosen language.
                conversation.intake_role = "renter"
                conversation.intake_stage = "done"
                unit_type = _detect_type(pending)
                if unit_type:
                    conversation.pref_unit_type = unit_type
                return ReplyPayload(text="", ai_question=pending)
            conversation.intake_stage = "role"
            return _pay(TEXT["role"][choice])
        if not t or _is_pure_greeting(text) or not _is_substantive(text):
            return _pay(TEXT["lang"])
        return _route_free_text(db, conversation, wa_id, text)

    lang = _lang(conversation)

    if stage == "role":
        if t == "1" or (len(t.split()) <= 2 and _choice(text, {"tenant": ["tenant", "مستأجر", "مستاجر", "ساكن"]})):
            conversation.intake_role = "tenant"
            return _tenant_entry(db, conversation, wa_id, lang)
        if t == "2" or (len(t.split()) <= 2 and _choice(text, {"renter": ["rent", "looking", "renting", "ابحث", "أبحث", "إيجار", "ايجار", "استئجار", "استأجر"]})):
            conversation.intake_role = "renter"
            conversation.intake_stage = "rent_type"
            return _pay(TEXT["rent_type"][lang])
        if media_id and not t:
            return _pay(TEXT["role"][lang])
        if _is_pure_greeting(text) or not _is_substantive(text):
            return _pay(TEXT["role"][lang])
        return _route_free_text(db, conversation, wa_id, text)

    if stage == "rent_type":
        choice = _choice(text, {
            "showroom": ["1", "showroom", "show room", "معرض", "معارض", "محل"],
            "office": ["2", "office", "مكتب", "مكاتب"],
            "apartment": ["3", "apartment", "flat", "شقة", "شقه", "شقق", "سكن", "سكني"],
        })
        if choice and len(t.split()) <= 2:
            conversation.intake_stage = "done"
            return _show_type(settings, conversation, choice, lang)
        if media_id and not t:
            return _pay(TEXT["rent_type"][lang])
        if choice or _is_substantive(text):
            # e.g. "مكتب في العليا بحدود 150 ألف" — let the assistant answer the whole request
            conversation.intake_stage = "done"
            conversation.intake_role = "renter"
            if choice:
                conversation.pref_unit_type = choice
            return None
        return _pay(TEXT["rent_type"][lang])

    if stage == "tenant_id":
        if not t and not media_id:
            return _pay(TEXT["tenant_id"][lang])
        if media_id and not t:
            return _pay(TEXT["text_only"][lang])
        if t.isdigit() or len(t) < 4 or len(t.split()) < 2:
            # "1", "ok"… is not a name + building + unit
            return _pay(TEXT["tenant_id_again"][lang])
        conversation.tenant_note = (text or "").strip()[:500]
        pending = conversation.pending_request
        if pending and pending.startswith("req:"):
            # The problem is already in the CRM: attach who they are to it.
            conversation.pending_request = None
            item = db.get(TenantRequest, int(pending[4:])) if pending[4:].isdigit() else None
            conversation.intake_stage = "tenant_menu"
            if item is not None:
                item.tenant_note = conversation.tenant_note
                what = ("بلاغك" if item.category == "maintenance" else "استفسارك") if lang == "ar" else ("report" if item.category == "maintenance" else "inquiry")
                return _pay(TEXT["logged_pending"][lang].format(what=what, id=item.id))
            return _pay(TEXT["tenant_menu"][lang].format(hello=_tenant_hello(None, conversation, lang)))
        if pending:
            conversation.pending_request = None
            category = "maintenance" if _has_any(pending, ISSUE_WORDS) else "inquiry"
            item = _log_request(db, conversation, None, wa_id, category, pending)
            conversation.intake_stage = "tenant_menu"
            what = ("بلاغك" if category == "maintenance" else "استفسارك") if lang == "ar" else ("report" if category == "maintenance" else "inquiry")
            return _pay(TEXT["logged_pending"][lang].format(what=what, id=item.id))
        conversation.intake_stage = "tenant_menu"
        return _pay(TEXT["tenant_menu"][lang].format(hello=_tenant_hello(None, conversation, lang)))

    tenant = find_tenant(db, wa_id) if conversation.intake_role == "tenant" else None

    if stage == "tenant_menu":
        if media_id and not t:
            return _pay(TEXT["text_only"][lang])
        if t in {"1"}:
            conversation.intake_stage = "tenant_issue"
            return _pay(TEXT["tenant_issue"][lang])
        if t in {"2"}:
            conversation.intake_stage = "tenant_inquiry"
            return _pay(TEXT["tenant_inquiry"][lang])
        if not t:
            return _pay(TEXT["tenant_menu"][lang].format(hello=_tenant_hello(tenant, conversation, lang)))
        if _is_pure_greeting(text):
            return _pay(TEXT["tenant_menu"][lang].format(hello=_tenant_hello(tenant, conversation, lang)))
        # Free text from a tenant = a report or inquiry, saved straight away.
        category = "maintenance" if _has_any(text, ISSUE_WORDS) else "inquiry"
        item = _log_request(db, conversation, tenant, wa_id, category, text)
        what = ("بلاغك" if category == "maintenance" else "استفسارك") if lang == "ar" else ("report" if category == "maintenance" else "inquiry")
        return _pay(TEXT["logged"][lang].format(what=what, id=item.id))

    if stage in {"tenant_issue", "tenant_inquiry"}:
        if media_id and not t:
            return _pay(TEXT["text_only"][lang])
        if not t:
            return _pay(TEXT[stage][lang])
        category = "maintenance" if stage == "tenant_issue" else "inquiry"
        item = _log_request(db, conversation, tenant, wa_id, category, text)
        conversation.intake_stage = "tenant_menu"
        what = ("بلاغك" if category == "maintenance" else "استفسارك") if lang == "ar" else ("report" if category == "maintenance" else "inquiry")
        return _pay(TEXT["logged"][lang].format(what=what, id=item.id))

    # stage == "done": renters talk to the assistant
    if media_id and not t:
        return _pay(TEXT["renter_media"][lang])
    if idle_hours is not None and idle_hours >= 12 and _is_pure_greeting(text):
        conversation.intake_stage = "role"
        conversation.intake_role = None
        apply_listing_state(conversation, None)
        reset_flow(conversation)
        conversation.chosen_listing_id = None
        return _pay(TEXT["welcome_back"][lang])
    return None
