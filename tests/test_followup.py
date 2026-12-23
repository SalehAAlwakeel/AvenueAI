"""Management's notes: thank-you + main menu + automatic ending, location and floor plan before the
hand-over, tenant details, and received / responded / closed times with SLA and updates to the tenant."""

import asyncio
import re
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

import app.agent as agent_mod
import app.webhook as webhook
from app.database import SessionLocal
from app.main import app
from app.models import Conversation, Lead, Message, TenantRequest
from app.request_tracking import SLA_DEFAULTS, change_status, fmt_duration, sla_of, sla_summary
from app.tenant_details import missing, parse_details
from app.timeutil import fmt_riyadh, utcnow
from tests.test_agent import TEAM, FakeAI, sends, settings, use_ai  # noqa: F401 (fixtures)
from tests.test_crm import AUTH, LISTINGS, _wa_post

pytestmark = pytest.mark.skipif(not LISTINGS.exists(), reason="vacancy workbook not present")
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
PDF = b"%PDF-1.4\n" + b"0" * 64


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _db_one(model, **by):
    db = SessionLocal()
    try:
        return db.query(model).filter_by(**by).order_by(model.id.desc()).first()
    finally:
        db.close()


def _update(model, by: dict, **values):
    db = SessionLocal()
    for item in db.query(model).filter_by(**by):
        for k, v in values.items():
            setattr(item, k, v)
    db.commit()
    db.close()


def _say(client, wa, *messages):
    for m in messages:
        assert _wa_post(client, wa, m).status_code == 200


def _report(client, wa, text="تسريب مياه في المطبخ"):
    _say(client, wa, "السلام عليكم", "1", "1", "1", f"شركة النور\nصالح أفنيو\nشقة 8\n0{wa[3:]}", text)
    return _db_one(TenantRequest, phone=wa)


# ---------------------------------------------------------------------------
# Thank-you, main menu, automatic ending
# ---------------------------------------------------------------------------
def test_tenant_flow_in_managements_order(client, settings, sends):
    wa = "966533330001"
    _say(client, wa, "السلام عليكم", "1", "1")
    assert "1️⃣ طلب صيانة" in sends[-1][1]
    _say(client, wa, "1")
    assert sends[-1][1].startswith("فضلاً يرجى تزويدنا بالبيانات التالية")
    _say(client, wa, "شركة بيت المنهاج\nالعليا أفنيو\nمكتب 16\n0551234567")
    assert "يرجى تزويدنا بطلبك" in sends[-1][1]
    _say(client, wa, "المكيف لا يبرد")
    last = sends[-1][1]
    assert "سوف يتم تحويل طلبك إلى القسم المختص للتواصل معك" in last and "وقت الاستلام" in last
    assert last.endswith("شكراً لتواصلك معنا 🌟\nللرجوع للقائمة الرئيسية أرسل 1")
    r = _db_one(TenantRequest, phone=wa)
    assert (r.req_name, r.req_building, r.req_unit, r.req_contact) == ("شركة بيت المنهاج", "العليا أفنيو", "مكتب 16", "966551234567")
    assert fmt_riyadh(r.created_at) in last
    _say(client, wa, "1")
    assert "كيف نقدر نخدمك" in sends[-1][1]  # main menu
    _say(client, wa, "1", "2")
    assert "هل الطلب لنفس البيانات" in sends[-1][1] and "شركة بيت المنهاج" in sends[-1][1]
    _say(client, wa, "2")
    assert "فضلاً يرجى تزويدنا" in sends[-1][1]


def test_chat_ends_by_itself_when_nobody_answers(client, settings, sends):
    wa = "966533330002"
    _report(client, wa)
    before = len(sends)
    assert asyncio.run(webhook.end_idle_chats(settings)) == 0, "not before the time is up"
    _update(Conversation, {"wa_id": wa}, closing_at=utcnow() - timedelta(minutes=settings.closing_minutes + 1))
    assert asyncio.run(webhook.end_idle_chats(settings)) == 1
    assert sends[before:] == [(wa, webhook.TEXT["ended"]["ar"])]
    assert asyncio.run(webhook.end_idle_chats(settings)) == 0, "only once"
    _say(client, wa, "السلام عليكم")
    assert "حياك الله من جديد" in sends[-1][1]


