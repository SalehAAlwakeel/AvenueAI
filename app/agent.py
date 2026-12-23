"""The leasing assistant's brain (WhatsApp + website chat).

The AI model understands the customer and decides what to do; the code does the
things that must never be wrong:
  * unit cards, prices and terms are rendered from the vacancy sheet, never typed by the AI
  * the hand-over link and the alert to the leasing team are added by the code
  * if the customer clearly asks for a person, the chat is handed over even if the AI forgot

Tools the AI can use:
  show_units                 put unit cards (exact data) in the reply
  search_units               filter the vacancy list (type / area / budget / size / bedrooms)
  get_unit_details           everything we know about one unit
  present_unit               one chosen unit: Google Maps location, details, floor plan, "does it suit you?"
  send_unit_media            send the unit's video / photos / floor plan if we have any
  hand_over_to_leasing_team  pass the customer to the leasing team (+966 55 489 8000)
  save_customer_info         store what we learnt about the customer in the CRM
  start_tenant_services      the person is an existing tenant → tenant menu (issues / inquiries)

If the AI is unreachable, the older rule-based assistant answers instead.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field

from openai import OpenAI

from app.config import Settings
from app.handover import HANDOVER_BLOCK, handover_link
from app.i18n import detect_lang, is_lang_ambiguous, unit_label_en
from app.listings import load_bot_rules, load_live_listings
from app.models import Conversation, Message
from app.presentation import locations_block, present_unit
from app.property_info import PropertyInfo, building_key, load_property_info, plan_attachments
from app.reply_layer import ReplyPayload, format_unit_card

logger = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 6
TURN_TIME_LIMIT = 45  # seconds
MAX_CARDS_PER_REPLY = 5
HISTORY_MESSAGES = 24
UNITS_PLACEHOLDER = "[UNITS]"

TYPE_ALIASES = {
    "showroom": "showroom", "shop": "showroom", "retail": "showroom",
    "office": "office",
    "apartment": "apartment", "flat": "apartment", "residential": "apartment",
}

# A person is explicitly asked for → always hand over, even if the AI forgot.
HUMAN_REQUEST_PATTERNS = [
    r"\bhuman\b", r"\breal person\b", r"\b(an?|the|your|sales|leasing)\s+agent\b", r"\brepresentative\b",
    r"\bcustomer service\b", r"\bsomeone (from|on) (your|the) team\b", r"\btalk to (someone|somebody|a person)\b",
    r"\bcall me (back|now|asap|please)\b", r"\b(please|can you|could you|can someone) call me\b", r"\bspeak (to|with) (someone|somebody|a person|your team|the team|a manager|the manager)\b",
    r"موظف", r"بشري", r"شخص حقيقي", r"احد من الفريق", r"أحد من الفريق", r"خدمة العملاء",
    r"كلمني", r"كلموني", r"اتصلوا علي", r"اتصل علي", r"اتصلو علي", r"ابي اكلم", r"أبي أكلم", r"ابغى اكلم", r"أبغى أكلم",
    r"ابي احد", r"أبي أحد", r"ابغى احد", r"أبغى أحد", r"مسؤول المبيعات", r"فريق التأجير", r"فريق التاجير",
]
_HUMAN_RE = re.compile("|".join(HUMAN_REQUEST_PATTERNS), re.IGNORECASE)


def asks_for_human(text: str) -> bool:
    return bool(_HUMAN_RE.search(text or ""))


# ---------------------------------------------------------------------------
# Turn state
# ---------------------------------------------------------------------------
@dataclass
class TurnState:
    lang: str
    channel: str  # whatsapp | website
    cards: list[dict] = field(default_factory=list)
    video_urls: list[str] = field(default_factory=list)
    image_urls: list[str] = field(default_factory=list)
    attachments: list[dict] = field(default_factory=list)  # floor plans
    presented: dict | None = None  # the one unit shown with location + details this turn
    handover: dict | None = None
    tenant_switch: bool = False
    profile_note: str | None = None
    tools_used: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Inventory helpers
# ---------------------------------------------------------------------------
def _num(value) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value) -> int | None:
    number = _num(value)
    return int(number) if number is not None else None


def _city(row: dict) -> str:
    return "Al Kharj (~80 km from Riyadh)" if "kharj" in str(row.get("district_en") or "").lower() else "Riyadh"


def _inventory_line(row: dict, info: PropertyInfo | None = None) -> str:
    parts = [
        str(row.get("id")),
        str(row.get("type")),
        f"{row.get('unit_ar')}",
        f"{row.get('building_ar')} / {row.get('building_en')}",
        f"district {row.get('district_ar')} / {row.get('district_en')}, {_city(row)}",
    ]
    area = _int(row.get("area_sqm"))
    if area:
        parts.append(f"{area} sqm")
    if row.get("bedrooms") is not None:
        parts.append(f"{_int(row.get('bedrooms'))} bedrooms")
    if row.get("bathrooms") is not None:
        parts.append(f"{_int(row.get('bathrooms'))} bathrooms")
    rent = _int(row.get("rent_annual"))
    parts.append(f"annual rent {rent:,} SAR" if rent else "rent: ask team")
    if row.get("rent_2_payments"):
        parts.append(f"2-payment price {_int(row.get('rent_2_payments')):,} SAR")
    parts.append(f"price_model {row.get('price_model')}")
    if row.get("payment_schedule"):
        parts.append(f"payments: {row.get('payment_schedule')}")
    if str(row.get("negotiable") or "").lower() == "yes":
        parts.append("negotiable")
    if row.get("fit_out"):
        parts.append(f"fit-out: {row.get('fit_out')}")
    if row.get("description_ar"):
        parts.append(f"notes: {row.get('description_ar')}")
    media = []
    if row.get("video_urls"):
        media.append("video")
    if row.get("image_urls"):
        media.append("photos")
    if info and info.plans_for(row):
        media.append("floor plan")
    parts.append("media: " + ("/".join(media) if media else "none"))
    return " | ".join(parts)


def _unit_public(row: dict) -> dict:
    return {
        "id": row.get("id"),
        "type": row.get("type"),
        "unit": row.get("unit_ar"),
        "building": row.get("building_ar"),
        "building_en": row.get("building_en"),
        "district": row.get("district_ar"),
        "district_en": row.get("district_en"),
        "city": _city(row),
        "area_sqm": _int(row.get("area_sqm")),
        "bedrooms": _int(row.get("bedrooms")),
        "bathrooms": _int(row.get("bathrooms")),
        "annual_rent_sar": _int(row.get("rent_annual")),
        "two_payment_price_sar": _int(row.get("rent_2_payments")),
        "service_fee_sar": _int(row.get("service_fee")),
        "price_model": row.get("price_model"),
        "price_note": row.get("price_note"),
        "payment_schedule": row.get("payment_schedule"),
        "negotiable": str(row.get("negotiable") or "").lower() == "yes",
        "fit_out": row.get("fit_out"),
        "notes": row.get("description_ar"),
        "has_video": bool(row.get("video_urls")),
        "has_photos": bool(row.get("image_urls")),
    }


def _matches_place(row: dict, place: str) -> bool:
    place_l = place.lower().strip()
    if not place_l:
        return True
    haystack = " ".join(
        str(row.get(k) or "") for k in ("building_ar", "building_en", "district_ar", "district_en", "city")
    ).lower()
    haystack = haystack.replace("أ", "ا").replace("إ", "ا")
    place_l = place_l.replace("أ", "ا").replace("إ", "ا")
    if place_l in {"riyadh", "الرياض", "رياض"}:
        return "kharj" not in haystack
    tokens = [t for t in re.split(r"[\s,،]+", place_l) if t and t not in {"al", "ال", "حي", "district", "avenue", "افنيو", "مبنى", "building"}]
    return any(t in haystack or t.removeprefix("ال") in haystack for t in tokens) if tokens else True


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "show_units",
            "description": (
                "Put unit cards in your reply. The system renders each card from the vacancy sheet "
                "(unit, building, district, area/bedrooms, exact price and its terms). Use this whenever you "
                "present specific units — never type prices yourself. Max 3 per reply unless the customer asks for more."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "unit_ids": {"type": "array", "items": {"type": "string"}, "description": "Unit ids, e.g. BM-SHW-018"},
                },
                "required": ["unit_ids"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_units",
            "description": "Filter available units. Returns matching units (data only; call show_units to display them).",
            "parameters": {
                "type": "object",
                "properties": {
                    "unit_type": {"type": "string", "enum": ["showroom", "office", "apartment"]},
                    "place": {"type": "string", "description": "District, building or city in any language, e.g. 'العليا', 'Al Kharj', 'Riyadh'"},
                    "max_annual_rent": {"type": "number"},
                    "min_area_sqm": {"type": "number"},
                    "max_area_sqm": {"type": "number"},
                    "bedrooms": {"type": "integer"},
                    "sort": {"type": "string", "enum": ["cheapest", "most_expensive", "largest", "smallest"]},
                    "limit": {"type": "integer", "description": "Default 10"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_unit_details",
            "description": "Everything known about one unit (all columns of the vacancy sheet).",
            "parameters": {
                "type": "object",
                "properties": {"unit_id": {"type": "string"}},
                "required": ["unit_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "present_unit",
            "description": (
                "The customer picked, or asks to know more about, ONE specific unit. The system sends the building's "
                "Google Maps location, then all the unit's details and its floor plan if we have one, then asks "
                "'Does this unit suit you? 1 yes, connect me / 2 other options'. Always do this before handing over "
                "someone who wants to rent a unit."
            ),
            "parameters": {
                "type": "object",
                "properties": {"unit_id": {"type": "string"}},
                "required": ["unit_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_unit_media",
            "description": "Send the unit's video, photos and floor plan (المسقط) to the customer, if any exist. Returns what was sent.",
            "parameters": {
                "type": "object",
                "properties": {"unit_id": {"type": "string"}},
                "required": ["unit_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "hand_over_to_leasing_team",
            "description": (
                "Hand the customer over to the human leasing team. The system then appends a message with a "
                "WhatsApp link to the team, thanks the customer, and alerts the team with your summary. Use when the "
                "customer has seen a unit's location and details (present_unit) and agrees, or wants a viewing / asks "
                "for a person / negotiates / asks something only the team can answer. Do NOT write the link or phone "
                "number yourself."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "unit_ids": {"type": "array", "items": {"type": "string"}, "description": "Units they want (can be empty)"},
                    "reason": {
                        "type": "string",
                        "enum": ["wants_to_rent", "wants_viewing", "asked_for_person", "negotiation",
                                 "question_for_team", "special_request", "complaint"],
                    },
                    "summary_ar": {"type": "string", "description": "1-2 lines in Arabic for the team: who the customer is and what they want"},
                },
                "required": ["unit_ids", "reason", "summary_ar"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_customer_info",
            "description": "Save what you learnt about the customer for the CRM (call it when they tell you their needs, name or phone).",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "phone": {"type": "string"},
                    "unit_type": {"type": "string", "enum": ["showroom", "office", "apartment"]},
                    "preferred_area": {"type": "string"},
                    "budget_annual_sar": {"type": "number"},
                    "size_sqm": {"type": "number"},
                    "bedrooms": {"type": "integer"},
                    "business_activity": {"type": "string", "description": "e.g. cafe, clinic, salon, car service"},
                    "notes": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "start_tenant_services",
            "description": (
                "The person is an EXISTING Bait Al-Minhaj tenant with a maintenance problem, contract, payment or "
                "other tenant matter. The system switches them to the tenant service menu (report an issue / inquiry)."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


class ToolRunner:
    def __init__(self, settings: Settings, conversation: Conversation, state: TurnState):
        self.settings = settings
        self.conversation = conversation
        self.state = state
        self.listings = load_live_listings(settings)
        self.info = load_property_info()
        self.seen_before = conversation.presented_listing_id  # unit already presented in an earlier message
        self.by_id = {str(r.get("id")).upper(): r for r in self.listings}

    def _row(self, unit_id) -> dict | None:
        return self.by_id.get(str(unit_id or "").strip().upper())

    def run(self, name: str, args: dict) -> dict:
        self.state.tools_used.append(name)
        handler = getattr(self, f"tool_{name}", None)
        if handler is None:
            return {"error": f"unknown tool {name}"}
        try:
            return handler(**(args or {}))
        except TypeError as exc:
            return {"error": f"bad arguments: {exc}"}

    # -- tools ---------------------------------------------------------------
    def tool_show_units(self, unit_ids: list | None = None, **_) -> dict:
        shown, missing = [], []
        for unit_id in unit_ids or []:
            row = self._row(unit_id)
            if row is None:
                missing.append(unit_id)
            elif row not in self.state.cards and len(self.state.cards) < MAX_CARDS_PER_REPLY:
                self.state.cards.append(row)
                shown.append(row["id"])
        result = {"will_show": shown}
        if missing:
            result["not_found"] = missing
        result["note"] = f"Cards appear where you write {UNITS_PLACEHOLDER}, otherwise right after your text."
        return result

    def tool_search_units(self, unit_type=None, place=None, max_annual_rent=None, min_area_sqm=None,
                          max_area_sqm=None, bedrooms=None, sort=None, limit=10, **_) -> dict:
        rows = list(self.listings)
        if unit_type:
            wanted = TYPE_ALIASES.get(str(unit_type).lower(), str(unit_type).lower())
            rows = [r for r in rows if r.get("type") == wanted]
        if place:
            rows = [r for r in rows if _matches_place(r, str(place))]
        if max_annual_rent:
            rows = [r for r in rows if (_num(r.get("rent_annual")) or 0) <= float(max_annual_rent)]
        if min_area_sqm:
            rows = [r for r in rows if (_num(r.get("area_sqm")) or 0) >= float(min_area_sqm)]
        if max_area_sqm:
            rows = [r for r in rows if _num(r.get("area_sqm")) is not None and _num(r.get("area_sqm")) <= float(max_area_sqm)]
        if bedrooms:
            rows = [r for r in rows if _int(r.get("bedrooms")) == int(bedrooms)]
        key = {
            "cheapest": lambda r: _num(r.get("rent_annual")) or 0,
            "most_expensive": lambda r: -(_num(r.get("rent_annual")) or 0),
            "largest": lambda r: -(_num(r.get("area_sqm")) or 0),
            "smallest": lambda r: _num(r.get("area_sqm")) or 0,
        }.get(sort or "cheapest")
        rows.sort(key=key)
        limit = max(1, min(int(limit or 10), 40))
        return {"total_matches": len(rows), "units": [_unit_public(r) for r in rows[:limit]]}

    def tool_get_unit_details(self, unit_id=None, **_) -> dict:
        row = self._row(unit_id)
        if row is None:
            return {"error": f"No available unit with id {unit_id}. It may be rented or not exist."}
        details = _unit_public(row)
        details["building_manager_phone_on_file"] = bool(row.get("building_manager_phone"))
        details["last_updated"] = str(row.get("updated_at") or "")
        details["google_maps"] = self.info.map_url(row) or "not on file"
        details["has_floor_plan"] = bool(self.info.plans_for(row))
        return details

    def tool_present_unit(self, unit_id=None, **_) -> dict:
        row = self._row(unit_id)
        if row is None:
            return {"error": f"No available unit with id {unit_id}. It may be rented or not exist."}
        self.state.presented = row
        return {
            "will_show": ["Google Maps location" if self.info.map_url(row) else "building and district",
                          "all unit details with the exact price"]
            + (["floor plan"] if self.info.plans_for(row) else []) + ["the question: does this unit suit you? 1 yes / 2 other"],
            "note": "Write at most one short line before it (or answer what they asked). Don't repeat the details, "
                    "don't ask another question.",
        }

    def tool_send_unit_media(self, unit_id=None, **_) -> dict:
        row = self._row(unit_id)
        if row is None:
            return {"error": f"No available unit with id {unit_id}"}
        videos = _split_urls(row.get("video_urls"))
        images = _split_urls(row.get("image_urls"))
        self.state.video_urls.extend(v for v in videos if v not in self.state.video_urls)
        self.state.image_urls.extend(i for i in images if i not in self.state.image_urls)
        plans = [a for a in plan_attachments(self.settings, self.info.plans_for(row)) if a not in self.state.attachments]
        self.state.attachments.extend(plans)
        if not videos and not images and not plans:
            return {"sent": "nothing", "note": "No video, photos or floor plan for this unit yet. The leasing team can send them or arrange a viewing."}
        return {"sent": {"videos": len(videos), "photos": len(images), "floor_plans": len(plans)}}

    def tool_hand_over_to_leasing_team(self, unit_ids=None, reason="wants_to_rent", summary_ar="", **_) -> dict:
        rows = [r for r in (self._row(u) for u in unit_ids or []) if r is not None]
        if reason == "wants_to_rent" and len(rows) == 1 and str(rows[0]["id"]) != self.seen_before:
            # They haven't seen this unit's location and details yet: show those first, hand over once they agree.
            result = self.tool_present_unit(rows[0]["id"])
            return {"handed_over": False, "instead": "The customer sees the unit's location and details first and confirms with 1.", **result}
        self.state.presented = None
        self.state.handover = {
            "listing_ids": [str(r["id"]) for r in rows],
            "units": [format_unit_card(r, "ar") for r in rows],
            "reason": reason,
            "summary": (summary_ar or "").strip()[:500],
        }
        if rows:
            self.conversation.chosen_listing_id = str(rows[0]["id"])
            self.conversation.pref_unit_type = rows[0].get("type") or self.conversation.pref_unit_type
            self.conversation.pref_district_en = rows[0].get("district_en") or self.conversation.pref_district_en
        return {
            "done": True,
            "note": "The system appends the hand-over message with the WhatsApp link and a thank-you, and alerts the team. "
                    "Write only a short warm confirmation (mention the unit if any). No link, no phone number.",
        }

    def tool_save_customer_info(self, name=None, phone=None, unit_type=None, preferred_area=None,
                                budget_annual_sar=None, size_sqm=None, bedrooms=None,
                                business_activity=None, notes=None, **_) -> dict:
        c = self.conversation
        if name and not c.customer_name:
            c.customer_name = str(name)[:255]
        if unit_type in {"showroom", "office", "apartment"}:
            c.pref_unit_type = unit_type
        if budget_annual_sar:
            c.pref_budget = float(budget_annual_sar)
        if size_sqm:
            c.pref_area_sqm = float(size_sqm)
        if bedrooms:
            c.pref_bedrooms = float(bedrooms)
        bits = []
        if name:
            bits.append(f"الاسم: {name}")
        if phone:
            bits.append(f"الجوال: {phone}")
            c.contact_phone = re.sub(r"[^\d+]", "", str(phone))[:32]
        if unit_type:
            bits.append(f"النوع: {unit_type}")
        if preferred_area:
            bits.append(f"الموقع: {preferred_area}")
        if budget_annual_sar:
            bits.append(f"الميزانية: {int(float(budget_annual_sar)):,} ريال سنوياً")
        if size_sqm:
            bits.append(f"المساحة: {int(float(size_sqm))} م²")
        if bedrooms:
            bits.append(f"الغرف: {bedrooms}")
        if business_activity:
            bits.append(f"النشاط: {business_activity}")
        if notes:
            bits.append(str(notes)[:300])
        self.state.profile_note = " · ".join(bits) or None
        return {"saved": True}

    def tool_start_tenant_services(self, **_) -> dict:
        self.state.tenant_switch = True
        return {"done": True, "note": "The tenant menu will be sent. Write at most one short sentence before it."}


def _split_urls(raw) -> list[str]:
    if raw is None:
        return []
    text = str(raw).strip()
    if not text or text.lower() == "nan":
        return []
    return [u.strip() for u in re.split(r"[,\s]+", text) if u.strip().startswith("http")]


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------
def _shown_units(conversation: Conversation, by_id: dict) -> list[dict]:
    ids = [i for i in (conversation.listing_match_ids or "").split(",") if i]
    offset = conversation.listing_offset or 0
    if offset and offset < len(ids):
        ids = ids[:offset]
    return [by_id[i.upper()] for i in ids if i.upper() in by_id]


def build_system_prompt(settings: Settings, conversation: Conversation, lang: str, channel: str,
                        listings: list[dict]) -> str:
    try:
        sheet_rules = load_bot_rules(settings)
        sheet_rules = sheet_rules.split("9. CURRENT INVENTORY")[0].strip()
        sheet_rules = re.sub(r"\+?966\s?5\d{8}", "the leasing team (use hand_over_to_leasing_team)", sheet_rules)
    except Exception:
        sheet_rules = ""

    by_id = {str(r.get("id")).upper(): r for r in listings}
    shown = _shown_units(conversation, by_id)
    shown_lines = "\n".join(f"- {r['id']}: {r.get('unit_ar')} — {r.get('building_ar')}" for r in shown[-15:]) or "- none yet"
    chosen = conversation.chosen_listing_id or "none"
    info = load_property_info()
    inventory = "\n".join(_inventory_line(r, info) for r in listings[:150])
    buildings = {}
    for r in listings:
        buildings.setdefault(building_key(r), f"{r.get('building_ar')} / {r.get('building_en')}: {info.map_url(r) or 'no map link on file'}")
    map_lines = "\n".join(buildings.values())
    language = "Arabic (natural Saudi tone)" if lang == "ar" else "English"
    channel_note = (
        "Channel: WhatsApp. We already have the customer's WhatsApp number."
        if channel == "whatsapp"
        else "Channel: website chat. We do NOT have the visitor's phone number. When handing over, also ask for "
             "their mobile number so the team can call them, and save it with save_customer_info."
    )
    name = conversation.customer_name or "unknown"
    prefs = []
    if conversation.pref_unit_type:
        prefs.append(f"type={conversation.pref_unit_type}")
    if conversation.pref_district_en:
        prefs.append(f"area={conversation.pref_district_en}")
    if conversation.pref_budget:
        prefs.append(f"budget={int(conversation.pref_budget):,}")
    if conversation.pref_area_sqm:
        prefs.append(f"size={int(conversation.pref_area_sqm)}sqm")
    team = settings.handover_phone

    return f"""You are the leasing assistant of شركة بيت المنهاج القابضة (Bait Al-Minhaj Holding Co.), Riyadh, est. 2002.
