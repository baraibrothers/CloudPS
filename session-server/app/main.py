from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.sessions import SessionMiddleware

from app.config import ensure_data_dir, get_settings
from app import database as dbmod
from app.database import init_db
from app.routers import admin, client
from app.services import sweep_expired
from app.tailscale import TailscaleClient

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("session-server")


async def _sweeper_loop() -> None:
    settings = get_settings()
    ts = TailscaleClient(settings)
    while True:
        try:
            if dbmod.SessionLocal is None:
                await asyncio.sleep(settings.sweeper_interval_sec)
                continue
            db = dbmod.SessionLocal()
            try:
                n = await sweep_expired(db, ts, settings)
                if n:
                    logger.info("Sweeper ended %s lease(s)", n)
            finally:
                db.close()
        except Exception:
            logger.exception("Sweeper failed")
        await asyncio.sleep(settings.sweeper_interval_sec)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    ensure_data_dir(settings.database_url)
    dbmod.configure_engine(settings.database_url)
    init_db()
    task = asyncio.create_task(_sweeper_loop())
    logger.info("session-server started mock_tailscale=%s", settings.tailscale_mock or not settings.tailscale_api_key)
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, lifespan=lifespan)
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins if origins != ["*"] else ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(SessionMiddleware, secret_key=settings.admin_session_secret)
    app.include_router(client.router)
    app.include_router(admin.router)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    return app


app = create_app()
