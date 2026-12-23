"""Scenario tests for the AI leasing assistant.

The AI model is replaced by a scripted stand-in so every path through the code
(cards, hand-over, guardrails, fallbacks, menu, voice notes, website) is checked
without calling OpenAI.
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app.agent as agent_mod
import app.webhook as webhook
import app.web_api as web_api
from app.agent import asks_for_human, build_system_prompt, run_agent
from app.ai import generate_reply
from app.config import get_settings
from app.database import SessionLocal
from app.main import app
from app.models import Conversation, Lead, Message, TenantRequest
from tests.test_crm import _wa_post

LISTINGS = Path("data/BaitAlMinhaj_Vacancies_AI_READY.xlsx")
pytestmark = pytest.mark.skipif(not LISTINGS.exists(), reason="vacancy workbook not present")
TEAM = "966554898000"


# ---------------------------------------------------------------------------
# Scripted stand-in for the OpenAI client
# ---------------------------------------------------------------------------
def _tool_call(i, name, args):
    return SimpleNamespace(id=f"call_{i}", type="function",
                           function=SimpleNamespace(name=name, arguments=json.dumps(args, ensure_ascii=False)))


class FakeAI:
    """Each step is either {"tools": [(name, args), ...]} or {"text": "..."}."""

    def __init__(self, steps, fail_models=(), fail_param=False, raise_all=False):
        self.steps = list(steps)
        self.calls = []
        self.fail_models = set(fail_models)
        self.fail_param = fail_param
        self.raise_all = raise_all
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls.append({**kw, "messages": [dict(m) for m in kw["messages"]]})
        if self.raise_all:
            raise RuntimeError("connection error")
        if kw["model"] in self.fail_models:
            raise RuntimeError(f"The model `{kw['model']}` does not exist or you do not have access to it.")
        if self.fail_param and "max_completion_tokens" in kw:
            raise RuntimeError("Unsupported parameter: 'max_completion_tokens' is not supported with this model.")
        step = self.steps.pop(0) if self.steps else {"text": "حياك الله"}
        if "tools" in step:
            calls = [_tool_call(i, n, a) for i, (n, a) in enumerate(step["tools"])]
            msg = SimpleNamespace(content=step.get("text", ""), tool_calls=calls)
        else:
            msg = SimpleNamespace(content=step["text"], tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


@pytest.fixture()
def settings(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "agent_enabled", True)
    return s


@pytest.fixture()
def use_ai(monkeypatch):
    holder = {}

    def install(fake):
        holder["fake"] = fake
        monkeypatch.setattr(agent_mod, "OpenAI", lambda **kw: fake)
        return fake

    return install


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def sends(monkeypatch):
    sent = []

    async def fake_send(settings, to, body, *a, **k):
        sent.append((to, body))

    def fake_sync(settings, to, body):
        sent.append((to, body))

    monkeypatch.setattr(webhook, "send_text_message", fake_send)
    monkeypatch.setattr(webhook, "send_image_message", fake_send)
    monkeypatch.setattr(webhook, "send_video_message", fake_send)
    monkeypatch.setattr(webhook, "send_document_message", fake_send)
    monkeypatch.setattr(web_api, "send_text_message_sync", fake_sync)
    return sent


def _conv(shown=None, lang="ar"):
    c = Conversation(wa_id="t", pref_lang=lang)
    if shown:
        c.listing_match_ids = ",".join(shown)
        c.listing_offset = len(shown)
    return c


KHARJ_19_20_21 = ["BM-SHW-016", "BM-SHW-017", "BM-SHW-018"]


# ---------------------------------------------------------------------------
# Brain behaviour (plumbing around the model)
# ---------------------------------------------------------------------------
def test_choosing_showroom_21_shows_it_then_hands_over_on_yes(settings, use_ai):
    # Even if the AI jumps straight to the hand-over, the customer sees location + details first.
    fake = use_ai(FakeAI([
        {"tools": [("hand_over_to_leasing_team", {"unit_ids": ["BM-SHW-018"], "reason": "wants_to_rent",
                                                  "summary_ar": "يرغب باستئجار معرض 21 في الخرج"})]},
        {"text": "Great choice 👍"},
    ]))
    c = _conv(KHARJ_19_20_21, lang="en")
    p = run_agent(settings, [], "Showroom no.21", c)
    assert p.handover is None and c.presented_listing_id == "BM-SHW-018"
    assert "📍 Location: Al Kharj Avenue" in p.text and "Showroom No. 21" in p.text and "100 sqm" in p.text
    assert "SAR 100,000 / year" in p.text and p.text.endswith("2️⃣ Show me other options")

    calls = len(fake.calls)
    p = generate_reply(settings, [], "1", c)
    assert len(fake.calls) == calls, "a plain yes doesn't need the AI"
    assert p.escalated and p.handover["listing_ids"] == ["BM-SHW-018"] and "معرض رقم 21" in p.handover["units"][0]
    assert f"https://wa.me/{TEAM}?text=" in p.text and "BM-SHW-018" in p.text
    assert c.chosen_listing_id == "BM-SHW-018" and c.presented_listing_id is None


def test_agreeing_in_own_words_lets_the_ai_hand_over(settings, use_ai):
    use_ai(FakeAI([
        {"tools": [("hand_over_to_leasing_team", {"unit_ids": ["BM-SHW-018"], "reason": "wants_to_rent", "summary_ar": "موافق"})]},
        {"text": "أبشر"},
    ]))
    c = _conv(KHARJ_19_20_21)
    c.presented_listing_id = "BM-SHW-018"
    p = generate_reply(settings, [], "حلو المكان والسعر مناسب لي توكلنا على الله", c)
    assert p.handover and p.handover["listing_ids"] == ["BM-SHW-018"]


def test_other_options_after_seeing_a_unit(settings, use_ai):
    fake = use_ai(FakeAI([
        {"tools": [("show_units", {"unit_ids": ["BM-SHW-016"]})]},
        {"text": "هذا خيار آخر:\n[UNITS]\nيناسبك؟"},
    ]))
    c = _conv(KHARJ_19_20_21)
    c.presented_listing_id = "BM-SHW-018"
    p = generate_reply(settings, [], "2", c)
    assert fake.calls[0]["messages"][-1]["content"] == "هذه الوحدة لا تناسبني، أبغى خيارات أخرى"
    assert p.handover is None and "معرض رقم 19" in p.text and c.presented_listing_id is None


def test_question_about_the_shown_unit_goes_to_the_ai_and_yes_still_works(settings, use_ai):
    use_ai(FakeAI([{"text": "المعرض دورين: أرضي 50 وثاني 50. أحولك لفريق التأجير؟"}]))
    c = _conv(KHARJ_19_20_21)
    c.presented_listing_id = "BM-SHW-018"
    p = generate_reply(settings, [], "نعم بس كم دور؟", c)
    assert p.handover is None and "دورين" in p.text and c.presented_listing_id == "BM-SHW-018"
    assert generate_reply(settings, [], "نعم", c).handover["listing_ids"] == ["BM-SHW-018"]


@pytest.mark.parametrize("text,expected", [
    ("1", "yes"), ("١", "yes"), ("نعم", "yes"), ("نعم حولني", "yes"), ("أيوه", "yes"), ("مناسبة", "yes"), ("ok", "yes"), ("Yes please", "yes"),
    ("2", "other"), ("لا", "other"), ("خيارات أخرى", "other"), ("no", "other"),
    ("نعم بس كم السعر", None), ("معرض 20", None), ("كم المساحة؟", None), ("نعم 20", None), ("12", None), ("", None),
])
def test_answer_to_offer(text, expected):
    from app.presentation import answer_to_offer

    assert answer_to_offer(text) == expected


def test_cards_come_from_the_sheet_not_the_ai(settings, use_ai):
    use_ai(FakeAI([
        {"tools": [("show_units", {"unit_ids": ["BM-SHW-016", "bm-shw-017", "BM-NOPE-1"]})]},
        {"text": "هذي المعارض المتاحة بجوار السينما:\n[UNITS]\nأي واحد يناسبك؟"},
    ]))
    c = _conv()
    p = run_agent(settings, [], "عندكم معارض في الخرج؟", c)
    assert p.text.count("100,000 ريال سنوياً") == 2
    assert "BM-NOPE" not in p.text and "[UNITS]" not in p.text
    assert p.text.index("بجوار السينما:") < p.text.index("معرض رقم 19") < p.text.index("أي واحد يناسبك")
    assert c.listing_match_ids.split(",")[-2:] == ["BM-SHW-016", "BM-SHW-017"]
    assert p.handover is None


def test_human_request_always_hands_over_even_if_ai_forgets(settings, use_ai):
    use_ai(FakeAI([{"text": "Which unit do you mean?"}]))
    c = _conv(KHARJ_19_20_21, lang="en")
    p = run_agent(settings, [], "I want to rent connect me with a human", c)
    assert p.handover and p.handover["reason"] == "asked_for_person"
    assert f"https://wa.me/{TEAM}" in p.text


def test_ai_written_links_are_replaced_by_the_real_one(settings, use_ai):
    use_ai(FakeAI([
        {"tools": [("hand_over_to_leasing_team", {"unit_ids": [], "reason": "negotiation", "summary_ar": "يطلب خصم"})]},
        {"text": "أبشر، تواصل معهم هنا https://wa.me/966500000000"},
    ]))
    p = run_agent(settings, [], "ممكن خصم؟", _conv())
    assert "966500000000" not in p.text and f"wa.me/{TEAM}" in p.text


def test_media_tool_and_details(settings, use_ai):
    fake = use_ai(FakeAI([
        {"tools": [("get_unit_details", {"unit_id": "BM-SHW-015"}), ("send_unit_media", {"unit_id": "BM-SHW-015"})]},
        {"text": "معرض 17-18 مجهز كمقهى وجاهز للتشغيل. ما عندنا فيديو له حالياً، يقدر الفريق يرتب لك معاينة."},
    ]))
    p = run_agent(settings, [], "عطني تفاصيل معرض 17-18 وصوره", _conv())
    tool_msgs = [m for m in fake.calls[-1]["messages"] if m["role"] == "tool"]
    details = json.loads(tool_msgs[0]["content"])
    assert details["area_sqm"] == 1000 and details["negotiable"] is True
    assert json.loads(tool_msgs[1]["content"])["sent"] == "nothing"
    assert p.video_urls == [] and p.handover is None


def test_search_tool_filters_correctly(settings):
    from app.agent import ToolRunner, TurnState

    runner = ToolRunner(settings, _conv(), TurnState(lang="ar", channel="whatsapp"))
    riyadh_showrooms = runner.run("search_units", {"unit_type": "showroom", "place": "الرياض"})
    assert riyadh_showrooms["total_matches"] == 2  # Izdihar + Mursalat; Al Kharj excluded
    kharj_cheap = runner.run("search_units", {"unit_type": "showroom", "place": "Al Kharj", "max_annual_rent": 85000})
    assert {u["id"] for u in kharj_cheap["units"]} == {"BM-SHW-007", "BM-SHW-008", "BM-SHW-010", "BM-SHW-011"}
    two_bed = runner.run("search_units", {"unit_type": "apartment", "bedrooms": 2, "place": "الملز"})
    assert two_bed["total_matches"] == 5
    olaya = runner.run("search_units", {"place": "العليا"})
    assert {u["id"] for u in olaya["units"]} == {"BM-OFF-001", "BM-OFF-002"}


def test_save_customer_info_goes_to_conversation(settings, use_ai):
    use_ai(FakeAI([
        {"tools": [("save_customer_info", {"name": "Fahad", "unit_type": "office", "budget_annual_sar": 150000,
                                           "preferred_area": "العليا", "business_activity": "consulting"})]},
        {"text": "تمام يا فهد"},
    ]))
    c = _conv()
    p = run_agent(settings, [], "أنا فهد أبي مكتب في العليا بحدود 150 ألف لشركة استشارات", c)
    assert c.customer_name == "Fahad" and c.pref_unit_type == "office" and c.pref_budget == 150000
    assert "150,000" in p.profile_note and "consulting" in p.profile_note


def test_model_fallback_and_parameter_fallback(settings, use_ai):
    fake = use_ai(FakeAI([{"text": "hello"}], fail_models={settings.openai_agent_model}, fail_param=True))
    p = run_agent(settings, [], "hi there, what do you have?", _conv(lang="en"))
    assert p.text == "hello"
    used = [(c["model"], "max_tokens" in c) for c in fake.calls]
    assert used[0][0] == settings.openai_agent_model
    assert used[-1] == ("gpt-6.1-terra", True)


def test_ai_outage_falls_back_to_rule_based_assistant(settings, use_ai):
    use_ai(FakeAI([], raise_all=True))
    c = _conv()
    p = generate_reply(settings, [], "شقة في الملز", c)
    assert p.text  # the old assistant still answers


def test_prompt_contains_inventory_rules_and_context(settings):
    from app.listings import load_live_listings

    c = _conv(KHARJ_19_20_21)
    c.customer_name = "Sara"
    prompt = build_system_prompt(settings, c, "ar", "whatsapp", load_live_listings(settings))
    assert "BM-SHW-018" in prompt and "معرض رقم 21" in prompt
    assert "- BM-SHW-018: معرض رقم 21 — الخرج افنيو" in prompt  # shown units listed
    assert "Name: Sara" in prompt and "never ask them to send \"1, 2 or 3\"" in prompt
    assert "PRICING" in prompt  # the sheet's own bot rules are included
    assert settings.handover_phone in prompt


@pytest.mark.parametrize("text,expected", [
    ("I want to rent connect me with a human", True),
    ("ابي اكلم موظف", True),
    ("call me back please", True),
    ("Showroom no.21", False),
    ("ابي مكتب للادارة", False),
    ("I want to rent", False),
])
def test_human_request_detection(text, expected):
    assert asks_for_human(text) is expected


# ---------------------------------------------------------------------------
# WhatsApp end to end
# ---------------------------------------------------------------------------
def test_whatsapp_full_flow_menu_then_ai_then_handover(client, settings, use_ai, sends):
    wa = "966511110001"
    for t in ["السلام عليكم", "1", "2", "1"]:  # Arabic → renter → showrooms
        _wa_post(client, wa, t, name="Nora")
    assert "المتاح حالياً من المعارض" in sends[-1][1]
    fake = use_ai(FakeAI([
        {"tools": [("hand_over_to_leasing_team", {"unit_ids": ["BM-SHW-018"], "reason": "wants_to_rent",
                                                  "summary_ar": "نورة تبي معرض 21 بالخرج"})]},
        {"text": "تم، معرض رقم 21 👍"},
    ]))
    before = len(sends)
    _wa_post(client, wa, "ابي معرض ٢١", name="Nora")
    # The AI sees the whole conversation, including the bot's last message, and the new message once.
    msgs = fake.calls[0]["messages"]
    assert msgs[-1] == {"role": "user", "content": "ابي معرض ٢١"}
    assert msgs[-2]["role"] == "assistant" and "المتاح حالياً من المعارض" in msgs[-2]["content"]
    assert sum(1 for m in msgs if m.get("content") == "ابي معرض ٢١") == 1
    assert "- BM-SHW-007: معرض رقم 6" in msgs[0]["content"]  # the showrooms already shown are in its context
    new = sends[before:]
    customer = [b for to, b in new if to == wa]
    team = [b for to, b in new if to == TEAM]
    assert "📍 الموقع" in customer[-1] and "هل تناسبك هذه الوحدة؟" in customer[-1] and not team
    before = len(sends)
    _wa_post(client, wa, "1", name="Nora")  # yes
    customer = [b for to, b in sends[before:] if to == wa]
    team = [b for to, b in sends[before:] if to == TEAM]
    assert f"https://wa.me/{TEAM}?text=" in customer[-1]
    assert "شكراً لتواصلك معنا" in customer[-1] and customer[-1].endswith("للرجوع للقائمة الرئيسية أرسل 1")
    assert team and "Nora" in team[0] and "معرض رقم 21" in team[0] and "/crm/lead/" in team[0]
    db = SessionLocal()
    lead = db.query(Lead).filter_by(contact_key=wa).one()
    assert lead.escalated and lead.interest_listing_id == "BM-SHW-018" and "تم التحويل" in (lead.notes or "")
    db.close()


def test_whatsapp_first_question_gets_greeting_then_is_answered(client, settings, use_ai, sends):
    wa = "966511110002"
    fake = use_ai(FakeAI([
        {"tools": [("show_units", {"unit_ids": ["BM-OFF-001", "BM-OFF-002"]})]},
        {"text": "Here are our offices in Al Olaya:\n[UNITS]\nWhich one suits you?"},
    ]))
    _wa_post(client, wa, "Hi, do you have offices in Olaya?")
    assert "اختر اللغة / Choose your language" in sends[-1][1] and not fake.calls
    _wa_post(client, wa, "2")  # English
    assert fake.calls, "the remembered question is answered right after the language choice"
    assert fake.calls[0]["messages"][-1]["content"] == "Hi, do you have offices in Olaya?"
    assert "SAR 192,100" in sends[-1][1] and "Choose" not in sends[-1][1]
    db = SessionLocal()
    c = db.query(Conversation).filter_by(wa_id=wa).one()
    assert c.pref_lang == "en" and c.intake_stage == "done" and c.pref_unit_type == "office" and not c.pending_request
    db.close()


def test_chosen_language_wins_over_the_language_of_the_question(client, settings, use_ai, sends):
    wa = "966511110013"
    fake = use_ai(FakeAI([{"text": "أبشر، عندنا مكتبين في العليا"}]))
    _wa_post(client, wa, "do you have offices in Olaya?")
    _wa_post(client, wa, "1")  # Arabic
    assert "Reply language: Arabic" in fake.calls[0]["messages"][0]["content"]


def test_whatsapp_plain_greeting_still_gets_the_language_menu(client, settings, use_ai, sends):
    fake = use_ai(FakeAI([]))
    _wa_post(client, "966511110003", "السلام عليكم")
    assert "اختر اللغة" in sends[-1][1] and not fake.calls


def test_whatsapp_type_menu_with_details_goes_to_ai(client, settings, use_ai, sends):
    wa = "966511110004"
    for t in ["مرحبا", "1", "2"]:
        _wa_post(client, wa, t)
    fake = use_ai(FakeAI([{"text": "أبشر، عندنا مكتبين في العليا"}]))
    _wa_post(client, wa, "مكتب في العليا بحدود 200 ألف")
    assert fake.calls and "مكتبين في العليا" in sends[-1][1]


def test_whatsapp_tenant_describes_problem_first(client, settings, use_ai, sends):
    wa = "966511110005"
    _wa_post(client, wa, "المكيف خربان في مكتبي من أمس")
    assert "اختر اللغة" in sends[-1][1]
    _wa_post(client, wa, "1")
    assert "سجّلناه برقم #" in sends[-1][1]
    _wa_post(client, wa, "سلمان – العليا أفنيو – مكتب 13 – 0511110005")
    assert "#" in sends[-1][1] and "القسم المختص" in sends[-1][1]
    db = SessionLocal()
    req = db.query(TenantRequest).filter_by(phone=wa).one()
    assert req.category == "maintenance" and "المكيف" in req.text and "سلمان" in (req.tenant_note or "")
    db.close()


def test_whatsapp_ai_switches_to_tenant_menu(client, settings, use_ai, sends):
    wa = "966511110006"
    for t in ["hello", "2", "2", "2"]:  # English → renter → offices
        _wa_post(client, wa, t)
    use_ai(FakeAI([{"tools": [("start_tenant_services", {})]}, {"text": "Sorry to hear that!"}]))
    _wa_post(client, wa, "actually I already rent from you and the door lock is broken")
    assert "Sorry to hear that!" in sends[-1][1] and "Tenant name" in sends[-1][1] and "logged it as #" in sends[-1][1]


def test_whatsapp_returning_customer_greeting_after_a_day(client, settings, use_ai, sends):
    wa = "966511110007"
    for t in ["مرحبا", "1", "2", "2"]:
        _wa_post(client, wa, t)
    db = SessionLocal()
    for m in db.query(Message).filter_by(wa_id=wa):
        m.created_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=2)
    db.commit()
    db.close()
    fake = use_ai(FakeAI([]))
    _wa_post(client, wa, "السلام عليكم")
    assert "حياك الله من جديد" in sends[-1][1] and not fake.calls


def test_whatsapp_voice_note(client, settings, use_ai, sends, monkeypatch):
    async def fake_transcribe(settings, media_id):
        return "ابي شقة غرفتين في الملز" if media_id == "good" else None

    monkeypatch.setattr(webhook, "transcribe_voice_note", fake_transcribe)
    wa = "966511110008"
    for t in ["مرحبا", "1", "2", "3"]:
        _wa_post(client, wa, t)
    fake = use_ai(FakeAI([{"text": "أبشر، عندنا شقق غرفتين في الملز"}]))
    _voice(client, wa, "good")
    assert fake.calls[-1]["messages"][-1]["content"] == "ابي شقة غرفتين في الملز"
    assert "شقق غرفتين" in sends[-1][1]
    _voice(client, wa, "bad")
    assert "ما قدرت أسمع" in sends[-1][1]


def _voice(client, wa_id, media_id):
    import hashlib
    import hmac
    import time

    body = json.dumps({"entry": [{"changes": [{"value": {
        "contacts": [{"wa_id": wa_id, "profile": {"name": "V"}}],
        "messages": [{"from": wa_id, "id": f"wamid.{time.time_ns()}", "timestamp": str(int(time.time())),
                      "type": "audio", "audio": {"id": media_id, "mime_type": "audio/ogg"}}],
    }}]}]}).encode()
    sig = "sha256=" + hmac.new(b"app-secret", body, hashlib.sha256).hexdigest()
    return client.post("/webhook/whatsapp", content=body, headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"})


def test_whatsapp_attachment_from_renter_gets_a_reply(client, settings, use_ai, sends):
    from tests.test_crm import _wa_media

    wa = "966511110009"
    for t in ["مرحبا", "1", "2", "1"]:
        _wa_post(client, wa, t)
    _wa_media(client, wa, "pic1")
    assert "وصلني المرفق" in sends[-1][1]


# ---------------------------------------------------------------------------
# Website chat
# ---------------------------------------------------------------------------
def test_website_handover_alerts_team_and_saves_phone(client, settings, use_ai, sends):
    use_ai(FakeAI([
        {"tools": [("save_customer_info", {"name": "Omar", "phone": "0551234567"}),
                   ("hand_over_to_leasing_team", {"unit_ids": ["BM-OFF-003"], "reason": "wants_viewing",
                                                  "summary_ar": "عمر يبي يعاين مكتب 6 بالازدهار"})]},
        {"text": "أبشر يا عمر، سيتواصل معك الفريق على 0551234567"},
    ]))
    r = client.post("/api/chat", json={"session_id": "webtest12345", "message": "ابي اعاين مكتب 6 بالازدهار، رقمي 0551234567"},
                    headers={"Origin": "https://bait-alminhaj.netlify.app"})
    assert r.status_code == 200
    reply = r.json()["reply"]
    assert f"wa.me/{TEAM}" in reply
    team = [b for to, b in sends if to == TEAM]
    assert team and "عمر يبي يعاين" in team[-1] and "+966551234567" in team[-1] and "الموقع" in team[-1]
    db = SessionLocal()
    lead = db.query(Lead).filter_by(contact_key="web:webtest12345").one()
    assert lead.phone == "966551234567" and lead.interest_listing_id == "BM-OFF-003" and lead.escalated
    db.close()


def test_units_typed_by_the_ai_are_not_shown_twice(settings, use_ai):
    # What the live model did: typed the offices out AND called show_units.
    use_ai(FakeAI([
        {"tools": [("show_units", {"unit_ids": ["BM-OFF-002", "BM-OFF-001"]})]},
        {"text": "وعليكم السلام! حياك الله. لدينا مكاتب في العليا:\n\nمكتب رقم 16 - الدور الرابع  \nالعليا افنيو، العليا  \n"
                 "المساحة: 170 متر مربع  \nالإيجار السنوي 178,500 ريال، لا يشمل رسوم التأجير والخدمات. \n\n"
                 "مكتب رقم 13 - الدور الثالث  \nالعليا افنيو، العليا  \nالإيجار السنوي 192,100 ريال\n\n**أي من هذه المكاتب يناسبك؟**"},
    ]))
    p = run_agent(settings, [], "السلام عليكم، عندكم مكاتب في العليا؟", _conv())
    assert p.text.count("مكتب رقم 16") == 1 and p.text.count("مكتب رقم 13") == 1
    assert p.text.startswith("وعليكم السلام! حياك الله. لدينا مكاتب في العليا:\n\n🏢 مكتب رقم 16")
    assert p.text.endswith("*أي من هذه المكاتب يناسبك؟*") and "  \n" not in p.text


def test_tenant_typing_1_instead_of_name_is_asked_again(client, settings, use_ai, sends):
    wa = "966511110010"
    for t in ["مرحبا", "1", "1", "1", "1"]:
        _wa_post(client, wa, t)
    assert "فضلاً يرجى تزويدنا بالبيانات التالية" in sends[-1][1]
    _wa_post(client, wa, "ريم – ندى أفنيو – شقة 6")
    assert "بقي فقط" in sends[-1][1] and "رقم التواصل" in sends[-1][1] and "المبنى" not in sends[-1][1]
    _wa_post(client, wa, "نفس الرقم")
    assert "يرجى تزويدنا بطلبك" in sends[-1][1]


def test_report_a_problem_first_message_goes_to_tenant_services(client, settings, use_ai, sends):
    fake = use_ai(FakeAI([]))
    _wa_post(client, "966511110011", "ابي ابلغ عن مشكلة في الكهرباء")
    assert "اختر اللغة" in sends[-1][1]
    _wa_post(client, "966511110011", "1")
    assert "سجّلناه برقم #" in sends[-1][1] and not fake.calls


def test_any_crash_still_gets_a_reply(client, settings, monkeypatch, sends):
    def boom(*a, **k):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(webhook, "handle_intake", boom)
    _wa_post(client, "966511110012", "مرحبا")
    assert "حدث خلل بسيط" in sends[-1][1] and sends[-1][0] == "966511110012"
