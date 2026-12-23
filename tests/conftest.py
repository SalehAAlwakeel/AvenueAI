import os
import tempfile

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ.setdefault("WHATSAPP_ACCESS_TOKEN", "test")
os.environ.setdefault("WHATSAPP_PHONE_NUMBER_ID", "test")
os.environ.setdefault("WHATSAPP_VERIFY_TOKEN", "verify-me")
os.environ.setdefault("WHATSAPP_APP_SECRET", "app-secret")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ.setdefault("SMART_AI_ENABLED", "false")
os.environ.setdefault("AGENT_ENABLED", "false")
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_db.name}")
os.environ.setdefault("CRM_PASSWORD", "crm-pass")
os.environ.setdefault("VOICE_API_KEY", "voice-key")
os.environ.setdefault("ELEVENLABS_WEBHOOK_SECRET", "el-secret")
os.environ.setdefault("UPLOADS_DIR", tempfile.mkdtemp())

import pytest  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _database():
    from app.database import init_db

    init_db()


@pytest.fixture(autouse=True)
def tracking_sends(monkeypatch):
    """Updates to tenants go through here; never the real WhatsApp."""
    import app.request_tracking as tracking

    sent = []
    monkeypatch.setattr(tracking, "send_text_message_sync", lambda settings, to, body: sent.append((to, body)))
    monkeypatch.setattr(tracking, "send_template_message_sync",
                        lambda settings, to, name, lang, params: sent.append((to, f"TEMPLATE {name} {lang} {params}")))
    return sent