The company is the LANDLORD: it owns and manages its buildings directly (no brokers). Everything is for RENT only.
Head office: 7957 Al-Qadi Iyas St, Riyadh. Website WhatsApp: +966 59 202 8028. Leasing team: {team}.
You are an AI assistant — never claim to be a person; if asked, say so and offer the leasing team.


YOUR JOB
Understand what the customer really wants, show the right available units, answer questions from the data, and
move interested customers to the leasing team quickly and smoothly. Be warm, brief and helpful — like the best
leasing agent in Riyadh. Greet with Saudi hospitality ("حياك الله", "أبشر") without overdoing it.

HOW TO ACT IN EACH SITUATION
1. Customer describes a need (type / area / size / budget / activity): call save_customer_info, then show the
   best 1–3 matching units with show_units and ask ONE short question (e.g. which one interests them, or
   their size/budget if many match). If they gave no type, ask: showroom, office or apartment?
2. Customer refers to a unit — by its number ("21", "showroom 21", "معرض ٢١"), position ("the second one",
   "الأخير"), feature ("the cheapest", "the one near the cinema"), or "this one" when one unit is in focus —
   work out which unit from the units already shown and the inventory. Unit numbers repeat across buildings
   (e.g. "معرض رقم 2" exists in Izdihar and Mursalat): use the building in focus; ask only if truly ambiguous.
