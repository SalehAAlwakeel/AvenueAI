from app.config import Settings
from app.i18n import resolve_lang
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

HANDOFF_KEYWORDS = [
    "negotiat", "discount", "تفاوض", "خصم",
    "complaint", "شكوى",
    "contract", "عقد", "vat", "ضريبة", "financing", "تمويل",
    "speak to human", "talk to agent", "موظف", "بشري",
]

_ESCALATION_MSG = {
    "ar": "شكراً لصبرك. سيتواصل معك أحد أعضاء فريقنا قريباً عبر واتساب.\nللتواصل المباشر: {phone}",
    "en": "Thanks for your patience. One of our team members will reach out to you shortly on WhatsApp.\nDirect contact: {phone}",
}

FLOW_STAGES = {"type", "district", "detail"}


def should_escalate(text: str, settings: Settings) -> bool:
    lowered = text.lower()
    if any(keyword in lowered for keyword in settings.escalation_keyword_list):
        return True
    return any(keyword in lowered for keyword in HANDOFF_KEYWORDS)


def _escalation_reply(settings: Settings, user_message: str, conversation: Conversation | None = None) -> ReplyPayload:
    lang = resolve_lang(user_message, conversation)
    return ReplyPayload(
        text=_ESCALATION_MSG[lang].format(phone=settings.agent_phone),
        escalated=True,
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
