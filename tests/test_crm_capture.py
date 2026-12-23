"""Everything customers send must show up in the CRM:
tenant problems/inquiries → طلبات المستأجرين, renter questions → أسئلة العملاء + العملاء المحتملون."""

import pytest
from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.models import Lead, Tenant
from tests.test_agent import FakeAI, _voice, sends, settings, use_ai  # noqa: F401 (fixtures)
from tests.test_crm import AUTH, _wa_post


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _page(client, path):
    r = client.get(path, auth=AUTH)
    assert r.status_code == 200
    return r.text


# ---------------------------------------------------------------------------
# Tenants → طلبات المستأجرين
# ---------------------------------------------------------------------------
def test_unregistered_tenant_report_via_menu_shows_in_crm(client, settings, sends):
    wa = "966522220001"
    for t in ["السلام عليكم", "1", "1", "1", "منيرة سعد – صالح أفنيو – شقة 8 – 0522220001", "تسريب مياه في المطبخ"]:
        _wa_post(client, wa, t)
    assert "سوف يتم تحويل طلبك إلى القسم المختص" in sends[-1][1]
    page = _page(client, "/crm/requests")
    assert "تسريب مياه في المطبخ" in page and "منيرة سعد" in page and "صالح أفنيو · شقة 8" in page and "عطل / صيانة" in page


def test_registered_tenant_inquiry_shows_on_requests_and_tenant_page(client, settings, sends):
    wa = "966522220002"
    db = SessionLocal()
    t = Tenant(name="شركة الرواد", phone=wa, building="العليا أفنيو", unit="مكتب 13")
    db.add(t)
    db.commit()
    tid = t.id
    db.close()
    for m in ["مرحبا", "1", "1", "2", "1", "متى موعد تجديد العقد؟"]:
        _wa_post(client, wa, m)
    assert "رقم الطلب: #" in sends[-1][1]
    assert "متى موعد تجديد العقد؟" in _page(client, "/crm/requests")
    assert "متى موعد تجديد العقد؟" in _page(client, f"/crm/tenant/{tid}")


def test_tenant_problem_in_first_message_is_saved_even_without_name(client, settings, sends):
    wa = "966522220003"
    _wa_post(client, wa, "الكهرباء مقطوعة في معرضي")
    _wa_post(client, wa, "1")  # Arabic
    assert "سجّلناه برقم #" in sends[-1][1]
    page = _page(client, "/crm/requests")
    assert "الكهرباء مقطوعة في معرضي" in page  # saved before they send their details
    _wa_post(client, wa, "عبدالله – عزيزه أفنيو – معرض 4 – 0522220003")
    assert "سوف يتم تحويل طلبك إلى القسم المختص" in sends[-1][1]  # not asked for the problem again
    assert "عزيزه أفنيو · معرض 4" in _page(client, "/crm/requests")


def test_tenant_free_text_at_tenant_menu_is_saved(client, settings, sends):
    wa = "966522220004"
    for m in ["hello", "2", "1"]:
        _wa_post(client, wa, m)
    _wa_post(client, wa, "The office door lock is broken")
    assert "logged it as #" in sends[-1][1] and "Tenant name" in sends[-1][1]
    assert "The office door lock is broken" in _page(client, "/crm/requests")


def test_website_tenant_problem_is_saved(client, settings, use_ai, sends):
    use_ai(FakeAI([{"tools": [("start_tenant_services", {})]}, {"text": "نأسف لذلك!"}]))
    r = client.post("/api/chat", json={"session_id": "webtenant001", "message": "أنا مستأجر عندكم والمكيف خربان، جوالي 0551112233"})
    assert r.status_code == 200 and "سجّلناه برقم #" in r.json()["reply"]
    page = _page(client, "/crm/requests")
    assert "والمكيف خربان" in page and "966551112233" in page
    r = client.post("/api/chat", json={"session_id": "webtenant001", "message": "شركة النور\nالعليا أفنيو\nمكتب 7\n0551112233"})
    assert "سوف يتم تحويل طلبك إلى القسم المختص" in r.json()["reply"]
    assert "شركة النور" in _page(client, "/crm/requests")


