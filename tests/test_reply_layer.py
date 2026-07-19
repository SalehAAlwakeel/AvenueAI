import pytest

from app.config import Settings
from app.i18n import detect_lang
from app.listings import filter_listings, get_effective_rent, load_live_listings
from app.models import Conversation
from app.query_classifier import (
    classify_query,
    extract_criteria,
    extract_property_selection,
    is_budget_skip,
    is_more_info_request,
)
from app.reply_layer import (
    PAGE_SIZE,
    build_ask_district_prompt,
    format_price_line,
    generate_listing_reply,
    handle_more_info,
)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        whatsapp_access_token="test",
        whatsapp_phone_number_id="test",
        whatsapp_verify_token="test",
        whatsapp_app_secret="test",
        openai_api_key="test",
        smart_ai_enabled=False,
        listings_file="data/BaitAlMinhaj_Vacancies_AI_READY.xlsx",
    )


@pytest.fixture
def listings(settings: Settings) -> list[dict]:
    return load_live_listings(settings)


@pytest.fixture
def conversation() -> Conversation:
    return Conversation(wa_id="123", listing_match_ids=None, listing_offset=0, awaiting_district=False)


def run_flow(settings: Settings, conversation: Conversation, messages: list[str]):
    """Send messages through the flow in order; return the last (reply, state)."""
    reply, state = None, None
    for message in messages:
        reply, state = generate_listing_reply(settings, message, conversation)
    return reply, state


def test_detect_lang():
    assert detect_lang("What units are available?") == "en"
    assert detect_lang("وش المتوفر عندكم؟") == "ar"
    assert detect_lang("") == "ar"


def test_broad_queries_classified_as_broad():
    assert classify_query("وش المتوفر عندكم؟") == "BROAD"
    assert classify_query("what do you have?") == "BROAD"
    assert classify_query("أبغى أستأجر") == "BROAD"


def test_specific_queries_classified_as_specific():
    assert classify_query("شقق الملز") == "SPECIFIC"
    assert classify_query("مكتب بميزانية 100000") == "SPECIFIC"
    assert classify_query("معرض في الخرج") == "SPECIFIC"
    assert classify_query("3 bedroom apartment") == "SPECIFIC"


# ---- Guided flow: type → district → budget → best matches ----


def test_broad_query_asks_for_type_first(settings: Settings, conversation: Conversation):
    reply, state = generate_listing_reply(settings, "وش المتوفر عندكم؟", conversation)
    assert "BM-" not in reply
    assert "أي نوع" in reply or "نوع" in reply
    assert conversation.flow_stage == "type"


def test_broad_query_english_asks_for_type_in_english(settings: Settings, conversation: Conversation):
    reply, state = generate_listing_reply(settings, "What units are available?", conversation)
    assert "type" in reply.lower()
    assert "أي" not in reply
    assert conversation.flow_stage == "type"


def test_type_answer_asks_for_district_with_counts(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["وش المتوفر عندكم؟", "شقة"])
    assert conversation.flow_stage == "district"
    assert conversation.pref_unit_type == "apartment"
    assert "الملز" in reply  # only district with apartments
    assert "الخرج" not in reply  # Kharj has no apartments


def test_numeric_type_answer_accepted(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["what do you have?", "1"])
    assert conversation.pref_unit_type == "apartment"
    assert conversation.flow_stage == "district"


def test_district_answer_asks_for_budget(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["وش المتوفر عندكم؟", "شقة", "الملز"])
    assert conversation.flow_stage == "budget"
    assert "ميزانيتك" in reply


def test_budget_answer_shows_best_matches(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["وش المتوفر عندكم؟", "شقة", "الملز", "50000"])
    assert conversation.flow_stage == "shown"
    assert reply.count("🏠") <= PAGE_SIZE
    assert "🏠" in reply
    assert state is not None
    assert state.match_ids


def test_budget_skip_shows_all_options(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["what do you have?", "apartment", "Malaz", "any"])
    assert conversation.flow_stage == "shown"
    assert "🏠" in reply
    assert state is not None
    assert len(state.match_ids) == 13  # all Malaz apartments


def test_full_query_skips_to_budget(settings: Settings, conversation: Conversation):
    reply, state = generate_listing_reply(settings, "شقق الملز", conversation)
    assert conversation.flow_stage == "budget"
    assert conversation.pref_unit_type == "apartment"
    assert conversation.pref_district_en == "Al Malaz"


def test_full_query_with_budget_shows_results_immediately(settings: Settings, conversation: Conversation):
    reply, state = generate_listing_reply(settings, "شقة في الملز بميزانية 50000", conversation)
    assert conversation.flow_stage == "shown"
    assert "🏠" in reply
    assert reply.count("🏠") <= PAGE_SIZE


def test_budget_sorted_by_fit(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["شقة في الملز بميزانية 47000"])
    assert state is not None
    listings = load_live_listings(settings)
    lookup = {row["id"]: row for row in listings}
    first = lookup[state.match_ids[0]]
    assert get_effective_rent(first) == 47000


def test_office_district_options_exclude_kharj(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["أبغى أستأجر", "مكتب"])
    assert conversation.flow_stage == "district"
    assert "الخرج" not in reply


