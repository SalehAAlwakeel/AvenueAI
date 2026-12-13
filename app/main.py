import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse

from app.config import get_settings
from app.crm_web import router as crm_router
from app.database import init_db
from app.voice_api import router as voice_router
from app.web_api import router as web_router
from app.webhook import router as webhook_router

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


@app.on_event("startup")
def on_startup() -> None:
    init_db()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse("/crm")
