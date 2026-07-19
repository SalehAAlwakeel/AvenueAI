from app.config import Settings
from app.listings import load_bot_rules

DISTRICT_REPLY_RULE = """
IMPORTANT — DISTRICT IN EVERY LISTING REPLY:
- For every property you mention, you MUST state the district (الحي) clearly.
- Arabic replies: use district_ar (e.g. "حي العليا", "حي الملز").
- English replies: use district_en (e.g. "Al Olaya district", "Al Malaz district").
- Al Kharj units: say "الخرج" / "Al Kharj" — never present them as Riyadh.
- Format each listing as: unit → building → district → area → price (with qualifier).
- Never mention a property without its district.
"""


def build_system_prompt(settings: Settings) -> str:
    try:
        bot_rules = load_bot_rules(settings)
    except Exception:
        bot_rules = (
            f"You are the WhatsApp assistant for {settings.business_name}. "
            f"Agent phone: {settings.agent_phone}. Rentals only."
        )

    return f"{bot_rules}\n{DISTRICT_REPLY_RULE}"