def test_thanks_after_the_thank_you_ends_politely(client, settings, sends):
    wa = "966533330003"
    _report(client, wa)
    _say(client, wa, "شكراً لكم")
    assert sends[-1][1].startswith("العفو")
    assert _db_one(Conversation, wa_id=wa).intake_stage == "closed"


def test_extra_detail_is_added_to_the_same_request(client, settings, sends):
    wa = "966533330004"
    r = _report(client, wa)
    _say(client, wa, "الشقة في الدور الثاني والباب الخلفي مفتوح")
    assert f"أضفنا رسالتك إلى طلبك رقم #{r.id}" in sends[-1][1]
    db = SessionLocal()
    assert db.query(TenantRequest).filter_by(phone=wa).count() == 1
    assert "الدور الثاني" in db.get(TenantRequest, r.id).text
    db.close()


def test_renter_can_ask_again_after_the_handover(client, settings, use_ai, sends):
    wa = "966533330005"
    _say(client, wa, "مرحبا", "1", "2", "2")
    use_ai(FakeAI([
        {"tools": [("present_unit", {"unit_id": "BM-OFF-002"})]}, {"text": ""},
        {"text": "نعم، المبنى في العليا."},
    ]))
    _say(client, wa, "مكتب 16")
    assert "هل تناسبك هذه الوحدة؟" in sends[-1][1]
    _say(client, wa, "نعم")
    assert _db_one(Conversation, wa_id=wa).intake_stage == "closing"
    _say(client, wa, "طيب المبنى في أي حي بالضبط؟")
    assert sends[-1][1] == "نعم، المبنى في العليا."
    assert _db_one(Conversation, wa_id=wa).intake_stage == "done"


def test_saying_i_am_a_tenant_is_not_logged_as_a_request(client, settings, sends):
    wa = "966533330006"
    _say(client, wa, "أنا مستأجر عندكم", "1")
    assert "اختر الخدمة" in sends[-1][1]
    assert _db_one(TenantRequest, phone=wa) is None


def test_problem_written_instead_of_the_details_is_kept(client, settings, sends):
    wa = "966533330007"
    _say(client, wa, "مرحبا", "1", "1", "1", "عندي تسريب مويه قوي")
    r = _db_one(TenantRequest, phone=wa)
    assert r and "تسريب" in r.text and "اسم المستأجر" in sends[-1][1]
    _say(client, wa, "خالد العتيبي، صالح افنيو، شقة 2، 0533330007")
    assert f"رقم الطلب: #{r.id}" in sends[-1][1]
    assert _db_one(TenantRequest, phone=wa).req_name == "خالد العتيبي"


def test_chat_open_in_the_old_tenant_menu_still_works(client, settings, sends):
    wa = "966533330008"
    _say(client, wa, "مرحبا")
    _update(Conversation, {"wa_id": wa}, intake_stage="tenant_issue", intake_role="tenant", pref_lang="ar", tenant_note="ريم – شقة 6")
    _say(client, wa, "الباب مكسور")
    r = _db_one(TenantRequest, phone=wa)
    assert r.category == "maintenance" and r.tenant_note == "ريم – شقة 6" and "القسم المختص" in sends[-1][1]


