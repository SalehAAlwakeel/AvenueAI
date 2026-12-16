"""WhatsApp welcome menu.

1. Language (Arabic / English)
2. Current tenant, or looking to rent?
   • Rent  → showroom / office / apartment → available units are sent → normal assistant takes over
   • Tenant → (registered by phone, or asked for name + building + unit)
              → report an issue (text and/or photo)  or  send an inquiry
              → saved as a request in the CRM with a reference number

Send 0 / "menu" / "القائمة" at any time to return to the main menu.
"""

import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai import apply_listing_state
from app.config import Settings
from app.crm import find_tenant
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
        "ar": "فضلاً اكتب وصفاً لما حدث (مثال: تسريب مياه في دورة المياه). ويمكنك إرسال صورة للمشكلة أيضاً 📷",
        "en": "Please describe what happened (e.g. water leak in the bathroom). You can also send a photo 📷",
    },
    "tenant_inquiry": {
        "ar": "تفضل، اكتب استفسارك أو طلبك وسيصل مباشرة لفريقنا.",
        "en": "Please type your inquiry or request and it will go straight to our team.",
    },
    "logged": {
        "ar": "✅ تم تسجيل {what} برقم #{id} وسيتواصل معك فريقنا قريباً.\n\nلإضافة بلاغ آخر أرسل 1، لاستفسار آخر أرسل 2، وللقائمة الرئيسية أرسل 0.",
        "en": "✅ Your {what} has been logged as #{id} and our team will contact you soon.\n\nSend 1 to report another issue, 2 for another inquiry, or 0 for the main menu.",
    },
    "photo_added": {
        "ar": "📷 تمت إضافة الصورة إلى البلاغ #{id}.",
        "en": "📷 Photo added to request #{id}.",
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


def _recent_request(db: Session, phone: str) -> TenantRequest | None:
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=30)
    return db.scalar(
        select(TenantRequest)
        .where(TenantRequest.phone == phone, TenantRequest.created_at >= since)
        .order_by(TenantRequest.id.desc())
    )


def _log_request(db: Session, conversation: Conversation, tenant: Tenant | None, phone: str, category: str,
                 text: str, media_id: str | None) -> TenantRequest:
    item = TenantRequest(
        tenant_id=tenant.id if tenant else None,
        phone=phone,
        category=category,
        text=(text or "").strip()[:2000] or ("صورة مرفقة" if media_id else "-"),
        status="open",
        media_ids=media_id,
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
) -> ReplyPayload | None:
    """Return the menu reply, or None to let the normal assistant answer (renters after choosing a type)."""
    stage = conversation.intake_stage
    t = _norm(text)

    # Back to the start
    if is_welcome or stage is None or (t in MENU_WORDS and not media_id):
        if stage is None or is_welcome or conversation.pref_lang not in {"ar", "en"}:
            conversation.intake_stage = "lang"
            return _pay(TEXT["lang"])
        conversation.intake_stage = "role"
        conversation.intake_role = None
        apply_listing_state(conversation, None)
        reset_flow(conversation)
        return _pay(TEXT["role"][_lang(conversation)])

    if stage == "lang":
        choice = _choice(text, {"ar": ["1", "ar", "arabic", "عربي", "العربية", "عربية"], "en": ["2", "en", "english", "انجليزي", "إنجليزي", "الانجليزية"]})
        if not choice:
            return _pay(TEXT["lang"])
        conversation.pref_lang = choice
        conversation.intake_stage = "role"
        return _pay(TEXT["role"][choice])

    lang = _lang(conversation)

    if stage == "role":
        choice = _choice(text, {
            "tenant": ["1", "tenant", "مستأجر", "مستاجر", "ساكن"],
            "renter": ["2", "rent", "looking", "renting", "ابحث", "أبحث", "إيجار", "ايجار", "استئجار", "استأجر"],
        })
        if not choice:
            return _pay(TEXT["role"][lang])
        conversation.intake_role = choice
        if choice == "renter":
            conversation.intake_stage = "rent_type"
            return _pay(TEXT["rent_type"][lang])
        tenant = find_tenant(db, wa_id)
        if tenant:
            conversation.intake_stage = "tenant_menu"
            return _pay(TEXT["tenant_menu"][lang].format(hello=_tenant_hello(tenant, conversation, lang)))
        conversation.intake_stage = "tenant_id"
        return _pay(TEXT["tenant_id"][lang])

    if stage == "rent_type":
        choice = _choice(text, {
            "showroom": ["1", "showroom", "show room", "معرض", "معارض", "محل"],
            "office": ["2", "office", "مكتب", "مكاتب"],
            "apartment": ["3", "apartment", "flat", "شقة", "شقه", "شقق", "سكن", "سكني"],
        })
        if not choice:
            return _pay(TEXT["rent_type"][lang])
        conversation.intake_stage = "done"
        return _show_type(settings, conversation, choice, lang)

    if stage == "tenant_id":
        if not t and not media_id:
            return _pay(TEXT["tenant_id"][lang])
        conversation.tenant_note = (text or "").strip()[:500]
        conversation.intake_stage = "tenant_menu"
        return _pay(TEXT["tenant_menu"][lang].format(hello=_tenant_hello(None, conversation, lang)))

    tenant = find_tenant(db, wa_id) if conversation.intake_role == "tenant" else None

    if stage == "tenant_menu":
        if media_id:  # extra photo for the request just logged
            recent = _recent_request(db, wa_id)
            if recent:
                recent.media_ids = ",".join(x for x in [recent.media_ids, media_id] if x)
                return _pay(TEXT["photo_added"][lang].format(id=recent.id))
        if t in {"1"}:
            conversation.intake_stage = "tenant_issue"
            return _pay(TEXT["tenant_issue"][lang])
        if t in {"2"}:
            conversation.intake_stage = "tenant_inquiry"
            return _pay(TEXT["tenant_inquiry"][lang])
        if not t and not media_id:
            return _pay(TEXT["tenant_menu"][lang].format(hello=_tenant_hello(tenant, conversation, lang)))
        # Free text from a tenant = an inquiry, saved straight away.
        item = _log_request(db, conversation, tenant, wa_id, "inquiry", text, media_id)
        return _pay(TEXT["logged"][lang].format(what="استفسارك" if lang == "ar" else "inquiry", id=item.id))

    if stage in {"tenant_issue", "tenant_inquiry"}:
        if not t and not media_id:
            return _pay(TEXT[stage][lang])
        category = "maintenance" if stage == "tenant_issue" else "inquiry"
        item = _log_request(db, conversation, tenant, wa_id, category, text, media_id)
        conversation.intake_stage = "tenant_menu"
        what = ("بلاغك" if category == "maintenance" else "استفسارك") if lang == "ar" else ("report" if category == "maintenance" else "inquiry")
        return _pay(TEXT["logged"][lang].format(what=what, id=item.id))

    # stage == "done": renters continue with the normal assistant
    return None
