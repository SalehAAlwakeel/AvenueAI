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