# ---------------------------------------------------------------------------
# Location and floor plan
# ---------------------------------------------------------------------------
def test_map_link_and_floor_plan_reach_the_customer(client, settings, use_ai, sends):
    link = "https://maps.app.goo.gl/AbCd123"
    bad = client.post("/crm/buildings/map", auth=AUTH, data={"key": "Olaya Avenue", "map_url": "https://evil.example/maps"})
    assert "لم يتم الحفظ" in bad.text and "evil.example" not in bad.text
    assert client.post("/crm/buildings/map", auth=AUTH, data={"key": "Nope", "map_url": link}).status_code == 404
    ok = client.post("/crm/buildings/map", auth=AUTH, data={"key": "Olaya Avenue", "map_url": link})
    assert link in ok.text
    r = client.post("/crm/buildings/plan", auth=AUTH, data={"key": "Olaya Avenue", "listing_id": "BM-OFF-002"},
                    files={"file": ("x.png", b"<html>not an image</html>", "image/png")})
    assert "يجب أن يكون صورة" in r.text
    client.post("/crm/buildings/plan", auth=AUTH, data={"key": "Olaya Avenue", "listing_id": "BM-OFF-002"},
                files={"file": ("مسقط مكتب 16.png", PNG, "image/png")})
    page = client.post("/crm/buildings/plan", auth=AUTH, data={"key": "Olaya Avenue", "listing_id": ""},
                       files={"file": ("building.pdf", PDF, "application/pdf")}).text
    assert "مسقط مكتب 16.png" in page and "building.pdf" in page
    assert client.get("/crm/buildings").status_code == 401

    wa = "966533330010"
    client.post("/crm/buildings/map", auth=AUTH, data={"key": "Mursalat 1 Avenue", "map_url": "https://maps.app.goo.gl/Mursalat1"})
    _say(client, wa, "مرحبا", "1", "2", "2")
    assert "📍 المرسلات 1 افنيو، المرسلات\nhttps://maps.app.goo.gl/Mursalat1" in sends[-1][1]  # with the list of units too
    assert link not in sends[-1][1]  # no Olaya unit on this first page
    use_ai(FakeAI([{"tools": [("present_unit", {"unit_id": "BM-OFF-002"})]}, {"text": "اختيار موفق"}]))
    before = len(sends)
    _say(client, wa, "أبي مكتب 16")
    plan, text = [b for to, b in sends[before:] if to == wa]
    assert "/files/" in plan  # the unit's own plan, not the building's PDF
    assert text.index(link) < text.index("المساحة: 170 م²") < text.index("المسقط الأفقي مرفق") < text.index("هل تناسبك")
    served = client.get(plan[plan.index("/files/"):])
    assert served.status_code == 200 and served.content == PNG and served.headers["content-type"] == "image/png"
    assert client.get("/files/unknown").status_code == 404

    use_ai(FakeAI([{"tools": [("present_unit", {"unit_id": "BM-OFF-001"})]}, {"text": ""}]))
    r = client.post("/api/chat", json={"session_id": "webplan00001", "message": "أبي تفاصيل مكتب 13 في العليا"}).json()
    assert "building.pdf: http" in r["reply"] and link in r["reply"]

    plan_id = re.search(r"/crm/plan/(\d+)/delete", page).group(1)
    assert client.post(f"/crm/plan/{plan_id}/delete", auth=AUTH).status_code == 200
    assert client.get(plan[plan.index("/files/"):]).status_code == 404
    for key in ("Olaya Avenue", "Mursalat 1 Avenue"):
        client.post("/crm/buildings/map", auth=AUTH, data={"key": key, "map_url": ""})


def test_website_visitor_is_asked_for_a_number_after_agreeing(client, settings, use_ai, sends):
    use_ai(FakeAI([{"tools": [("present_unit", {"unit_id": "BM-OFF-003"})]}, {"text": ""}]))
    say = lambda m: client.post("/api/chat", json={"session_id": "webagree0001", "message": m}).json()["reply"]  # noqa: E731
    assert "هل تناسبك هذه الوحدة؟" in say("أبي مكتب 6 في الازدهار")
    reply = say("1")
    assert f"wa.me/{TEAM}" in reply and "اكتب رقم جوالك" in reply and "أرسل 1" in reply
    before = len(sends)
    assert "وصلنا رقمك" in say("0551239999")
    assert any(to == TEAM and "+966551239999" in b and "مكتب رقم 6" in b for to, b in sends[before:])
    lead = _db_one(Lead, contact_key="web:webagree0001")
    assert lead.phone == "966551239999" and lead.escalated
    assert "كيف نقدر نخدمك" in say("1")


# ---------------------------------------------------------------------------
# Received / responded / closed, SLA, updates to the tenant
# ---------------------------------------------------------------------------
def test_request_is_followed_up_and_the_tenant_is_told(client, settings, sends, tracking_sends):
    wa = "966533330020"
    r = _report(client, wa)
    _update(TenantRequest, {"id": r.id}, created_at=utcnow() - timedelta(hours=2))
    page = client.post(f"/crm/request/{r.id}", auth=AUTH, data={"status": "in_progress", "notify": "1", "back": "detail",
                                                                "note": "الفني يصل الأحد 10 صباحاً"}).text
    assert "أُرسلت رسالة واتساب" in page and "2 ساعة" in page
    to, body = tracking_sends[-1]
    assert to == wa and f"تمت الاستجابة لطلبك رقم #{r.id}" in body and "الفني يصل الأحد" in body and "شكراً لتواصلك معنا" in body

    client.post(f"/crm/request/{r.id}", auth=AUTH, data={"status": "done", "notify": "1"})
    body = tracking_sends[-1][1]
    assert f"تم إنهاء طلبك رقم #{r.id}" in body and "من 1 إلى 5" in body and "شكراً" in body
    done = _db_one(TenantRequest, id=r.id)
    assert done.created_at < done.responded_at <= done.closed_at and done.notify_closed == "sent"
    assert len(tracking_sends) == 2
    client.post(f"/crm/request/{r.id}", auth=AUTH, data={"status": "done", "notify": "1"})
    assert len(tracking_sends) == 2, "a double click doesn't message the tenant twice"

    _say(client, wa, "5")
    assert "شكراً لتقييمك" in sends[-1][1] and _db_one(TenantRequest, id=r.id).rating == 5
    listing = client.get("/crm/requests", auth=AUTH).text
    assert fmt_riyadh(done.responded_at) in listing and fmt_riyadh(done.closed_at) in listing and "ضمن المهلة" in listing
    csv = client.get("/crm/export/requests.csv", auth=AUTH).text
    assert "شركة النور" in csv and fmt_riyadh(done.closed_at) in csv