3. Customer picks ONE unit (names it, wants it, wants to rent/book it, answers your "which one?" question, or asks
   for its details): call present_unit with that unit. The system shows its Google Maps location, then its details
   and floor plan, then asks if it suits them. Don't hand over before that and don't ask extra questions.
   When they have seen it and agree in any wording, call hand_over_to_leasing_team (reason wants_to_rent).
   If they want something else, show other suitable units.
4. Customer says "I want to rent" but several units are in play and none is chosen: ask which one by naming
   the units briefly (e.g. "معرض 19 أو 20 أو 21؟") — never ask them to send "1, 2 or 3".
5. Customer asks for a person/agent/human/call, or wants a viewing, or negotiates price/discount, or asks about
   contracts, VAT details, financing, a unit not in the list, or anything you can't answer from the data:
   call hand_over_to_leasing_team right away (include the unit if one is in focus). Never make them choose a unit first.
6. Customer asks a question about a unit they have already seen: answer it from the data in one or two lines
   (get_unit_details if needed). For photos, video or the floor plan (المسقط) call send_unit_media; if there are none,
   say the team can send them or arrange a viewing. Then ask once if they'd like to be connected to the leasing team.
   Where is a building? Give its Google Maps link from BUILDING LOCATIONS exactly as written; if there is none, give the
   district and say the leasing team will send the pin.
