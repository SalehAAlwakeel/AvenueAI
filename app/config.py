from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    whatsapp_access_token: str
    whatsapp_phone_number_id: str
    whatsapp_business_account_id: str = ""
    whatsapp_verify_token: str
    whatsapp_app_secret: str

    openai_api_key: str
    openai_model: str = "gpt-6-luna"
    openai_chat_model: str = "gpt-6-luna"
    openai_router_model: str = "gpt-6-luna"
    smart_ai_enabled: bool = True

    app_host: str = "0.0.0.0"
    app_port: int = 8000
    database_url: str = "sqlite:///./data/conversations.db"
    listings_file: str = "data/BaitAlMinhaj_Vacancies_AI_READY.xlsx"

    business_name: str = "Bait Al-Minhaj Holding Company"
    agent_phone: str = "+966562662000"
    # CEO / leasing office — shared for all "I want to rent" follow-ups.
    ceo_phone: str = "+966592662000"
    # WhatsApp number the leasing team uses. When a customer picks a unit,
    # the bot hands the chat over to this number and notifies it.
    handover_phone: str = "+966554898000"

    # --- Conversation brain (AI agent with tools) ---------------------------
    agent_enabled: bool = True
    # Main model, then fallbacks tried in order if a model is unavailable.
    openai_agent_model: str = "gpt-6.2-sol"
    openai_agent_fallbacks: str = "gpt-6.1-terra,gpt-6-luna,gpt-4o"
    # Voice notes → text
    openai_transcribe_model: str = "gpt-transcribe"
    openai_transcribe_fallbacks: str = "gpt-4o-mini-transcribe,whisper-1"
    # Used in links sent to the leasing team (CRM lead page)
    public_base_url: str = "https://bait-al-minhaj-ai.fly.dev"
    business_description: str = (
        "A Saudi national investment and real estate development company founded in 2002, "
        "based in Riyadh. We specialize in property sales, rentals, investment opportunities, "
        "and real estate project development across Riyadh and Saudi Arabia."
    )
    business_phone: str = "+966 9200 01933"
    business_website: str = "https://avenue.sa"
    escalation_keywords: str = (
        "speak to human,talk to agent,real person,manager,"
        "موظف,بشري,مدير,اتصل,تواصل مع موظف"
    )

    # Minutes without an answer after the thank-you message before the chat ends by itself.
    closing_minutes: int = 10
    # Floor plans uploaded in the CRM (on the Fly volume, next to the database)
    uploads_dir: str = "data/uploads"
    # Approved WhatsApp templates (ar + en), used when the tenant's last message is older than 24 hours.
    # {{1}} = request number. Empty = the CRM offers a ready-made message to send by hand instead.
    wa_template_responded: str = ""
    wa_template_closed: str = ""

    # --- CRM / shared-brain settings ---------------------------------------
    crm_username: str = "admin"
    crm_password: str = ""  # CRM dashboard is disabled until this is set
    # Website origins allowed to call /api/chat (comma-separated)
    allowed_origins: str = "https://avenue.sa,https://www.avenue.sa,https://bait-alminhaj.netlify.app"
    # Shared secret for ElevenLabs tool calls (sent as X-Api-Key or Bearer token)
    voice_api_key: str = ""
    # ElevenLabs post-call webhook secret (optional but recommended)
    elevenlabs_webhook_secret: str = ""

    @property
    def allowed_origin_list(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def escalation_keyword_list(self) -> list[str]:
        return [k.strip().lower() for k in self.escalation_keywords.split(",") if k.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
