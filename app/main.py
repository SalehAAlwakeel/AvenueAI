import logging

from fastapi import FastAPI

from app.database import init_db
from app.webhook import router as webhook_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

app = FastAPI(title="Bait Al-Minhaj WhatsApp Agent", version="1.0.0")
app.include_router(webhook_router)


@app.on_event("startup")
def on_startup() -> None:
    init_db()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
