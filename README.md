# Bait Al-Minhaj WhatsApp AI Agent

Automated WhatsApp customer support for **Bait Al-Minhaj Holding Company** using Meta Cloud API, FastAPI, OpenAI, and your database.

```
Customer → WhatsApp → Meta Cloud API → /webhook/whatsapp → OpenAI → reply
```

---

## Quick start

### 1. Install dependencies

```powershell
cd C:\Bait_Al-Minhaj_AI
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```

### 2. Fill in `.env`

| Variable | Where to find it |
|----------|------------------|
| `WHATSAPP_ACCESS_TOKEN` | Meta App → WhatsApp → API Setup (or System User permanent token) |
| `WHATSAPP_PHONE_NUMBER_ID` | Meta App → WhatsApp → API Setup |
| `WHATSAPP_BUSINESS_ACCOUNT_ID` | Meta App → WhatsApp → API Setup |
| `WHATSAPP_VERIFY_TOKEN` | **You create this** — any random secret string (e.g. `bait_minhaj_webhook_2026`) |
| `WHATSAPP_APP_SECRET` | Meta App Dashboard → Settings → Basic → App Secret |
| `OPENAI_API_KEY` | [platform.openai.com](https://platform.openai.com) |
| `DATABASE_URL` | Your vacant database connection string (see below) |

**PostgreSQL example:**
```
DATABASE_URL=postgresql://username:password@your-host:5432/your_database
```

On startup the app creates two tables automatically: `conversations` and `messages`.

### 3. Run the server

```powershell
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Verify: [http://localhost:8000/health](http://localhost:8000/health) → `{"status":"ok"}`

---

## Configure Webhooks (your current step)

Meta requires a **public HTTPS URL**. For local testing, use a tunnel:

```powershell
# Option A — ngrok
ngrok http 8000

# Option B — Cloudflare Tunnel
cloudflared tunnel --url http://localhost:8000
```

Copy the HTTPS URL (e.g. `https://abc123.ngrok-free.app`).

### In the Meta dashboard (screenshot step)

1. **Callback URL:** `https://YOUR-PUBLIC-URL/webhook/whatsapp`
2. **Verify token:** exact same value as `WHATSAPP_VERIFY_TOKEN` in your `.env`
3. Leave **Attach a client certificate** off (unless you have one)
4. Click **Verify and save**
5. Subscribe to the **messages** webhook field

> **Note:** While your app is unpublished, only test webhooks from the dashboard are delivered. Publish the app for production traffic.

### Test it

1. Send a WhatsApp message to your business number.
2. You should get an AI reply within a few seconds.
3. Try Arabic: "أبحث عن شقة للإيجار في الرياض"
4. Try escalation: "أريد التحدث مع موظف"

---

## Production deployment

Deploy to any HTTPS host (Railway, Fly.io, AWS, Azure, etc.):

**Start command:**
```
uvicorn app.main:app --host 0.0.0.0 --port $PORT
```

Set all `.env` variables in your hosting dashboard, then point the Meta webhook Callback URL to your production URL.

---

## API endpoints

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/webhook/whatsapp` | Meta webhook verification |
| POST | `/webhook/whatsapp` | Incoming messages |
| GET | `/health` | Uptime check |

---

## Database schema

| Table | Purpose |
|-------|---------|
| `conversations` | One row per WhatsApp user (wa_id, name, ai/human status) |
| `messages` | Full chat history (user + assistant messages, deduplicated) |

---

## Next upgrades

- Load live property listings from your database
- Admin dashboard for human agents
- Voice note transcription
- WhatsApp template messages for outbound campaigns

---

## Shared AI hub + CRM (added)

The same AI now serves WhatsApp, the website chat and phone calls, and saves every client into a built-in CRM.

| Path | What it does |
|------|--------------|
| `/crm` | CRM dashboard (login: `CRM_USERNAME` / `CRM_PASSWORD`): leads from every channel, conversations, status & notes, CSV export |
| `/crm/tenants` | Tenants: add, edit, import from Excel. Tenants who message on WhatsApp get tenant-mode answers |
| `/crm/requests` | Requests the AI logged from tenants (maintenance, payments, contract…) |
| `POST /api/chat` | Website chat (CORS: `ALLOWED_ORIGINS`) |
| `POST /api/chat/callback` | Website "call me back" form → lead with phone number |
| `GET /api/vacancies` | Live vacancy list from the Excel file |
| `POST /api/voice/search`, `POST /api/voice/lead` | ElevenLabs agent tools (header `X-Api-Key: VOICE_API_KEY`) |
| `POST /api/voice/post-call` | ElevenLabs post-call webhook (HMAC with `ELEVENLABS_WEBHOOK_SECRET`) |

New settings: `CRM_USERNAME`, `CRM_PASSWORD`, `ALLOWED_ORIGINS`, `VOICE_API_KEY`, `ELEVENLABS_WEBHOOK_SECRET`.
On Fly.io: `fly secrets set CRM_PASSWORD=... VOICE_API_KEY=... ELEVENLABS_WEBHOOK_SECRET=...` then `fly deploy`.

## The conversation brain (AI agent)

`app/agent.py` answers renters on WhatsApp and the website. The AI model (default `gpt-6.2-sol`,
falling back to `gpt-6.1-terra`, `gpt-6-luna`, then `gpt-4o`) understands the customer and uses tools;
the code does what must never be wrong:

* **Unit cards and prices** come from the vacancy sheet (`show_units`), never typed by the AI.
* **Hand-over** (`hand_over_to_leasing_team`): the customer gets a WhatsApp link to the leasing team
  (`HANDOVER_PHONE`, +966 55 489 8000) and the team gets an alert with the unit, the AI's summary and
  a link to the CRM record. Asking for a person always hands over, even if the AI forgets.
* **Tenants** who reach the assistant are switched to the tenant menu (`start_tenant_services`).
* **Voice notes** are transcribed and answered like text.
* If OpenAI is unreachable, the older rule-based assistant answers instead.

The menu (language → tenant/renter → type) is still shown for greetings; a customer who writes a real
question is answered directly instead of being sent back to the menu.

Tests: `pytest` (the AI is replaced by a scripted stand-in in `tests/test_agent.py`).