def test_paging_returns_next_page(settings: Settings, conversation: Conversation):
    first_reply, first_state = run_flow(
        settings, conversation, ["وش المتوفر عندكم؟", "شقة", "الملز", "مفتوح"]
    )
    assert first_state is not None
    assert len(first_state.match_ids) > PAGE_SIZE

    conversation.listing_match_ids = ",".join(first_state.match_ids)
    conversation.listing_offset = first_state.offset

    second_reply, second_state = generate_listing_reply(settings, "أرسل الباقي", conversation)
    assert second_reply != first_reply
    assert second_state is not None
    assert second_state.offset > conversation.listing_offset


def test_unserved_district_gets_sorry_and_closest(settings: Settings, conversation: Conversation):
    reply, state = generate_listing_reply(settings, "عندكم شي في النرجس؟", conversation)
    assert "ما عندنا حالياً عقارات متاحة في حي النرجس" in reply
    assert "أقرب الوحدات" in reply
    assert state is not None
    assert "النرجس" not in reply.split("أقرب")[1]


def test_zero_type_match_in_served_district_offers_alternatives(
    settings: Settings, conversation: Conversation
):
    reply, state = run_flow(settings, conversation, ["شقة في الخرج", "مفتوح"])
    assert "نفس الحي" in reply or "أقرب" in reply or "ما عندي" in reply
    assert state is not None


# ---- More info → photos + escalation ----


def test_more_info_detection():
    assert is_more_info_request("I want more info on the first one")
    assert is_more_info_request("أبغى تفاصيل أكثر عن الشقة الأولى")
    assert is_more_info_request("send me photos")
    assert not is_more_info_request("وش المتوفر عندكم؟")


def test_budget_skip_detection():
    assert is_budget_skip("any")
    assert is_budget_skip("مفتوح")
    assert not is_budget_skip("50000")


def test_property_selection_by_ordinal(listings: list[dict]):
    shown = listings[:3]
    assert extract_property_selection("more info on the first one", shown) == shown[0]
    assert extract_property_selection("الثاني", shown) == shown[1]


def test_property_selection_by_unit_number(listings: list[dict]):
    shown = [row for row in listings if row.get("district_en") == "Al Malaz"][:3]
    target = shown[1]
    import re

    unit_number = re.findall(r"\d+", str(target["unit_ar"]))[0]
    assert extract_property_selection(f"تفاصيل شقة رقم {unit_number}", shown) == target


def test_more_info_escalates_to_agent(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["شقة في الملز بميزانية 50000"])
    conversation.listing_match_ids = ",".join(state.match_ids)
    conversation.listing_offset = state.offset

    payload = handle_more_info(settings, "أبغى تفاصيل أكثر عن الأولى", conversation)
    assert payload is not None
    assert payload.escalated is True
    assert settings.agent_phone in payload.text
    assert conversation.status == "human"


def test_more_info_ambiguous_asks_which(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["شقة في الملز بميزانية 50000"])
    conversation.listing_match_ids = ",".join(state.match_ids)
    conversation.listing_offset = state.offset

    payload = handle_more_info(settings, "أبغى تفاصيل أكثر", conversation)
    assert payload is not None
    assert payload.escalated is False
    assert "أي وحدة" in payload.text


# ---- Formatting invariants ----


def test_price_model_qualifiers(listings: list[dict]):
    by_model = {}
    for row in listings:
        by_model.setdefault(row["price_model"], row)

    assert "لا يشمل رسوم التأجير والخدمات" in format_price_line(by_model["excl_fees"])
    assert "شامل الكهرباء والمياه والخدمات" in format_price_line(by_model["incl_all"])
    assert "دفعة واحدة" in format_price_line(by_model["plans"])
    assert "لا يشمل الضريبة والرسوم" in format_price_line(by_model["excl_vat_fees"])


def test_price_model_qualifiers_english(listings: list[dict]):
    by_model = {}
    for row in listings:
        by_model.setdefault(row["price_model"], row)

    assert "excludes leasing & service fees" in format_price_line(by_model["excl_fees"], lang="en")
    assert "includes electricity, water & services" in format_price_line(by_model["incl_all"], lang="en")
    assert "One payment" in format_price_line(by_model["plans"], lang="en")
    assert "excludes VAT & fees" in format_price_line(by_model["excl_vat_fees"], lang="en")


def test_broad_prompt_lists_all_served_districts(listings: list[dict]):
    prompt = build_ask_district_prompt(listings)
    for district in ["الازدهار", "العليا", "المرسلات", "الملز", "النزهة", "الخرج"]:
        assert district in prompt
    assert "BM-" not in prompt


def test_budget_filter_excludes_over_budget_units(settings: Settings, listings: list[dict]):
    criteria = extract_criteria("شقة بميزانية 50000")
    matches = filter_listings(listings, criteria)
    assert matches
    assert all(get_effective_rent(row) <= 50000 for row in matches)


def test_cards_include_district(settings: Settings, conversation: Conversation):
    reply, _ = run_flow(settings, conversation, ["مكتب في العليا", "مفتوح"])
    assert "العليا" in reply


def test_english_flow_end_to_end(settings: Settings, conversation: Conversation):
    reply, state = run_flow(
        settings, conversation, ["What do you have available?", "office", "Olaya", "any"]
    )
    assert conversation.flow_stage == "shown"
    assert "Al Olaya" in reply
    assert "SAR" in reply
    assert "شقة" not in reply and "مكتب" not in reply
