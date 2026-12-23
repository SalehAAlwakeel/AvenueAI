"""WhatsApp welcome menu (also used on the website once a chat reaches a menu step).

1. Language (Arabic / English)
2. Current tenant, or looking to rent?
   • Rent   → showroom / office / apartment → available units → the assistant takes over
              (location → details and floor plan → "does it suit you?" → leasing team)
   • Tenant → maintenance or inquiry
              → tenant name (as in the lease), building, unit number, contact number
              → "please tell us your request" → saved in the CRM with number, date and time
3. Every completed path ends with a thank-you and "send 1 for the main menu".
   With no answer the chat ends by itself after a few minutes (settings.closing_minutes).

Send 0 / "menu" / "القائمة" at any time to return to the main menu.
"""

import re
from datetime import timedelta

from sqlalchemy.orm import Session

from app import tenant_details
from app.ai import apply_listing_state
from app.config import Settings
from app.crm import find_tenant
from app.handover import THANK_YOU
from app.i18n import detect_lang, is_lang_ambiguous
from app.query_classifier import is_greeting_message
from app.listings import load_live_listings
from app.models import Conversation, TenantRequest
from app.presentation import locations_block
from app.property_info import load_property_info
from app.reply_layer import ReplyPayload, build_cards_reply, build_ask_district_for_type, reset_flow
from app.timeutil import fmt_in_arabic, utcnow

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
    "tenant_type": {
        "ar": "أهلاً بك 🌟\nاختر الخدمة:\n1️⃣ طلب صيانة أو الإبلاغ عن عطل\n2️⃣ استفسار أو طلب آخر\n\n(للقائمة الرئيسية أرسل 0)",
        "en": "Welcome 🌟\nChoose a service:\n1️⃣ Maintenance request or report a fault\n2️⃣ Inquiry or another request\n\n(Send 0 for the main menu)",
    },
    "tenant_id": {
        "ar": "فضلاً يرجى تزويدنا بالبيانات التالية:\n• اسم المستأجر (الشخص أو الشركة كما في عقد الإيجار)\n• المبنى\n• رقم الوحدة\n• رقم التواصل",
        "en": "Please provide the following:\n• Tenant name (person or company, as in the lease)\n• Building\n• Unit number\n• Contact number",
    },
    "tenant_id_pending": {
        "ar": "وصلنا طلبك وسجّلناه برقم #{id} ✅\n\n",
        "en": "We've received your request and logged it as #{id} ✅\n\n",
    },
    "tenant_missing": {
        "ar": "شكراً لك. بقي فقط:\n{fields}",
        "en": "Thank you. We only still need:\n{fields}",
    },
    "tenant_same": {
        "ar": "هل الطلب لنفس البيانات المسجلة لدينا؟\n{details}\n\n1️⃣ نعم\n2️⃣ لا، بيانات أخرى",
        "en": "Is this request for the details we already have?\n{details}\n\n1️⃣ Yes\n2️⃣ No, different details",
    },
    "tenant_request_maintenance": {
        "ar": "شكراً لك ✅\nيرجى تزويدنا بطلبك (مثال: تسريب مياه في دورة المياه).",
        "en": "Thank you ✅\nPlease tell us your request (e.g. water leak in the bathroom).",
    },
    "tenant_request_inquiry": {
        "ar": "شكراً لك ✅\nيرجى تزويدنا بطلبك أو استفسارك.",
        "en": "Thank you ✅\nPlease tell us your request or question.",
    },
    "request_done": {
        "ar": "✅ سوف يتم تحويل طلبك إلى القسم المختص للتواصل معك.\nرقم الطلب: #{id}\nوقت الاستلام: {time}",
        "en": "✅ Your request will be passed to the relevant department, who will contact you.\nRequest number: #{id}\nReceived: {time}",
    },
    "request_added": {
        "ar": "✅ أضفنا رسالتك إلى طلبك رقم #{id}.",
        "en": "✅ We've added your message to request #{id}.",
    },
    "text_only": {
        "ar": "فضلاً اكتب طلبك نصاً فقط ✍️ وسيتواصل معك فريقنا لاحقاً لأي تفاصيل إضافية.",
        "en": "Please type your request as text only ✍️ Our team will contact you later for any extra details.",
    },
    "youre_welcome": {
        "ar": "العفو 🌟 نسعد بخدمتك في أي وقت.",
        "en": "You're welcome 🌟 We're happy to help any time.",
    },
    "closing_hint": {
        "ar": "للرجوع للقائمة الرئيسية أرسل 1، أو اكتب سؤالك مباشرة.",
        "en": "Send 1 for the main menu, or just type your question.",
    },
    "ended": {
        "ar": "تم إنهاء المحادثة. نسعد بخدمتك في أي وقت، فقط أرسل لنا رسالة جديدة 🌟",
        "en": "This chat has ended. We're happy to help any time, just send us a new message 🌟",
    },
    "rated": {
        "ar": "شكراً لتقييمك 🌟 نسعد بخدمتك دائماً.",
        "en": "Thank you for your rating 🌟 We're always happy to help.",
    },
    "rated_low": {
        "ar": "نعتذر أن الخدمة لم تكن بالمستوى المطلوب 🙏 وصل تقييمك لفريقنا وسنعمل على التحسين.",
        "en": "We're sorry the service fell short 🙏 Your rating has reached our team and we'll work to improve.",
    },
    "welcome_back": {
        "ar": "حياك الله من جديد 👋\nكيف نقدر نخدمك؟\n1️⃣ أنا مستأجر حالي لدى بيت المنهاج\n2️⃣ أبحث عن عقار للإيجار",
        "en": "Welcome back 👋\nHow can we help?\n1️⃣ I'm a current Bait Al-Minhaj tenant\n2️⃣ I'm looking to rent",
    },
    "renter_media": {
        "ar": "وصلني المرفق 👍 فضلاً اكتب طلبك نصاً (أو أرسل رسالة صوتية) وأخدمك مباشرة.",
        "en": "Got your attachment 👍 Please type your request (or send a voice note) and I'll help right away.",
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
FIELD_LABELS = {
    "name": {"ar": "• اسم المستأجر", "en": "• Tenant name"},
    "building": {"ar": "• المبنى", "en": "• Building"},
    "unit": {"ar": "• رقم الوحدة", "en": "• Unit number"},
    "contact": {"ar": "• رقم التواصل", "en": "• Contact number"},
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


RENTING_PHRASES = ["ابي استأجر", "أبي أستأجر", "ابي استاجر", "ابغى استأجر", "أبغى أستأجر", "ابحث عن", "أبحث عن", "للايجار", "للإيجار",
                   "want to rent", "looking to rent", "looking for"]


def _is_tenant_message(text: str) -> bool:
    return _has_any(text, TENANT_WORDS) and not _has_any(text, RENTING_PHRASES)


_IDENTITY_WORDS = set("""انا أنا مستأجر مستاجر مستأجرة حالي حالياً عندكم لديكم لدى معكم عند في من شركة بيت المنهاج السلام عليكم مرحبا هلا
i i'm im am a an the current existing tenant of yours your you with from at hi hello bait al-minhaj""".split())


def _describes_request(text: str) -> bool:
    """False for "أنا مستأجر عندكم": that says who they are, not what they need."""
    words = [w for w in re.sub(r"[^\w\s'\-]", " ", (text or "").lower()).split() if w not in _IDENTITY_WORDS]
    return len(words) >= 2 or (bool(words) and _has_any(text, ISSUE_WORDS))


def _wa_number(wa_id: str) -> str | None:
    """The WhatsApp number itself (website chats have no number)."""
    return wa_id if wa_id.isdigit() else None


def _known_details(db: Session, conversation: Conversation, wa_id: str) -> dict:
    """Details given earlier in this chat, or the tenant registered with this number."""
    details = tenant_details.load(conversation.tenant_details)
    if not tenant_details.missing(details):
        return details
    tenant = find_tenant(db, _wa_number(wa_id))
    if tenant and tenant.name and tenant.building and tenant.unit:
        return {"name": tenant.name, "building": tenant.building, "unit": tenant.unit, "contact": tenant.phone or wa_id}
    return {}


def _ask_details(db: Session, conversation: Conversation, wa_id: str, lang: str, prefix: str = "") -> ReplyPayload:
    known = _known_details(db, conversation, wa_id)
    if known:
        conversation.tenant_details = tenant_details.dump(known)
        conversation.intake_stage = "tenant_same"
        return _pay(prefix + TEXT["tenant_same"][lang].format(details=tenant_details.summary(known)))
    conversation.tenant_details = None
    conversation.intake_stage = "tenant_id"
    return _pay(prefix + TEXT["tenant_id"][lang])


def _tenant_entry(db: Session, conversation: Conversation, wa_id: str, lang: str, pending: str | None = None) -> ReplyPayload:
    """Switch to tenant services; a problem the tenant already described is saved at once, never asked twice."""
    conversation.intake_role = "tenant"
    conversation.presented_listing_id = None
    if not pending or not _describes_request(pending):
        conversation.intake_stage = "tenant_type"
        return _pay(TEXT["tenant_type"][lang])
    conversation.tenant_category = "maintenance" if _has_any(pending, ISSUE_WORDS) else "inquiry"
    item = _log_request(db, conversation, wa_id, pending)
    conversation.pending_request = f"req:{item.id}"
    return _ask_details(db, conversation, wa_id, lang, prefix=TEXT["tenant_id_pending"][lang].format(id=item.id))


def tenant_menu_for(db: Session, conversation: Conversation, wa_id: str, text: str | None = None) -> str:
    """Used when the assistant realises it is talking to an existing tenant."""
    return _tenant_entry(db, conversation, wa_id, _lang(conversation), pending=text).text


def _details_complete(db: Session, conversation: Conversation, wa_id: str, lang: str) -> ReplyPayload:
    """Name, building, unit and contact are known: finish the pending request, or ask for the request."""
    pending = conversation.pending_request or ""
    if pending.startswith("req:"):
        conversation.pending_request = None
        item = db.get(TenantRequest, int(pending[4:])) if pending[4:].isdigit() else None
        if item is not None:
            _set_details(item, conversation, db, wa_id)
            return _request_done(conversation, item, lang)
    conversation.intake_stage = "tenant_request"
    category = conversation.tenant_category or "inquiry"
    return _pay(TEXT[f"tenant_request_{'maintenance' if category == 'maintenance' else 'inquiry'}"][lang])


def _request_done(conversation: Conversation, item: TenantRequest, lang: str) -> ReplyPayload:
    conversation.last_request_id = item.id
    text = TEXT["request_done"][lang].format(id=item.id, time=fmt_in_arabic(item.created_at or utcnow()))
    payload = _pay(finish(conversation, text, lang))
    payload.request_id = item.id
    return payload


def finish(conversation: Conversation, text: str, lang: str) -> str:
    """Thank the customer, offer the main menu, and let the chat end by itself if they don't answer."""
    conversation.intake_stage = "closing"
    conversation.closing_at = utcnow()
    conversation.presented_listing_id = None
    return f"{text}\n\n{THANK_YOU[lang]}"


def _main_menu(conversation: Conversation, lang: str, key: str = "role") -> ReplyPayload:
    conversation.intake_stage = "role"
    conversation.intake_role = None
    conversation.pending_request = None
    conversation.chosen_listing_id = None
    conversation.presented_listing_id = None
    conversation.closing_at = None
    apply_listing_state(conversation, None)
    reset_flow(conversation)
    return _pay(TEXT[key][lang])


_THANKS_WORDS = {"شكرا", "شكراً", "مشكور", "مشكورين", "يعطيك", "يعطيكم", "تسلم", "تسلمون", "ممتاز", "تمام", "تم", "اوكي", "حسنا", "العفو",
                 "thanks", "thank", "thx", "ok", "okay", "great", "perfect", "bye", "👍", "🙏", "🌹", "❤️"}


def _is_thanks(text: str) -> bool:
    words = re.sub(r"[!.،,؟?]", " ", (text or "").strip().lower()).split()
    return bool(words) and len(words) <= 5 and words[0] in _THANKS_WORDS and not _has_any(text, TENANT_WORDS + ["؟", "?", "بس", "لكن", "but "])


def _route_free_text(db: Session, conversation: Conversation, wa_id: str, text: str) -> ReplyPayload | None:
    """Someone wrote a real message instead of picking a menu number: understand it instead of repeating the menu."""
    if not is_lang_ambiguous(text):
        conversation.pref_lang = detect_lang(text)
    lang = _lang(conversation)
    if _is_tenant_message(text):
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
    places = locations_block(load_property_info(), matches[: state.offset], lang)
    if places:
        cards = f"{cards}\n\n{places}"
    intro = TEXT["type_intro"][lang].format(kind=kind, n=len(matches), districts=build_ask_district_for_type(listings, unit_type, lang))
    return _pay(intro + "\n\n" + cards + TEXT["type_tail"][lang])


def _set_details(item: TenantRequest, conversation: Conversation, db: Session, wa_id: str) -> None:
    details = tenant_details.load(conversation.tenant_details)
    item.req_name, item.req_building = details.get("name"), details.get("building")
    item.req_unit, item.req_contact = details.get("unit"), details.get("contact")
    item.tenant_note = conversation.tenant_note or tenant_details.summary(details) or None
    tenant = find_tenant(db, _wa_number(wa_id)) or find_tenant(db, details.get("contact"))
    item.tenant_id = tenant.id if tenant else None
    if not item.phone:
        item.phone = details.get("contact")


def _log_request(db: Session, conversation: Conversation, wa_id: str, text: str) -> TenantRequest:
    item = TenantRequest(
        phone=_wa_number(wa_id) or conversation.contact_phone,
        category=conversation.tenant_category or "inquiry",
        text=(text or "").strip()[:2000] or "-",
        status="open",
        created_at=utcnow(),
    )
    db.add(item)
    db.flush()
    conversation.last_request_id = item.id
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
    # Chats that were in the previous version's tenant menu when this one went live
    if stage == "tenant_issue":
        conversation.tenant_category = "maintenance"
    stage = {"tenant_menu": "tenant_type", "tenant_issue": "tenant_request", "tenant_inquiry": "tenant_request"}.get(stage or "", stage)
    t = _norm(text)

    # Explicit "menu" / "0", or the WhatsApp welcome event
    if is_welcome or (t in MENU_WORDS and not media_id):
        if is_welcome or stage is None or conversation.pref_lang not in {"ar", "en"}:
            conversation.intake_stage = "lang"
            return _pay(TEXT["lang"])
        return _main_menu(conversation, _lang(conversation))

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
                if _is_tenant_message(pending):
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

    # --- After the thank-you message, or once the chat has ended -------------------------
    if stage == "closing" and conversation.closing_at and utcnow() - conversation.closing_at > timedelta(minutes=settings.closing_minutes):
        stage = conversation.intake_stage = "closed"

    if stage == "closing":
        if t == "1":
            return _main_menu(conversation, lang)
        if media_id and not t:
            return _pay(TEXT["text_only" if conversation.intake_role == "tenant" else "renter_media"][lang])
        if _is_thanks(text):
            conversation.intake_stage = "closed"
            return _pay(TEXT["youre_welcome"][lang])
        if t.isdigit() or not t:
            return _pay(TEXT["closing_hint"][lang])
        if conversation.intake_role == "tenant":
            if _has_any(text, RENTING_PHRASES):
                return _route_free_text(db, conversation, wa_id, text)
            item = db.get(TenantRequest, conversation.last_request_id) if conversation.last_request_id else None
            if item is not None and item.status != "done":
                # A detail they forgot ("الدور الثاني"): keep it with the same request.
                item.text = f"{item.text}\n+ {text.strip()}"[:4000]
                return _pay(finish(conversation, TEXT["request_added"][lang].format(id=item.id), lang))
        return _route_free_text(db, conversation, wa_id, text) if _is_tenant_message(text) else _to_assistant(conversation, text)

    if stage == "rating":
        conversation.intake_stage = "closed"
        item = db.get(TenantRequest, conversation.last_request_id) if conversation.last_request_id else None
        if t in {"1", "2", "3", "4", "5"} and item is not None:
            item.rating = int(t)
            return _pay(TEXT["rated" if int(t) >= 3 else "rated_low"][lang])
        stage = "closed"

    if stage == "closed":
        if _is_thanks(text):
            return _pay(TEXT["youre_welcome"][lang])
        if not t or t.isdigit() or _is_pure_greeting(text) or not _is_substantive(text):
            return _main_menu(conversation, lang, "welcome_back")
        return _route_free_text(db, conversation, wa_id, text)

    if stage == "role":
        if t == "1" or (len(t.split()) <= 2 and _choice(text, {"tenant": ["tenant", "مستأجر", "مستاجر", "ساكن"]})):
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
        if _is_tenant_message(text):
            return _tenant_entry(db, conversation, wa_id, lang, pending=text)
        if choice or _is_substantive(text):
            # e.g. "مكتب في العليا بحدود 150 ألف" — let the assistant answer the whole request
            conversation.intake_stage = "done"
            conversation.intake_role = "renter"
            if choice:
                conversation.pref_unit_type = choice
            return None
        return _pay(TEXT["rent_type"][lang])

    # --- Tenants ---------------------------------------------------------------------------
    if stage in {"tenant_type", "tenant_same", "tenant_id", "tenant_request"} and media_id and not t:
        return _pay(TEXT["text_only"][lang])

    if stage == "tenant_type":
        if t in {"1", "2"}:
            conversation.tenant_category = "maintenance" if t == "1" else "inquiry"
            conversation.pending_request = None
            return _ask_details(db, conversation, wa_id, lang)
        if not t or t.isdigit() or _is_pure_greeting(text) or _is_thanks(text):
            return _pay(TEXT["tenant_type"][lang])
        if len(t.split()) <= 2 and _choice(text, {"m": ["صيانة", "صيانه", "عطل", "بلاغ", "maintenance", "fault"]}):
            conversation.tenant_category = "maintenance"
            return _ask_details(db, conversation, wa_id, lang)
        if len(t.split()) <= 2 and _choice(text, {"q": ["استفسار", "طلب", "inquiry", "question", "request"]}):
            conversation.tenant_category = "inquiry"
            return _ask_details(db, conversation, wa_id, lang)
        # They described it straight away: save it now, then ask who they are.
        return _tenant_entry(db, conversation, wa_id, lang, pending=text)

    if stage == "tenant_same":
        if t in {"1", "نعم", "ايوه", "أيوه", "اي", "ايه", "yes", "ok", "تمام"}:
            conversation.tenant_note = None
            return _details_complete(db, conversation, wa_id, lang)
        conversation.tenant_details = None
        conversation.intake_stage = stage = "tenant_id"
        if t in {"2", "لا", "no"} or t.isdigit() or not t:
            return _pay(TEXT["tenant_id"][lang])
        # anything else: they typed the new details directly

    if stage == "tenant_id":
        details = tenant_details.load(conversation.tenant_details)
        first_try = not details
        if not t or (t.isdigit() and len(t) <= 1) or _is_pure_greeting(text) or _is_thanks(text):
            return _pay(TEXT["tenant_id"][lang])  # "1", "ok"… is not a name + building + unit
        found = tenant_details.parse_details(text, own_number=_wa_number(wa_id))
        if first_try and _has_any(text, ISSUE_WORDS) and not ({"building", "unit", "contact"} & set(found)):
            # They wrote the problem instead of the details: keep it, then ask again.
            if not (conversation.pending_request or "").startswith("req:"):
                conversation.tenant_category = conversation.tenant_category or "maintenance"
                item = _log_request(db, conversation, wa_id, text)
                conversation.pending_request = f"req:{item.id}"
                return _pay(TEXT["tenant_id_pending"][lang].format(id=item.id) + TEXT["tenant_id"][lang])
            return _pay(TEXT["tenant_id"][lang])
        gaps = tenant_details.missing(details)
        if not first_try and len(gaps) == 1 and gaps[0] not in found:
            found = {gaps[0]: text.strip()[:128]}  # the answer to the one thing we asked for
        details.update({k: v for k, v in found.items() if not details.get(k)})
        conversation.tenant_details = tenant_details.dump(details)
        note = " | ".join(x for x in [None if first_try else conversation.tenant_note, " ".join(text.split())] if x)
        conversation.tenant_note = note[:500]
        gaps = tenant_details.missing(details)
        if gaps and first_try:
            return _pay(TEXT["tenant_missing"][lang].format(fields="\n".join(FIELD_LABELS[g][lang] for g in gaps)))
        # Asked once already: don't hold the request back over a missing detail.
        if not details.get("contact") and _wa_number(wa_id):
            details["contact"] = wa_id
            conversation.tenant_details = tenant_details.dump(details)
        return _details_complete(db, conversation, wa_id, lang)

    if stage == "tenant_request":
        category = "maintenance" if conversation.tenant_category == "maintenance" else "inquiry"
        if not t or t.isdigit() or _is_pure_greeting(text) or _is_thanks(text):
            return _pay(TEXT[f"tenant_request_{category}"][lang])
        item = _log_request(db, conversation, wa_id, text)
        _set_details(item, conversation, db, wa_id)
        return _request_done(conversation, item, lang)

    # --- stage == "done": renters talk to the assistant ---------------------------------------
    if media_id and not t:
        return _pay(TEXT["renter_media"][lang])
    if idle_hours is not None and idle_hours >= 12 and _is_pure_greeting(text):
        return _main_menu(conversation, lang, "welcome_back")
    return None


def _to_assistant(conversation: Conversation, text: str) -> None:
    """The customer has another question after the hand-over: the assistant carries on helping."""
    if not is_lang_ambiguous(text):
        conversation.pref_lang = detect_lang(text)
    conversation.intake_stage = "done"
    conversation.intake_role = "renter"
    conversation.closing_at = None
    return None
