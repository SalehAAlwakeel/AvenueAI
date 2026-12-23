from datetime import datetime

from sqlalchemy import DateTime, String, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(primary_key=True)
    wa_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    customer_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="ai")  # ai | human
    listing_match_ids: Mapped[str | None] = mapped_column(Text, nullable=True)
    listing_offset: Mapped[int] = mapped_column(default=0)
    awaiting_district: Mapped[bool] = mapped_column(default=False)
    # Guided search flow: which slot we are currently asking for
    # (type | district | detail | shown) or NULL when no flow is active.
    flow_stage: Mapped[str | None] = mapped_column(String(16), nullable=True)
    pref_unit_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pref_district_en: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pref_budget: Mapped[float | None] = mapped_column(nullable=True)  # legacy; unused by new flow
    # detail slot: bedrooms for apartments, area_sqm for offices/showrooms.
    # 0.0 means the customer said "any / مفتوح".
    pref_bedrooms: Mapped[float | None] = mapped_column(nullable=True)
    pref_area_sqm: Mapped[float | None] = mapped_column(nullable=True)
    # Sticky reply language: "ar" | "en". Neutral replies (numbers, yes/ok) keep this.
    pref_lang: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # Menu: lang → role → renter: rent_type → done (assistant)
    #                   → tenant: tenant_type → tenant_same | tenant_id → tenant_request
    #       → closing (thank-you, "1" = main menu) → closed (ended automatically) · rating (1–5 after a request is closed)
    intake_stage: Mapped[str | None] = mapped_column(String(16), nullable=True)
    intake_role: Mapped[str | None] = mapped_column(String(8), nullable=True)  # renter | tenant
    tenant_note: Mapped[str | None] = mapped_column(Text, nullable=True)  # name/unit typed by an unregistered tenant
    # Unit the customer chose (set when they are handed over to the leasing team)
    chosen_listing_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Phone a website visitor typed in the chat
    contact_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # A problem a tenant described before telling us who they are (logged once they do)
    pending_request: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Unit whose location + details were just shown; "1 / yes" hands the customer over for it.
    presented_listing_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Tenant flow: maintenance | inquiry, and the details they gave (JSON: name, building, unit, contact)
    tenant_category: Mapped[str | None] = mapped_column(String(16), nullable=True)
    tenant_details: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_request_id: Mapped[int | None] = mapped_column(nullable=True)
    # When the thank-you message was sent; the chat ends automatically a few minutes later.
    closing_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    wa_id: Mapped[str] = mapped_column(String(32), index=True)
    role: Mapped[str] = mapped_column(String(16))  # user | assistant | system
    content: Mapped[str] = mapped_column(Text)
    wa_message_id: Mapped[str | None] = mapped_column(String(128), nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ---------------------------------------------------------------------------
# CRM
# ---------------------------------------------------------------------------
class Lead(Base):
    """One row per prospective client, whatever channel they used."""

    __tablename__ = "leads"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Phone digits (9665XXXXXXXX) for WhatsApp/phone, or "web:<session>" for anonymous website chats.
    contact_key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    # Message-history keys (Message.wa_id) linked to this lead, comma-separated.
    wa_ids: Mapped[str | None] = mapped_column(Text, nullable=True)
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    channel: Mapped[str] = mapped_column(String(16), default="whatsapp")  # whatsapp | website | phone
    language: Mapped[str | None] = mapped_column(String(8), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="new")  # new | contacted | viewing | rented | lost
    interest_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    interest_district: Mapped[str | None] = mapped_column(String(64), nullable=True)
    interest_building: Mapped[str | None] = mapped_column(String(128), nullable=True)
    interest_unit: Mapped[str | None] = mapped_column(String(128), nullable=True)
    interest_listing_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_question: Mapped[str | None] = mapped_column(Text, nullable=True)
    question_count: Mapped[int] = mapped_column(default=0)
    escalated: Mapped[bool] = mapped_column(default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_contact_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    building: Mapped[str | None] = mapped_column(String(128), nullable=True)
    unit: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_start: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lease_end: Mapped[str | None] = mapped_column(String(32), nullable=True)
    annual_rent: Mapped[float | None] = mapped_column(nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class TenantRequest(Base):
    __tablename__ = "tenant_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int | None] = mapped_column(nullable=True, index=True)
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    category: Mapped[str] = mapped_column(String(32), default="other")  # maintenance | inquiry | payment | contract | other
    media_ids: Mapped[str | None] = mapped_column(Text, nullable=True)  # WhatsApp media ids (photos), comma-separated
    tenant_note: Mapped[str | None] = mapped_column(Text, nullable=True)  # for tenants not yet in the tenants list
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="open")  # open | in_progress | done
    # Who sent it, as they typed it (tenant name as in the lease, building, unit, contact number)
    req_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    req_building: Mapped[str | None] = mapped_column(String(128), nullable=True)
    req_unit: Mapped[str | None] = mapped_column(String(128), nullable=True)
    req_contact: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Follow-up: received = created_at, then response and closure (UTC)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Outcome of the WhatsApp update to the tenant: sent | window | no_phone | failed | skipped
    notify_responded: Mapped[str | None] = mapped_column(String(16), nullable=True)
    notify_closed: Mapped[str | None] = mapped_column(String(16), nullable=True)
    staff_note: Mapped[str | None] = mapped_column(Text, nullable=True)  # last note sent to the tenant
    rating: Mapped[int | None] = mapped_column(nullable=True)  # 1–5
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


# ---------------------------------------------------------------------------
# Property info managed in the CRM (map links, floor plans) and settings
# ---------------------------------------------------------------------------
class BuildingInfo(Base):
    __tablename__ = "building_info"

    building_key: Mapped[str] = mapped_column(String(128), primary_key=True)  # building_en in the vacancy sheet
    map_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class PropertyFile(Base):
    """A floor plan (image or PDF) for one unit, or for a whole building."""

    __tablename__ = "property_files"

    id: Mapped[int] = mapped_column(primary_key=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True)  # unguessable public link
    building_key: Mapped[str] = mapped_column(String(128), index=True)
    listing_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)  # empty = whole building
    filename: Mapped[str] = mapped_column(String(255))
    mime: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