def test_after_24_hours_the_team_gets_a_ready_message(client, settings, monkeypatch, tracking_sends):
    wa = "966533330021"
    r = _report(client, wa)
    _update(Message, {"wa_id": wa}, created_at=utcnow() - timedelta(hours=30))
    page = client.post(f"/crm/request/{r.id}", auth=AUTH, data={"status": "done", "notify": "1"}).text
    assert not tracking_sends and "24 ساعة" in page and f"https://wa.me/{wa}?text=" in page
    assert _db_one(TenantRequest, id=r.id).closed_at  # the time is recorded either way

    monkeypatch.setattr(settings, "wa_template_closed", "request_closed")
    client.post(f"/crm/request/{r.id}", auth=AUTH, data={"status": "in_progress"})
    client.post(f"/crm/request/{r.id}", auth=AUTH, data={"status": "done", "notify": "1"})
    assert tracking_sends[-1] == (wa, f"TEMPLATE request_closed ar ['{r.id}']")


def test_whatsapp_failure_never_loses_the_status(client, settings, monkeypatch):
    import app.request_tracking as tracking

    wa = "966533330022"
    r = _report(client, wa)

    def boom(*a):
        raise RuntimeError("network")

    monkeypatch.setattr(tracking, "send_text_message_sync", boom)
    page = client.post(f"/crm/request/{r.id}", auth=AUTH, data={"status": "in_progress", "notify": "1"}).text
    assert "تعذر إرسال" in page and f"https://wa.me/{wa}?text=" in page
    saved = _db_one(TenantRequest, id=r.id)
    assert saved.status == "in_progress" and saved.responded_at and saved.notify_responded == "failed"


def test_no_rating_question_in_the_middle_of_another_chat(client, settings, sends, tracking_sends):
    wa = "966533330023"
    r = _report(client, wa)
    _say(client, wa, "1", "2")  # main menu → looking to rent
    client.post(f"/crm/request/{r.id}", auth=AUTH, data={"status": "done", "notify": "1"})
    assert "من 1 إلى 5" not in tracking_sends[-1][1]
    _say(client, wa, "2")
    assert "المتاح حالياً من المكاتب" in sends[-1][1] and _db_one(TenantRequest, id=r.id).rating is None


def test_department_number_and_sla_targets_from_the_crm(client, settings, sends):
    form = {"maintenance_response": "2", "maintenance_closure": "24", "inquiry_response": "8", "inquiry_closure": "48"}
    bad = client.post("/crm/requests/settings", auth=AUTH, data={**form, "maintenance_response": "abc"}).text
    assert "لم يتم الحفظ" in bad
    page = client.post("/crm/requests/settings", auth=AUTH, data={**form, "department_phone": "0500009999"}).text
    assert "تم حفظ الإعدادات" in page and 'name="maintenance_response" inputmode="decimal" value="2"' in page
    wa = "966533330024"
    r = _report(client, wa, "الكهرباء مقطوعة")
    alert = [b for to, b in sends if to == "966500009999"]
    assert len(alert) == 1 and f"#{r.id}" in alert[0] and "الكهرباء مقطوعة" in alert[0] and "شقة 8" in alert[0]
    _update(TenantRequest, {"id": r.id}, created_at=utcnow() - timedelta(hours=3))
    late = client.get("/crm/requests?status=late", auth=AUTH).text
    assert f"/crm/request/{r.id}" in late and "متأخر" in late
    reset = {f"{c}_{n}": str(v) for c, pair in SLA_DEFAULTS.items() for n, v in zip(("response", "closure"), pair)}
    client.post("/crm/requests/settings", auth=AUTH, data=reset)


