"""Building map links and floor plans, managed by the team in the CRM (/crm/buildings).

Customers only ever get a link or a plan that the team entered; nothing is guessed.
"""

import logging
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.config import Settings
from app.database import SessionLocal
from app.models import BuildingInfo, PropertyFile

logger = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 5 * 1024 * 1024  # WhatsApp's limit for images
MAX_PDF_BYTES = 20 * 1024 * 1024


def building_key(row: dict) -> str:
    return str(row.get("building_en") or row.get("building_ar") or "").strip()


def is_google_maps_url(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or re.search(r"\s", url.strip()):
        return False
    if host in {"maps.app.goo.gl", "maps.google.com", "g.co"}:
        return True
    if host == "goo.gl":
        return parsed.path.startswith("/maps")
    return bool(re.fullmatch(r"(www\.)?google\.(com|com\.sa|sa)", host)) and parsed.path.startswith("/maps")


def sniff_plan(data: bytes) -> str | None:
    """Real type from the file's first bytes (JPG, PNG or PDF), or None."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:5] == b"%PDF-":
        return "application/pdf"
    return None


@dataclass
class PropertyInfo:
    maps: dict[str, str] = field(default_factory=dict)
    plans: list[PropertyFile] = field(default_factory=list)

    def map_url(self, row: dict) -> str | None:
        return self.maps.get(building_key(row))

    def plans_for(self, row: dict) -> list[PropertyFile]:
        """The unit's own plans, otherwise the building's."""
        own = [p for p in self.plans if p.listing_id == str(row.get("id"))]
        return own or [p for p in self.plans if not p.listing_id and p.building_key == building_key(row)]


def load_property_info() -> PropertyInfo:
    """Links and plans are extras: if they can't be read, customers still get their answer without them."""
    db = SessionLocal()
    try:
        maps = {b.building_key: b.map_url for b in db.scalars(select(BuildingInfo)) if b.map_url}
        plans = list(db.scalars(select(PropertyFile).order_by(PropertyFile.id)))
        return PropertyInfo(maps=maps, plans=plans)
    except SQLAlchemyError:
        logger.exception("Could not read map links / floor plans")
        return PropertyInfo()
    finally:
        db.close()


def plan_path(settings: Settings, item: PropertyFile) -> Path:
    return Path(settings.uploads_dir) / item.token


def save_plan(settings: Settings, db, data: bytes, mime: str, filename: str, key: str, listing_id: str | None) -> PropertyFile:
    token = secrets.token_urlsafe(24)
    folder = Path(settings.uploads_dir)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / token).write_bytes(data)
    ext = {"image/jpeg": ".jpg", "image/png": ".png", "application/pdf": ".pdf"}[mime]
    stem = re.sub(r"[^\w\u0600-\u06FF .\-]+", " ", Path(filename or "plan").stem).strip()[:80] or "plan"
    item = PropertyFile(token=token, building_key=key, listing_id=listing_id, filename=stem + ext, mime=mime, size=len(data))
    db.add(item)
    return item


def plan_attachments(settings: Settings, plans: list[PropertyFile]) -> list[dict]:
    base = settings.public_base_url.rstrip("/")
    return [{"url": f"{base}/files/{p.token}", "kind": "document" if p.mime == "application/pdf" else "image",
             "filename": p.filename} for p in plans[:3]]
