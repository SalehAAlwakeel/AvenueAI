import logging

from app.config import Settings
from app.i18n import resolve_lang
from app.listings import load_live_listings
from app.models import Conversation, Message
from app.query_classifier import is_greeting_message, is_listing_query, is_unit_choice, is_unit_followup
from app.reply_layer import (
    ListingReplyState,
    ReplyPayload,
    generate_listing_reply,
    handle_unit_followup,
    reset_flow,
)
from app.smart_router import analyze_message, generate_conversational_reply

logger = logging.getLogger(__name__)

HANDOFF_KEYWORDS = [
    "negotiat", "discount", "تفاوض", "خصم",
    "complaint", "شكوى",
    "contract", "عقد", "vat", "ضريبة", "financing", "تمويل",
    "speak to human", "talk to agent", "موظف", "بشري",
]

_ESCALATION_MSG = {
    "ar": "شكراً لك. حوّلنا طلبك لفريق التأجير وسيتواصلون معك قريباً.\nللتواصل المباشر على واتساب: {link}",
    "en": "Thank you. We've passed your request to our leasing team and they'll contact you shortly.\nWhatsApp them directly: {link}",
}

FLOW_STAGES = {"type", "district", "detail"}


def should_escalate(text: str, settings: Settings) -> bool:
    lowered = text.lower()
    if any(keyword in lowered for keyword in settings.escalation_keyword_list):
        return True
    return any(keyword in lowered for keyword in HANDOFF_KEYWORDS)


def _escalation_reply(settings: Settings, user_message: str, conversation: Conversation | None = None) -> ReplyPayload:
    lang = resolve_lang(user_message, conversation)
    digits = "".join(ch for ch in settings.handover_phone if ch.isdigit())
    return ReplyPayload(
        text=_ESCALATION_MSG[lang].format(link=f"https://wa.me/{digits}"),
        escalated=True,
        handover={"listing_ids": [], "units": [], "reason": "asked_for_person", "summary": user_message[:300]},
    )


def apply_listing_state(conversation: Conversation, state: ListingReplyState | None) -> None:
    if state is None:
        conversation.listing_match_ids = None
        conversation.listing_offset = 0
        conversation.awaiting_district = False
        return
    conversation.listing_match_ids = ",".join(state.match_ids) if state.match_ids else None
    conversation.listing_offset = state.offset
    conversation.awaiting_district = state.awaiting_district


def generate_reply(
    settings: Settings,
    history: list[Message],
    user_message: str,
    conversation: Conversation,
    force_escalation: bool = False,
    channel: str = "whatsapp",
    lang: str | None = None,
) -> ReplyPayload:
    """Answer a renter. The AI agent is the brain; the older rule-based flow answers if the AI is unreachable."""
    # A unit was just shown with "does it suit you? 1 yes / 2 other options".
    if conversation.presented_listing_id:
        from app.presentation import OTHER_OPTIONS, answer_to_offer, handover_payload

        answer = answer_to_offer(user_message)
        if answer:
            offer_lang = conversation.pref_lang if conversation.pref_lang in {"ar", "en"} else resolve_lang(user_message)
            row = next((r for r in load_live_listings(settings)
                        if str(r.get("id")) == conversation.presented_listing_id), None)
            conversation.presented_listing_id = None
            if answer == "yes" and row is not None:
                return handover_payload(settings, conversation, row, offer_lang)
            conversation.chosen_listing_id = None
            user_message, lang = OTHER_OPTIONS[offer_lang], offer_lang
    if settings.agent_enabled:
        from app.agent import run_agent

        try:
            return run_agent(settings, history, user_message, conversation, channel=channel, lang=lang)
        except Exception:
            logger.exception("AI agent failed; answering with the rule-based assistant")
            force_escalation = force_escalation or should_escalate(user_message, settings)
    try:
        return legacy_generate_reply(settings, history, user_message, conversation, force_escalation)
    except Exception:
        logger.exception("Rule-based assistant failed too; sending the safe reply")
        lang = resolve_lang(user_message, conversation)
        digits = "".join(ch for ch in settings.handover_phone if ch.isdigit())
        text = (
            f"حياك الله! يسعد فريق التأجير بخدمتك مباشرة على واتساب: https://wa.me/{digits}\nأو أرسل 0 للقائمة الرئيسية."
            if lang == "ar" else
            f"Happy to help! Our leasing team can assist you directly on WhatsApp: https://wa.me/{digits}\nOr send 0 for the main menu."
        )
        return ReplyPayload(text=text)


def legacy_generate_reply(
    settings: Settings,
    history: list[Message],
    user_message: str,
    conversation: Conversation,
    force_escalation: bool = False,
) -> ReplyPayload:
    if force_escalation:
        apply_listing_state(conversation, None)
        reset_flow(conversation)
        return _escalation_reply(settings, user_message, conversation)

    # After units are shown: the customer picks a unit → hand over to the leasing team.
    if conversation.listing_match_ids and (is_unit_followup(user_message) or is_unit_choice(user_message)):
        payload = handle_unit_followup(settings, user_message, conversation)
        if payload is not None:
            return payload

    analysis = analyze_message(settings, history, user_message, conversation)

    if analysis.intent == "handoff" or should_escalate(user_message, settings):
        apply_listing_state(conversation, None)
        reset_flow(conversation)
        conversation.status = "human"
        return _escalation_reply(settings, user_message, conversation)

    # Hello / السلام عليكم always restarts from unit type — never continue
    # a previous district/area step mid-conversation.
    is_greeting = analysis.intent == "greeting" or is_greeting_message(user_message)
    if is_greeting:
        apply_listing_state(conversation, None)
        reset_flow(conversation)
        conversation.status = "ai"
        reply, state = generate_listing_reply(settings, user_message, conversation)
        apply_listing_state(conversation, state)
        return ReplyPayload(text=reply)

    # Mid-flow replies (type / district / bedrooms-or-area) stay in the flow.
    in_flow = conversation.flow_stage in FLOW_STAGES
    use_listing = in_flow or analysis.use_listing_layer or is_listing_query(user_message)
    if use_listing:
        reply, state = generate_listing_reply(
            settings,
            user_message,
            conversation,
            criteria_override=analysis.criteria,
        )
        apply_listing_state(conversation, state)
        return ReplyPayload(text=reply)

    text = generate_conversational_reply(settings, history, user_message, conversation)
    return ReplyPayload(text=text)
