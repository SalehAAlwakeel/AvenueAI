"""End-to-end tests for the shared AI hub: WhatsApp → CRM, tenants, website chat, phone, dashboard."""

import hashlib
import hmac
import io
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

import app.webhook as webhook
from app.config import get_settings
from app.database import SessionLocal
from app.main import app
from app.models import Lead, Message, Tenant, TenantRequest

AUTH = ("admin", "crm-pass")
ORIGIN = "https://bait-alminhaj.netlify.app"
LISTINGS = Path("data/BaitAlMinhaj_Vacancies_AI_READY.xlsx")


@pytest.fixture(scope="module")
def client():
    get_settings.cache_clear()
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def no_whatsapp_sends(monkeypatch):
    sent = []

    async def fake_send(settings, to, body, *a, **k):
        sent.append((to, body))

    monkeypatch.setattr(webhook, "send_text_message", fake_send)
    monkeypatch.setattr(webhook, "send_image_message", fake_send)
    monkeypatch.setattr(webhook, "send_video_message", fake_send)
    return sent


def _wa_post(client, wa_id: str, text: str, name: str = "Ali", msg_id: str | None = None):
    body = json.dumps({"entry": [{"changes": [{"value": {
        "contacts": [{"wa_id": wa_id, "profile": {"name": name}}],
        "messages": [{"from": wa_id, "id": msg_id or f"wamid.{time.time_ns()}", "timestamp": str(int(time.time())),
                      "type": "text", "text": {"body": text}}],
    }}]}]}).encode()
    sig = "sha256=" + hmac.new(b"app-secret", body, hashlib.sha256).hexdigest()
    return client.post("/webhook/whatsapp", content=body, headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"})


pytestmark = pytest.mark.skipif(not LISTINGS.exists(), reason="vacancy workbook not present")


def test_whatsapp_message_creates_lead(client, no_whatsapp_sends):
    r = _wa_post(client, "966500000001", "أبحث عن مكتب في العليا")
    assert r.status_code == 200
    assert no_whatsapp_sends, "the bot should still reply on WhatsApp"
    db = SessionLocal()
    lead = db.query(Lead).filter_by(contact_key="966500000001").one()
    assert lead.channel == "whatsapp" and lead.phone == "966500000001" and lead.name == "Ali"
    assert lead.last_question == "أبحث عن مكتب في العليا" and lead.question_count == 1
    assert lead.interest_type == "office"
    db.close()


def test_crm_requires_password(client):
    assert client.get("/crm").status_code == 401
    assert client.get("/crm", auth=("admin", "wrong")).status_code == 401
    page = client.get("/crm", auth=AUTH)
    assert page.status_code == 200 and "العملاء المحتملون" in page.text and "966500000001" in page.text


def test_lead_page_update_and_export(client):
    db = SessionLocal()
    lead = db.query(Lead).filter_by(contact_key="966500000001").one()
    db.close()
    page = client.get(f"/crm/lead/{lead.id}", auth=AUTH)
    assert "أبحث عن مكتب في العليا" in page.text  # conversation is shown
    r = client.post(f"/crm/lead/{lead.id}", auth=AUTH, data={"status": "viewing", "name": "علي", "phone": "0500000001", "notes": "معاينة الأحد"},
                    follow_redirects=False)
    assert r.status_code == 303
    db = SessionLocal()
    lead = db.get(Lead, lead.id)
    assert lead.status == "viewing" and lead.notes == "معاينة الأحد" and lead.phone == "966500000001"
    db.close()
    csv = client.get("/crm/export/leads.csv", auth=AUTH)
    assert csv.status_code == 200 and "معاينة" in csv.text
    # Cross-site form posts are blocked
    bad = client.post(f"/crm/lead/{lead.id}", auth=AUTH, data={"status": "lost"}, headers={"Origin": "https://evil.example"})
    assert bad.status_code == 403


def test_tenant_import_and_tenant_mode(client, no_whatsapp_sends):
    wb = Workbook()
    ws = wb.active
    ws.append(["الاسم", "الجوال", "المبنى", "الوحدة", "بداية العقد", "نهاية العقد", "الإيجار السنوي"])
    ws.append(["سارة أحمد", "0550000002", "العليا أفنيو", "مكتب 13", "2026-01-01", "2026-12-31", 192100])
    buf = io.BytesIO()
    wb.save(buf)
    r = client.post("/crm/tenants/import", auth=AUTH, files={"file": ("tenants.xlsx", buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}, follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/crm/tenants", auth=AUTH)
    assert "سارة أحمد" in page.text and "966550000002" in page.text

    _wa_post(client, "966550000002", "عندي تسريب مياه في المكتب", name="Sara")
    db = SessionLocal()
    req = db.query(TenantRequest).one()
    assert req.category == "maintenance" and req.status == "open"
    assert db.query(Lead).filter_by(contact_key="966550000002").count() == 0, "tenants are not sales leads"
    db.close()
    assert "سارة" in no_whatsapp_sends[-1][1]

    reqs = client.get("/crm/requests", auth=AUTH)
    assert "تسريب" in reqs.text
    r = client.post(f"/crm/request/{req.id}", auth=AUTH, data={"status": "done"}, follow_redirects=False)
    assert r.status_code == 303


def test_website_chat_and_callback(client):
    r = client.post("/api/chat", json={"session_id": "sessABCDEF123", "message": "هل يوجد معارض في الازدهار؟"}, headers={"Origin": ORIGIN})
    assert r.status_code == 200 and r.json()["reply"]
    assert r.headers.get("access-control-allow-origin") == ORIGIN
    r = client.post("/api/chat/callback", json={"session_id": "sessABCDEF123", "name": "خالد", "phone": "0551234567", "interest": "معرض 2"})
    assert r.json() == {"ok": True}
    db = SessionLocal()
    lead = db.query(Lead).filter_by(contact_key="web:sessABCDEF123").one()
    assert lead.channel == "website" and lead.phone == "966551234567" and lead.name == "خالد"
    assert "طلب اتصال" in (lead.notes or "")
    db.close()
    assert client.post("/api/chat", json={"session_id": "x", "message": "hi"}).status_code == 400
    assert client.get("/api/vacancies").json()["count"] > 0


def test_voice_tools_and_post_call(client):
    assert client.post("/api/voice/search", json={"unit_type": "office"}).status_code == 401
    r = client.post("/api/voice/search", json={"unit_type": "مكتب", "district": "العليا"}, headers={"X-Api-Key": "voice-key"})
    assert r.status_code == 200 and r.json()["count"] >= 1 and "العليا" in r.json()["result"]
    r = client.post("/api/voice/lead", json={"caller_phone": "+966 56 000 0003", "name": "Omar", "interest": "office in Olaya"},
                    headers={"X-Api-Key": "voice-key"})
    assert r.json()["ok"] is True

    event = {"type": "post_call_transcription", "data": {
        "conversation_id": "conv1",
        "conversation_initiation_client_data": {"dynamic_variables": {"system__caller_id": "+966560000004"}},
        "transcript": [{"role": "agent", "message": "مرحباً"}, {"role": "user", "message": "أبغى شقة في الملز"}],
        "analysis": {"transcript_summary": "Caller wants an apartment in Al Malaz."},
    }}
    raw = json.dumps(event).encode()
    ts = str(int(time.time()))
    sig = hmac.new(b"el-secret", f"{ts}.{raw.decode()}".encode(), hashlib.sha256).hexdigest()
    assert client.post("/api/voice/post-call", content=raw, headers={"ElevenLabs-Signature": f"t={ts},v0=bad"}).status_code == 401
    r = client.post("/api/voice/post-call", content=raw, headers={"ElevenLabs-Signature": f"t={ts},v0={sig}"})
    assert r.status_code == 200
    db = SessionLocal()
    lead = db.query(Lead).filter_by(contact_key="966560000004").one()
    assert lead.channel == "phone" and lead.last_question == "أبغى شقة في الملز" and "apartment" in lead.notes
    assert db.query(Message).filter_by(wa_id="966560000004").count() == 2
    db.close()