# ---------------------------------------------------------------------------
# Renters → أسئلة العملاء + العملاء المحتملون
# ---------------------------------------------------------------------------
def test_renter_questions_on_whatsapp_show_in_crm(client, settings, use_ai, sends):
    wa = "966522220010"
    use_ai(FakeAI([
        {"text": "أبشر، عندنا مكتبين في العليا"},
        {"text": "السعر 178,500 ريال سنوياً"},
    ]))
    _wa_post(client, wa, "السلام عليكم", name="Majed")
    _wa_post(client, wa, "1", name="Majed")
    _wa_post(client, wa, "2", name="Majed")  # renter
    _wa_post(client, wa, "عندكم مكاتب في العليا؟", name="Majed")
    _wa_post(client, wa, "كم سعر مكتب 16؟", name="Majed")
    questions = _page(client, "/crm/questions")
    assert "عندكم مكاتب في العليا؟" in questions and "كم سعر مكتب 16؟" in questions and "Majed" in questions
    db = SessionLocal()
    lead = db.query(Lead).filter_by(contact_key=wa).one()
    lead_id, last = lead.id, lead.last_question
    db.close()
    assert last == "كم سعر مكتب 16؟"
    assert "كم سعر مكتب 16؟" in _page(client, "/crm")  # leads list shows the latest question
    conv = _page(client, f"/crm/lead/{lead_id}")
    assert "عندكم مكاتب في العليا؟" in conv and "السعر 178,500" in conv  # whole conversation, both sides


def test_menu_taps_and_greetings_are_not_listed_as_questions(client, settings, sends):
    import re

    questions = _page(client, "/crm/questions")
    cells = re.findall(r'<td style="white-space:pre-wrap">(.*?)</td>', questions, re.S)
    assert cells and all(c.strip() not in {"1", "2", "3", "0", "السلام عليكم", "مرحبا", "hello"} for c in cells)


def test_first_message_question_is_recorded(client, settings, use_ai, sends):
    wa = "966522220011"
    use_ai(FakeAI([{"text": "Yes, we have 2-bedroom apartments in Al Malaz."}]))
    _wa_post(client, wa, "Do you have 2 bedroom apartments in Malaz?")
    _wa_post(client, wa, "2")
    assert "Do you have 2 bedroom apartments in Malaz?" in _page(client, "/crm/questions")
    db = SessionLocal()
    assert db.query(Lead).filter_by(contact_key=wa).one().last_question == "Do you have 2 bedroom apartments in Malaz?"
    db.close()


def test_voice_note_question_is_recorded(client, settings, use_ai, sends, monkeypatch):
    import app.webhook as webhook

    async def fake_transcribe(settings, media_id):
        return "ابي معرض في الخرج"

    monkeypatch.setattr(webhook, "transcribe_voice_note", fake_transcribe)
    wa = "966522220012"
    for t in ["مرحبا", "1", "2"]:
        _wa_post(client, wa, t)
    use_ai(FakeAI([{"text": "أبشر"}]))
    _voice(client, wa, "v1")
    assert "🎤 ابي معرض في الخرج" in _page(client, "/crm/questions")


def test_website_question_is_recorded(client, settings, use_ai, sends):
    use_ai(FakeAI([{"text": "Yes — two offices in Al Olaya."}]))
    r = client.post("/api/chat", json={"session_id": "webrenter001", "name": "Lina", "message": "Any offices in Olaya under 200k?"})
    assert r.status_code == 200
    questions = _page(client, "/crm/questions?channel=website")
    assert "Any offices in Olaya under 200k?" in questions and "Lina" in questions


def test_questions_page_search(client, settings, sends):
    page = _page(client, "/crm/questions?q=" + "الخرج")
    assert "ابي معرض في الخرج" in page and "Any offices in Olaya" not in page
