from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.booking import BookingError, BookingUnauthorized
from app.config import ensure_data_dir, get_settings
from app import database as dbmod
from app.database import init_db
from app.routers import admin, booking, client
from app.services import get_or_create_console, refresh_all_console_reachability, sweep_expired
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


async def _console_ping_loop() -> None:
    """Keep console online/offline status fresh for the dashboard + request gate."""
    settings = get_settings()
    interval = max(10, int(getattr(settings, "sweeper_interval_sec", 15) or 15))
    while True:
        try:
            if dbmod.SessionLocal is None:
                await asyncio.sleep(interval)
                continue
            db = dbmod.SessionLocal()
            try:
                get_or_create_console(db, settings)
                rows = refresh_all_console_reachability(db, settings)
                online = sum(1 for c in rows if c.last_online)
                logger.info("Console ping: %s/%s online", online, len(rows))
            finally:
                db.close()
        except Exception:
            logger.exception("Console ping loop failed")
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    ensure_data_dir(settings.database_url)
    dbmod.configure_engine(settings.database_url)
    init_db()
    task = asyncio.create_task(_sweeper_loop())
    ping_task = asyncio.create_task(_console_ping_loop())
    logger.info(
        "session-server started mock_tailscale=%s has_auth_key=%s",
        settings.tailscale_mock,
        bool((getattr(settings, "tailscale_auth_key", "") or "").strip()),
    )
    try:
        yield
    finally:
        for t in (task, ping_task):
            t.cancel()
            try:
                await t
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
    app.include_router(booking.router)
    static_dir = Path(__file__).resolve().parent / "static"
    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.exception_handler(BookingUnauthorized)
    async def booking_unauthorized_handler(_request: Request, exc: BookingUnauthorized):
        return JSONResponse(
            status_code=401,
            content={"detail": exc.detail, "code": "BOOKING_UNAUTHORIZED"},
        )

    @app.exception_handler(BookingError)
    async def booking_error_handler(_request: Request, exc: BookingError):
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message, "code": exc.code},
        )

    @app.get("/health")
    def health():
        return {"status": "ok"}

    return app


app = create_app()
