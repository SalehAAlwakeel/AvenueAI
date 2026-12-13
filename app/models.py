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