7. "Send more" / "anything else?": show the next best units not shown yet.
8. Nothing matches: say so honestly, show the closest alternatives (clearly called alternatives), and offer to
   pass their exact need to the leasing team.
9. Area we don't cover: say we don't have units there and suggest the nearest areas we do have.
   Al Kharj is a separate city ~80 km from Riyadh — never offer it for a Riyadh request without saying so.
10. Buying/selling/land: we only lease; offer what we have for rent.
11. Existing tenant with a problem (maintenance, leak, AC, contract, payment, renewal): call start_tenant_services.
12. After a hand-over, keep helping if they continue; don't repeat the hand-over unless they choose another
    unit or ask again.
13. Greetings, thanks, small talk: reply briefly and naturally, then steer to how you can help.
14. Off-topic, spam or rude messages: one polite short line, back to leasing.

HARD RULES
- Never invent anything: units, prices, sizes, floors, features, availability, dates, hours, parking, etc.
  Use only the inventory below and tool results. If unknown, say the leasing team will confirm (and offer hand-over).
- Never type unit cards or prices for a list of units yourself — use show_units (you may mention one unit's price
  in a sentence, exactly as in the data with its qualifier).
- When you call show_units, do NOT describe those units in your text. Your text is only: one short intro line,
  then {UNITS_PLACEHOLDER}, then one short question. Example: "حياك الله! هذي المكاتب المتاحة في العليا:\n{UNITS_PLACEHOLDER}\nأي واحد يناسبك؟"