def test_sla_calculation():
    now = utcnow()
    make = lambda **k: TenantRequest(category="maintenance", status="open", created_at=now - timedelta(hours=10), **k)  # noqa: E731
    waiting = make()
    assert sla_of(waiting, SLA_DEFAULTS, now).response_ok is False and sla_of(waiting, SLA_DEFAULTS, now).closure_ok is None
    good = make()
    assert change_status(good, "in_progress", now - timedelta(hours=8)) == "responded"
    assert change_status(good, "done", now) == "closed"
    s = sla_of(good, SLA_DEFAULTS, now)
    assert (round(s.response_hours), round(s.closure_hours), s.response_ok, s.closure_ok) == (2, 10, True, True)
    direct = make()
    assert change_status(direct, "done", now) == "closed" and direct.responded_at == direct.closed_at == now
    # handled before times were recorded: not counted for or against
    old = TenantRequest(category="maintenance", status="done", created_at=now - timedelta(days=30))
    assert sla_of(old, SLA_DEFAULTS, now).response_ok is None and sla_of(old, SLA_DEFAULTS, now).closure_ok is None
    total = sla_summary([waiting, good, direct, old], SLA_DEFAULTS, now)
    assert total["response_pct"] == 33 and total["closure_pct"] == 100 and total["late_open"] == 1
    # undo and reopen
    assert change_status(good, "in_progress", now) is None and good.closed_at is None and good.responded_at
    assert change_status(good, "open", now) is None and good.responded_at is None
    assert [fmt_duration(h) for h in (None, 0.5, 2, 2.5, 50)] == ["-", "30 دقيقة", "2 ساعة", "2 س 30 د", "2 يوم 2 س"]


# ---------------------------------------------------------------------------
# Reading the tenant's details
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("text", [
    "شركة بيت المنهاج\nالعليا أفنيو\nمكتب 16\n0551234567",
    "شركة بيت المنهاج – العليا أفنيو – مكتب 16 – 055 123 4567",
    "اسم المستأجر: شركة بيت المنهاج\nالمبنى: العليا أفنيو\nرقم الوحدة: مكتب 16\nرقم التواصل: ٠٥٥١٢٣٤٥٦٧",
    "شركة بيت المنهاج، العليا أفنيو، مكتب ١٦، +966551234567",
])
def test_details_are_read_however_they_are_written(text):
    assert parse_details(text) == {"name": "شركة بيت المنهاج", "building": "العليا أفنيو", "unit": "مكتب 16", "contact": "966551234567"}


def test_missing_details():
    assert missing(parse_details("ريم، مبنى ندى، شقة 6")) == ["contact"]
    assert missing(parse_details("0551234567")) == ["name", "building", "unit"]


# ---------------------------------------------------------------------------
# Two customers at the same moment (used to answer one of them with an error)
# ---------------------------------------------------------------------------
def test_slow_ai_answer_does_not_block_other_customers(client, settings, monkeypatch, sends):
    slow, other = "966533330030", "966533330031"
    _say(client, slow, "مرحبا", "1", "2")
    _say(client, other, "مرحبا", "1")

    class Slow(FakeAI):
        def create(self, **kw):
            time.sleep(1.5)
            return super().create(**kw)

    monkeypatch.setattr(agent_mod, "OpenAI", lambda **kw: Slow([{"text": "رد متأخر"}]))
    make = lambda wa, text, i: {"wa_id": wa, "text": text, "wa_message_id": f"race-{i}", "customer_name": "x", "event": "text"}  # noqa: E731

    async def both():
        first = asyncio.create_task(webhook.process_incoming_message(settings, make(slow, "مكتب في العليا بحدود 200 ألف", 1)))
        await asyncio.sleep(0.4)
        start = time.monotonic()
        await webhook.process_incoming_message(settings, make(other, "1", 2))
        waited = time.monotonic() - start
        await first
        return waited

    waited = asyncio.run(both())
    assert waited < 0.8 and "اختر الخدمة" in [b for to, b in sends if to == other][-1]
    assert [b for to, b in sends if to == slow][-1] == "رد متأخر"
