import pytest

from app.config import Settings
from app.i18n import detect_lang
from app.listings import filter_listings, get_effective_rent, load_live_listings
from app.models import Conversation
from app.ai import generate_reply
from app.query_classifier import (
    classify_query,
    extract_area_sqm,
    extract_bedrooms,
    extract_criteria,
    extract_property_selection,
    is_affirmative,
    is_detail_skip,
    is_greeting_message,
    is_more_info_request,
    is_rent_intent,
    is_visit_request,
)
from app.reply_layer import (
    PAGE_SIZE,
    build_ask_district_prompt,
    format_price_line,
    generate_listing_reply,
    handle_unit_followup,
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


# ---- Guided flow: type → district → bedrooms/area → best matches ----


def test_welcome_message_asks_type(settings: Settings, conversation: Conversation):
    reply, state = generate_listing_reply(settings, "السلام عليكم", conversation)
    assert "السلام عليكم ورحمة الله وبركاته" in reply
    assert "سكن، معارض أو مكاتب" in reply
    assert conversation.flow_stage == "type"


def test_hello_mid_flow_restarts_at_type(settings: Settings, conversation: Conversation):
    """If prefs were left from a previous search, hello must not ask for area."""
    conversation.flow_stage = "detail"
    conversation.pref_unit_type = "office"
    conversation.pref_district_en = "Al Olaya"
    assert is_greeting_message("hello")

    payload = generate_reply(settings, [], "hello", conversation)
    assert "area" not in payload.text.lower() and "المساحة" not in payload.text
    assert "housing" in payload.text.lower() or "سكن" in payload.text
    assert conversation.flow_stage == "type"
    assert conversation.pref_unit_type is None
    assert conversation.pref_district_en is None


def test_numeric_reply_keeps_english_language(settings: Settings, conversation: Conversation):
    reply, _ = run_flow(settings, conversation, ["showroom", "Al Mursalat", "200"])
    assert conversation.pref_lang == "en"
    assert "ريال" not in reply
    assert "SAR" in reply or "sqm" in reply or "more info" in reply.lower() or "Do you need" in reply



def test_broad_query_asks_for_type_first(settings: Settings, conversation: Conversation):
    reply, state = generate_listing_reply(settings, "وش المتوفر عندكم؟", conversation)
    assert "BM-" not in reply
    assert "سكن" in reply and "معارض" in reply and "مكاتب" in reply
    assert conversation.flow_stage == "type"


def test_broad_query_english_asks_for_type_in_english(settings: Settings, conversation: Conversation):
    reply, state = generate_listing_reply(settings, "What units are available?", conversation)
    assert "housing" in reply.lower() or "apartment" in reply.lower()
    assert "أي" not in reply
    assert conversation.flow_stage == "type"


def test_type_answer_asks_for_district_with_counts(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["وش المتوفر عندكم؟", "سكن"])
    assert conversation.flow_stage == "district"
    assert conversation.pref_unit_type == "apartment"
    assert "الملز" in reply
    assert "الخرج" not in reply
    assert "حي أو مدينة" in reply


def test_numeric_type_answer_accepted(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["what do you have?", "1"])
    assert conversation.pref_unit_type == "apartment"
    assert conversation.flow_stage == "district"


def test_menu_2_is_showroom(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["السلام عليكم", "2"])
    assert conversation.pref_unit_type == "showroom"
    assert conversation.flow_stage == "district"


def test_district_answer_asks_for_bedrooms_for_apartment(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["وش المتوفر عندكم؟", "شقة", "الملز"])
    assert conversation.flow_stage == "detail"
    assert "غرف النوم" in reply


def test_district_answer_asks_for_area_for_office(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["أبغى أستأجر", "مكتب", "العليا"])
    assert conversation.flow_stage == "detail"
    assert "المساحة" in reply
    assert "متر" in reply


def test_bedrooms_answer_shows_best_matches(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["وش المتوفر عندكم؟", "شقة", "الملز", "2"])
    assert conversation.flow_stage == "shown"
    assert reply.count("🏠") <= PAGE_SIZE
    assert "🏠" in reply
    assert state is not None
    assert state.match_ids
    assert conversation.pref_bedrooms == 2.0


def test_detail_skip_shows_all_options(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["what do you have?", "apartment", "Malaz", "any"])
    assert conversation.flow_stage == "shown"
    assert "🏠" in reply
    assert state is not None
    assert len(state.match_ids) == 13  # all Malaz apartments


def test_full_query_skips_to_detail(settings: Settings, conversation: Conversation):
    reply, state = generate_listing_reply(settings, "شقق الملز", conversation)
    assert conversation.flow_stage == "detail"
    assert conversation.pref_unit_type == "apartment"
    assert conversation.pref_district_en == "Al Malaz"
    assert "غرف النوم" in reply


def test_explicit_bedrooms_in_query_shows_results(settings: Settings, conversation: Conversation):
    reply, state = generate_listing_reply(settings, "شقة في الملز 2 غرف", conversation)
    assert conversation.flow_stage == "shown"
    assert "🏠" in reply
    assert reply.count("🏠") <= PAGE_SIZE


def test_office_area_filters_and_sorts(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["مكتب في العليا", "100"])
    assert conversation.flow_stage == "shown"
    assert state is not None
    listings = load_live_listings(settings)
    lookup = {row["id"]: row for row in listings}
    first = lookup[state.match_ids[0]]
    assert first.get("type") == "office"
    assert first.get("district_en") == "Al Olaya"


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
    assert "لا تتوفر لدينا حالياً عقارات في حي النرجس" in reply
    assert "أقرب الوحدات" in reply
    assert state is not None
    assert "النرجس" not in reply.split("أقرب")[1]


def test_zero_type_match_in_served_district_offers_alternatives(
    settings: Settings, conversation: Conversation
):
    reply, state = run_flow(settings, conversation, ["شقة في الخرج", "مفتوح"])
    assert "نفس الحي" in reply or "أقرب" in reply or "لا تتوفر" in reply or "لم أجد" in reply
    assert state is not None


# ---- More info → video + visit/rent contacts ----


def test_more_info_detection():
    assert is_more_info_request("I want more info on the first one")
    assert is_more_info_request("أبغى تفاصيل أكثر عن الشقة الأولى")
    assert is_more_info_request("send me photos")
    assert is_affirmative("نعم")
    assert is_visit_request("أبي أزور الوحدة")
    assert is_rent_intent("أبي أستأجر")
    assert not is_more_info_request("وش المتوفر عندكم؟")


def test_detail_skip_detection():
    assert is_detail_skip("any")
    assert is_detail_skip("مفتوح")
    assert not is_detail_skip("50000")


def test_extract_bedrooms_and_area():
    assert extract_bedrooms("2 غرف") == 2
    assert extract_bedrooms("3", allow_bare=True) == 3
    assert extract_bedrooms("3", allow_bare=False) is None
    assert extract_area_sqm("مساحة 120") == 120
    assert extract_area_sqm("100", allow_bare=True) == 100
    assert extract_area_sqm("100", allow_bare=False) is None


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


def test_cards_ask_for_more_info_not_viewing(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["شقة في الملز 2 غرف"])
    assert "معلومات إضافية" in reply
    assert "معاينة" not in reply
    assert state is not None


HANDOVER_LINK = "https://wa.me/966554898000?text="


def test_choosing_a_unit_hands_over_to_leasing_team(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["شقة في الملز 2 غرف"])
    conversation.listing_match_ids = ",".join(state.match_ids)
    conversation.listing_offset = state.offset

    payload = handle_unit_followup(settings, "نعم عن الأولى", conversation)
    assert payload is not None
    assert payload.escalated is True
    assert payload.handover and payload.handover["listing_ids"] == [state.match_ids[0]]
    assert HANDOVER_LINK in payload.text
    assert "فريق التأجير" in payload.text
    assert settings.ceo_phone not in payload.text


def test_choosing_by_number_hands_over(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["شقة في الملز 2 غرف"])
    if len(state.match_ids) < 2:
        pytest.skip("needs two matches")
    for choice in ("2", "٢", "رقم 2", "الثانية"):
        conversation.listing_match_ids = ",".join(state.match_ids)
        conversation.listing_offset = state.offset
        payload = handle_unit_followup(settings, choice, conversation)
        assert payload is not None, choice
        assert payload.handover["listing_ids"] == [state.match_ids[1]], choice
        assert HANDOVER_LINK in payload.text


def test_rent_intent_hands_over(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["شقة في الملز 2 غرف"])
    conversation.listing_match_ids = state.match_ids[0]
    conversation.listing_offset = 1

    payload = handle_unit_followup(settings, "أبي أستأجر", conversation)
    assert payload is not None
    assert payload.handover is not None
    assert HANDOVER_LINK in payload.text


def test_unrelated_text_is_not_a_choice(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["شقة في الملز 2 غرف"])
    conversation.listing_match_ids = ",".join(state.match_ids)
    conversation.listing_offset = state.offset
    assert handle_unit_followup(settings, "عندكم مكاتب في العليا؟", conversation) is None


def test_more_info_ambiguous_asks_which(settings: Settings, conversation: Conversation):
    reply, state = run_flow(settings, conversation, ["شقة في الملز 2 غرف"])
    conversation.listing_match_ids = ",".join(state.match_ids)
    conversation.listing_offset = state.offset

    payload = handle_unit_followup(settings, "أبغى تفاصيل أكثر", conversation)
    assert payload is not None
    assert payload.handover is None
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
