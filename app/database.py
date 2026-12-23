from collections.abc import Generator
from pathlib import Path

from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.models import Base, Conversation, Message

settings = get_settings()

if settings.database_url.startswith("sqlite"):
    Path("data").mkdir(exist_ok=True)

engine = create_engine(
    settings.database_url,
    connect_args={"check_same_thread": False} if settings.database_url.startswith("sqlite") else {},
)
if settings.database_url.startswith("sqlite"):

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(connection, _record) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")  # readers don't block the writer
        cursor.execute("PRAGMA busy_timeout=10000")
        cursor.close()


# Objects stay readable after commit: the webhook commits before every slow step (AI, WhatsApp,
# transcription) so the database is never locked while another customer is waiting for a reply.
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _migrate_conversation_columns() -> None:
    inspector = inspect(engine)
    if "conversations" not in inspector.get_table_names():
        return

    existing = {column["name"] for column in inspector.get_columns("conversations")}
    statements: list[str] = []
    if "listing_match_ids" not in existing:
        statements.append("ALTER TABLE conversations ADD COLUMN listing_match_ids TEXT")
    if "listing_offset" not in existing:
        statements.append("ALTER TABLE conversations ADD COLUMN listing_offset INTEGER DEFAULT 0")
    if "awaiting_district" not in existing:
        statements.append("ALTER TABLE conversations ADD COLUMN awaiting_district BOOLEAN DEFAULT 0")
    if "flow_stage" not in existing:
        statements.append("ALTER TABLE conversations ADD COLUMN flow_stage VARCHAR(16)")
    if "pref_unit_type" not in existing:
        statements.append("ALTER TABLE conversations ADD COLUMN pref_unit_type VARCHAR(32)")
    if "pref_district_en" not in existing:
        statements.append("ALTER TABLE conversations ADD COLUMN pref_district_en VARCHAR(64)")
    if "pref_budget" not in existing:
        statements.append("ALTER TABLE conversations ADD COLUMN pref_budget FLOAT")
    if "pref_bedrooms" not in existing:
        statements.append("ALTER TABLE conversations ADD COLUMN pref_bedrooms FLOAT")
    if "pref_area_sqm" not in existing:
        statements.append("ALTER TABLE conversations ADD COLUMN pref_area_sqm FLOAT")
    if "pref_lang" not in existing:
        statements.append("ALTER TABLE conversations ADD COLUMN pref_lang VARCHAR(8)")

    if not statements:
        return

    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))


def _add_missing_columns(table: str, columns: dict[str, str]) -> None:
    inspector = inspect(engine)
    if table not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns(table)}
    missing = [(name, ddl) for name, ddl in columns.items() if name not in existing]
    if not missing:
        return
    with engine.begin() as connection:
        for name, ddl in missing:
            connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    _migrate_conversation_columns()
    _add_missing_columns(
        "conversations",
        {"intake_stage": "VARCHAR(16)", "intake_role": "VARCHAR(8)", "tenant_note": "TEXT",
         "chosen_listing_id": "VARCHAR(32)", "contact_phone": "VARCHAR(32)", "pending_request": "TEXT",
         "presented_listing_id": "VARCHAR(32)", "tenant_category": "VARCHAR(16)", "tenant_details": "TEXT",
         "last_request_id": "INTEGER", "closing_at": "DATETIME"},
    )
    _add_missing_columns(
        "tenant_requests",
        {"media_ids": "TEXT", "tenant_note": "TEXT", "req_name": "VARCHAR(255)", "req_building": "VARCHAR(128)",
         "req_unit": "VARCHAR(128)", "req_contact": "VARCHAR(32)", "responded_at": "DATETIME", "closed_at": "DATETIME",
         "notify_responded": "VARCHAR(16)", "notify_closed": "VARCHAR(16)", "staff_note": "TEXT", "rating": "INTEGER"},
    )


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_or_create_conversation(db: Session, wa_id: str, customer_name: str | None) -> Conversation:
    conversation = db.scalar(select(Conversation).where(Conversation.wa_id == wa_id))
    if conversation:
        if customer_name and not conversation.customer_name:
            conversation.customer_name = customer_name
        return conversation

    conversation = Conversation(wa_id=wa_id, customer_name=customer_name)
    db.add(conversation)
    db.flush()
    return conversation


def save_message(
    db: Session,
    wa_id: str,
    role: str,
    content: str,
    wa_message_id: str | None = None,
) -> Message | None:
    if wa_message_id:
        existing = db.scalar(select(Message).where(Message.wa_message_id == wa_message_id))
        if existing:
            return None

    message = Message(wa_id=wa_id, role=role, content=content, wa_message_id=wa_message_id)
    db.add(message)
    return message


def get_recent_messages(db: Session, wa_id: str, limit: int = 20) -> list[Message]:
    db.flush()  # include the message just saved (the session doesn't autoflush)
    stmt = (
        select(Message)
        .where(Message.wa_id == wa_id)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(limit)
    )
    rows = list(db.scalars(stmt))
    rows.reverse()
    return rows
