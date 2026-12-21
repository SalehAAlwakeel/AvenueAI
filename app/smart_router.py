import json
import logging
from dataclasses import dataclass

from openai import OpenAI

from app.config import Settings
from app.i18n import lang_name, resolve_lang
from app.listings import get_served_districts, load_live_listings
from app.models import Conversation, Message
from app.query_classifier import (
    QueryCriteria,
    extract_criteria,
    extract_unserved_district,
    is_greeting_message,
    is_listing_query,
    is_paging_request,
)

logger = logging.getLogger(__name__)

SERVED_DISTRICT_OPTIONS = [
    "Al Olaya",
    "Al Izdihar",
    "Al Mursalat",
    "Al Malaz",
    "Al Nuzha",
    "Al Kharj (city)",
]


@dataclass
class MessageAnalysis:
    intent: str = "general"
    use_listing_layer: bool = False
    is_paging: bool = False
    criteria: QueryCriteria | None = None


def build_inventory_context(settings: Settings) -> str:
    listings = load_live_listings(settings)
    districts = get_served_districts(listings)
    lines = ["Live inventory summary (bot_ready=yes only):"]
    for bucket in districts:
        city = bucket.get("city") or "Riyadh"
        types = "، ".join(f"{count} {label}" for label, count in bucket["types"].items())
        lines.append(f"- {bucket['district_ar']} ({city}): {types}")
    lines.append(f"Total units: {len(listings)}")
    return "\n".join(lines)


def _history_snippet(history: list[Message], limit: int = 6) -> str:
    rows = history[-limit:]
    return "\n".join(f"{item.role}: {item.content[:200]}" for item in rows)


def _criteria_from_analysis(data: dict, raw_text: str) -> QueryCriteria:
    criteria = extract_criteria(raw_text)
    district_en = data.get("district_en")
    if district_en in SERVED_DISTRICT_OPTIONS:
        criteria.district_en = district_en
        if "district" not in criteria.signals:
            criteria.signals.append("district")
        from app.listings import district_ar_for_en

        criteria.district_ar = district_ar_for_en(district_en)

    unit_type = data.get("unit_type")
    if unit_type in {"apartment", "office", "showroom"}:
        criteria.unit_type = unit_type
        if "type" not in criteria.signals:
            criteria.signals.append("type")

    city = data.get("city")
    if city in {"Riyadh", "Al Kharj"}:
        criteria.city = city
        if "city" not in criteria.signals:
            criteria.signals.append("city")

    budget = data.get("budget_sar")
    if isinstance(budget, (int, float)) and budget > 0:
        criteria.budget = float(budget)
        if "budget" not in criteria.signals:
            criteria.signals.append("budget")

    bedrooms = data.get("bedrooms")
    if isinstance(bedrooms, int) and bedrooms > 0:
        criteria.bedrooms = bedrooms
        if "bedrooms" not in criteria.signals:
            criteria.signals.append("bedrooms")

    area_sqm = data.get("area_sqm")
    if isinstance(area_sqm, (int, float)) and area_sqm > 0:
        criteria.area_sqm = float(area_sqm)
        if "area" not in criteria.signals:
            criteria.signals.append("area")

    criteria.raw_text = raw_text
    return criteria


def _rule_based_analysis(text: str, conversation: Conversation) -> MessageAnalysis:
    # Greetings first so "hello" never gets treated as a mid-flow answer.
    if is_greeting_message(text):
        return MessageAnalysis(intent="greeting", use_listing_layer=True)

    if is_paging_request(text):
        return MessageAnalysis(intent="paging", use_listing_layer=True, is_paging=True)

    criteria = extract_criteria(text)
    unserved_key, _ = extract_unserved_district(text)

    if unserved_key or is_listing_query(text):
        return MessageAnalysis(
            intent="listing",
            use_listing_layer=True,
            criteria=criteria,
        )

    if conversation.awaiting_district and criteria.district_en:
        return MessageAnalysis(intent="district_pick", use_listing_layer=True, criteria=criteria)

    return MessageAnalysis(intent="general", use_listing_layer=False)


