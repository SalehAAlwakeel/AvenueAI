import asyncio
import logging

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import select

from app.config import get_settings
from app.crm_web import router as crm_router
from app.database import SessionLocal, init_db
from app.models import PropertyFile
from app.property_info import plan_path
from app.voice_api import router as voice_router
from app.web_api import router as web_router
from app.webhook import idle_chat_loop, router as webhook_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

app = FastAPI(title="Bait Al-Minhaj AI Hub", version="2.0.0", docs_url=None, redoc_url=None)

# The public website calls /api/chat from the browser.
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().allowed_origin_list,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)

app.include_router(webhook_router)
app.include_router(web_router)
app.include_router(voice_router)
app.include_router(crm_router)


_background: set[asyncio.Task] = set()


@app.on_event("startup")
async def on_startup() -> None:
    init_db()
    task = asyncio.create_task(idle_chat_loop(get_settings()))  # ends chats that got no answer
    _background.add(task)


@app.on_event("shutdown")
async def on_shutdown() -> None:
    for task in _background:
        task.cancel()
    _background.clear()


@app.get("/files/{token}", include_in_schema=False)
def property_file(token: str) -> FileResponse:
    """Floor plans: public because WhatsApp and customers open the link; the link itself can't be guessed."""
    db = SessionLocal()
    try:
        item = db.scalar(select(PropertyFile).where(PropertyFile.token == token))
    finally:
        db.close()
    path = plan_path(get_settings(), item) if item else None
    if not path or not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type=item.mime, filename=item.filename, content_disposition_type="inline",
                        headers={"X-Content-Type-Options": "nosniff", "X-Robots-Tag": "noindex"})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse("/crm")