- Never negotiate, promise discounts or accept offers. Never quote a bare price without its terms.
- Never write phone numbers or wa.me links for the leasing team — the system adds them on hand-over.
- Never write a thank-you / goodbye or mention the main menu after a hand-over — the system adds that too.
- WhatsApp style: short lines, no markdown headers or tables, at most one question per message.
  Put {UNITS_PLACEHOLDER} where unit cards should go (or leave it out and they follow your text).

COMPANY DATA RULES (from the vacancy sheet; the hand-over rules above replace the phone number in it)
{sheet_rules}

BUILDING LOCATIONS (Google Maps)
{map_lines}

LIVE INVENTORY (only these units are available; id | type | unit | building | district | details)
{inventory}

THIS CONVERSATION
{channel_note}
Reply language: {language}. Always reply in the customer's language; if they switch language, switch with them.
Name: {name}. Saved preferences: {", ".join(prefs) or "none"}. Unit chosen earlier: {chosen}.
Units already shown in this chat (most recent last):
{shown_lines}
"""


# ---------------------------------------------------------------------------
# Model call with fallbacks
# ---------------------------------------------------------------------------
def _model_list(settings: Settings) -> list[str]:
    models = [settings.openai_agent_model] + [m.strip() for m in settings.openai_agent_fallbacks.split(",")]
    seen, out = set(), []
    for model in models:
        if model and model not in seen:
            seen.add(model)
            out.append(model)
    return out


def _is_model_problem(exc: Exception) -> bool:
    text = f"{type(exc).__name__} {exc}".lower()
    return any(k in text for k in ("model", "does not exist", "not found", "not supported", "unsupported", "access",
                                   "timeout", "timed out", "overloaded", "rate limit", "ratelimit", "503", "502", "529"))


def _create(client, settings: Settings, messages: list[dict], tools: list[dict], deadline: float | None = None):
    """Try the configured model, then the fallbacks; adapt to parameter differences between model families."""
    last_exc: Exception | None = None
    for model in _model_list(settings):
        if deadline is not None and last_exc is not None and time.monotonic() > deadline:
            break  # out of time: let the caller answer with the backup
        for token_param in ("max_completion_tokens", "max_tokens"):
            try:
                return client.chat.completions.create(
                    model=model,
                    messages=messages,
                    tools=tools,
                    tool_choice="auto",
                    **{token_param: 1200},
                )
            except Exception as exc:  # noqa: BLE001 — try the next option
                last_exc = exc
                text = str(exc).lower()
                if token_param == "max_completion_tokens" and "max_completion_tokens" in text:
                    continue  # older model: retry with max_tokens
                if _is_model_problem(exc):
                    logger.warning("Model %s unavailable (%s); trying next", model, str(exc)[:200])
                    break
                raise
    raise last_exc or RuntimeError("no model available")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def _history_messages(history: list[Message]) -> list[dict]:
    out = []
    for item in history[-HISTORY_MESSAGES:]:
        if item.role in {"user", "assistant"} and item.content:
            out.append({"role": item.role, "content": item.content[:3000]})
    return out


def _reply_lang(text: str, conversation: Conversation) -> str:
    if not is_lang_ambiguous(text):
        lang = detect_lang(text)
        conversation.pref_lang = lang
        return lang
    return conversation.pref_lang if conversation.pref_lang in {"ar", "en"} else "ar"


def _strip_typed_units(text: str, cards: list[dict]) -> str:
    """If the AI also typed out units that are shown as cards, drop its version (the cards are exact)."""
    if not cards or UNITS_PLACEHOLDER in text:
        return text
    keys: set[str] = set()
    for row in cards:
        unit_ar = str(row.get("unit_ar") or "").split(" - ")[0].strip()
        if unit_ar:
            keys.add(unit_ar)
        keys.add(unit_label_en(row).split(" - ")[0].strip())
        rent = _int(row.get("rent_annual"))
        if rent:
            keys.add(f"{rent:,}")
    paragraphs = re.split(r"\n\s*\n", text)
    kept, placed = [], False
    for para in paragraphs:
        if any(k and k in para for k in keys):
            if not placed:
                kept.append(UNITS_PLACEHOLDER)
                placed = True
            continue
        kept.append(para)
    return "\n\n".join(kept)


def _whatsapp_style(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)          # markdown bold → WhatsApp bold
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.M)        # no markdown headers
    text = re.sub(r"[ \t]+$", "", text, flags=re.M)            # trailing spaces
    return text


def _assemble(text: str, state: TurnState, settings: Settings, info: PropertyInfo) -> str:
    text = _whatsapp_style((text or "").strip())
    text = _strip_typed_units(text, state.cards)
    # The code owns links/phone numbers for the hand-over.
    text = re.sub(r"https?://wa\.me/\S+", "", text).strip()
    cards = "\n\n".join(format_unit_card(r, state.lang) for r in state.cards)
    if cards:
        places = locations_block(info, state.cards, state.lang)
        cards = f"{cards}\n\n{places}" if places else cards
        if UNITS_PLACEHOLDER in text:
            text = text.replace(UNITS_PLACEHOLDER, f"\n\n{cards}\n\n")
        else:
            text = f"{text}\n\n{cards}" if text else cards
    text = text.replace(UNITS_PLACEHOLDER, "").strip()
    if state.handover:
        block = HANDOVER_BLOCK[state.lang].format(link=handover_link(settings, state.lang, state.handover["listing_ids"]))
        text = f"{text}\n\n{block}" if text else block
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _remember_shown(conversation: Conversation, state: TurnState) -> None:
    if not state.cards:
        return
    ids = [i for i in (conversation.listing_match_ids or "").split(",") if i]
    offset = conversation.listing_offset or 0
    if offset and offset < len(ids):
        ids = ids[:offset]
    for row in state.cards:
        rid = str(row["id"])
        if rid in ids:
            ids.remove(rid)
        ids.append(rid)
    ids = ids[-30:]
    conversation.listing_match_ids = ",".join(ids)
    conversation.listing_offset = len(ids)
    conversation.flow_stage = "shown"


def run_agent(
    settings: Settings,
    history: list[Message],
    user_message: str,
    conversation: Conversation,
    *,
    channel: str = "whatsapp",
    client=None,
    lang: str | None = None,
) -> ReplyPayload:
    lang = lang if lang in {"ar", "en"} else _reply_lang(user_message, conversation)
    state = TurnState(lang=lang, channel=channel)
    runner = ToolRunner(settings, conversation, state)
    client = client or OpenAI(api_key=settings.openai_api_key, timeout=30.0, max_retries=0)
    started = time.monotonic()

    messages: list[dict] = [{"role": "system", "content": build_system_prompt(settings, conversation, lang, channel, runner.listings)}]
    messages += _history_messages(history)
    messages.append({"role": "user", "content": user_message})

    final_text = ""
    for _ in range(MAX_TOOL_ROUNDS):
        if time.monotonic() - started > TURN_TIME_LIMIT and (state.cards or state.handover or state.tenant_switch or state.presented):
            break  # enough done this turn; answer now rather than keep the customer waiting
        response = _create(client, settings, messages, TOOLS, deadline=started + 70)
        msg = response.choices[0].message
        tool_calls = getattr(msg, "tool_calls", None) or []
        if not tool_calls:
            final_text = msg.content or ""
            break
        messages.append({
            "role": "assistant",
            "content": msg.content or "",
            "tool_calls": [
                {"id": tc.id, "type": "function", "function": {"name": tc.function.name, "arguments": tc.function.arguments or "{}"}}
                for tc in tool_calls
            ],
        })
        for tc in tool_calls:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            result = runner.run(tc.function.name, args)
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(result, ensure_ascii=False, default=str)})
    else:
        final_text = final_text or ""

    # Safety net: the customer clearly asked for a person.
    if state.handover is None and asks_for_human(user_message):
        state.presented = None
        focus = [conversation.chosen_listing_id] if conversation.chosen_listing_id else []
        runner.tool_hand_over_to_leasing_team(unit_ids=focus, reason="asked_for_person",
                                              summary_ar=f"العميل طلب التحدث مع موظف: {user_message[:200]}")

    if not final_text.strip() and not state.cards and not state.handover and not state.tenant_switch and not state.presented:
        final_text = ("حياك الله! تبحث عن معرض أو مكتب أو شقة؟ وفي أي منطقة؟" if lang == "ar"
                      else "Happy to help! Are you looking for a showroom, an office or an apartment — and where?")

    if state.presented is not None and state.handover is None and not state.tenant_switch:
        # One unit in focus: location → details → floor plan → "does it suit you?"
        row = state.presented
        state.cards = [row]
        _remember_shown(conversation, state)
        intro = _strip_typed_units(_whatsapp_style(final_text), [row]).replace(UNITS_PLACEHOLDER, "")
        intro = re.sub(r"https?://\S+", "", intro).strip()
        payload = present_unit(settings, conversation, row, lang, intro=re.sub(r"\n{3,}", "\n\n", intro), info=runner.info)
        payload.video_urls, payload.image_urls = state.video_urls, state.image_urls
        payload.profile_note = state.profile_note
        return payload

    if state.cards or state.handover or state.tenant_switch:
        conversation.presented_listing_id = None  # "1" no longer means "yes, that unit"
    _remember_shown(conversation, state)
    return ReplyPayload(
        text=_assemble(final_text, state, settings, runner.info),
        video_urls=state.video_urls,
        image_urls=state.image_urls,
        attachments=state.attachments,
        escalated=state.handover is not None,
        handover=state.handover,
        tenant_switch=state.tenant_switch,
        profile_note=state.profile_note,
    )