def analyze_message(
    settings: Settings,
    history: list[Message],
    user_message: str,
    conversation: Conversation,
) -> MessageAnalysis:
    if not settings.smart_ai_enabled:
        return _rule_based_analysis(user_message, conversation)

    client = OpenAI(api_key=settings.openai_api_key, timeout=20.0, max_retries=1)
    inventory = build_inventory_context(settings)
    awaiting = "yes" if conversation.awaiting_district else "no"

    system = f"""You route WhatsApp messages for Bait Al-Minhaj leasing bot (rentals only, never sales).
Return JSON only with keys:
- intent: listing|paging|greeting|thanks|general|handoff|district_pick
- use_listing_layer: boolean (true when customer asks about units, areas, rent, availability, or picks a district)
- is_paging: boolean
- district_en: null or one of {SERVED_DISTRICT_OPTIONS}
- unit_type: null or apartment|office|showroom
- city: null or Riyadh|Al Kharj
- budget_sar: null or integer annual SAR
- bedrooms: null or integer (apartment bedroom count)
- area_sqm: null or integer (requested office/showroom size in sqm)

Rules:
- If awaiting_district={awaiting} and user names a district, intent=district_pick and use_listing_layer=true.
- Greeting / first contact (السلام عليكم, hi, hello): intent=greeting and use_listing_layer=true so the welcome funnel starts.
- paging: "أرسل الباقي", "send more", etc.
- handoff: human agent, viewing booking with frustration, negotiation, legal questions.
- listing: anything about available units, areas, prices, types — even conversational Arabic.
- general: company info not answerable from inventory, hours, thanks, greetings mixed with small talk.
- Never invent units or prices. Routing only.

{inventory}
"""

    try:
        response = client.chat.completions.create(
            model=settings.openai_router_model,
            messages=[
                {"role": "system", "content": system},
                {
                    "role": "user",
                    "content": (
                        f"Recent conversation:\n{_history_snippet(history)}\n\n"
                        f"Latest message: {user_message}"
                    ),
                },
            ],
            max_completion_tokens=250,
            response_format={"type": "json_object"},
        )
        raw = response.choices[0].message.content or "{}"
        data = json.loads(raw)
        criteria = _criteria_from_analysis(data, user_message)
        return MessageAnalysis(
            intent=str(data.get("intent") or "general"),
            use_listing_layer=bool(data.get("use_listing_layer")),
            is_paging=bool(data.get("is_paging")) or is_paging_request(user_message),
            criteria=criteria,
        )
    except Exception:
        logger.exception("Smart router failed, falling back to rules")
        return _rule_based_analysis(user_message, conversation)


_FALLBACK_GREETING = {
    "ar": "أهلاً بك! كيف أقدر أساعدك؟ للتواصل: {phone}",
    "en": "Welcome! How can I help you? Contact: {phone}",
}


def generate_conversational_reply(
    settings: Settings,
    history: list[Message],
    user_message: str,
    conversation: Conversation,
) -> str:
    client = OpenAI(api_key=settings.openai_api_key, timeout=20.0, max_retries=1)
    from app.prompts import build_system_prompt

    lang = resolve_lang(user_message, conversation)
    inventory = build_inventory_context(settings)
    context_note = ""
    if conversation.awaiting_district:
        context_note = (
            "\nThe customer was just asked which district they prefer. "
            "If their message is unclear, politely ask them to name one of the served districts."
        )

    system = (
        f"{build_system_prompt(settings)}\n\n"
        f"{inventory}\n"
        f"{context_note}\n\n"
        "You handle greetings and general questions only. "
        "Do NOT list individual unit prices or invent availability. "
        "Do NOT enumerate districts, area names, or unit/inventory counts yourself, even a partial or "
        "example subset — the live structured system handles that with the full, accurate list. "
        "If the customer asks what's available, how many units/districts you have, or anything about "
        "specific areas, just tell them to say what they're looking for (district, type, or budget) and "
        "you'll show the live list — never summarize the inventory in free text. "
        f"The customer's latest message is in {lang_name(lang)}. Reply ONLY in {lang_name(lang)}, "
        "regardless of what language earlier turns or these instructions are in. "
        "Keep WhatsApp messages concise (2-5 sentences). "
        "End with one helpful question when appropriate."
    )

    messages: list[dict[str, str]] = [{"role": "system", "content": system}]
    for item in history:
        if item.role in {"user", "assistant"}:
            messages.append({"role": item.role, "content": item.content})
    messages.append({"role": "user", "content": user_message})

    response = client.chat.completions.create(
        model=settings.openai_chat_model,
        messages=messages,
        max_completion_tokens=500,
    )
    content = response.choices[0].message.content
    if content:
        return content.strip()
    return _FALLBACK_GREETING[lang].format(phone=settings.agent_phone)
