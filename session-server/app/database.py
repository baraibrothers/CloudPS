from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


engine: Engine | None = None
SessionLocal: sessionmaker | None = None


def configure_engine(database_url: str | None = None, *, force: bool = False) -> Engine:
    global engine, SessionLocal
    if engine is not None and not force:
        return engine

    url = database_url or get_settings().database_url
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    kwargs = {}
    if url in ("sqlite://", "sqlite:///:memory:"):
        from sqlalchemy.pool import StaticPool

        kwargs["poolclass"] = StaticPool

    engine = create_engine(url, connect_args=connect_args, future=True, **kwargs)

    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def set_sqlite_pragma(dbapi_connection, _connection_record):  # noqa: ANN001
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    return engine


def reset_engine() -> None:
    global engine, SessionLocal
    if engine is not None:
        engine.dispose()
    engine = None
    SessionLocal = None


def get_db() -> Generator[Session, None, None]:
    if SessionLocal is None:
        configure_engine()
    assert SessionLocal is not None
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    from app import models  # noqa: F401
    from sqlalchemy import text

    if engine is None:
        configure_engine()
    assert engine is not None
    Base.metadata.create_all(bind=engine)
    # Lightweight SQLite migrations for existing DBs
    if engine.url.drivername.startswith("sqlite"):
        with engine.begin() as conn:
            cols = {row[1] for row in conn.execute(text("PRAGMA table_info(console_config)"))}
            console_alters = {
                "account_id": "ALTER TABLE console_config ADD COLUMN account_id VARCHAR(64) DEFAULT ''",
                "kind": "ALTER TABLE console_config ADD COLUMN kind VARCHAR(32) DEFAULT 'ps5'",
                "enabled": "ALTER TABLE console_config ADD COLUMN enabled BOOLEAN DEFAULT 1",
                "last_online": "ALTER TABLE console_config ADD COLUMN last_online BOOLEAN DEFAULT 0",
                "last_ping_at": "ALTER TABLE console_config ADD COLUMN last_ping_at DATETIME",
                "last_ping_method": "ALTER TABLE console_config ADD COLUMN last_ping_method VARCHAR(64) DEFAULT ''",
                "last_ping_rtt_ms": "ALTER TABLE console_config ADD COLUMN last_ping_rtt_ms INTEGER",
            }
            for col, sql in console_alters.items():
                if col not in cols:
                    conn.execute(text(sql))
            leases_exists = conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='table' AND name='leases'")
            ).fetchone()
            if leases_exists:
                lease_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(leases)"))}
                if "console_id" not in lease_cols:
                    conn.execute(text("ALTER TABLE leases ADD COLUMN console_id INTEGER"))
                if "remaining_seconds" not in lease_cols:
                    conn.execute(text("ALTER TABLE leases ADD COLUMN remaining_seconds INTEGER DEFAULT 0"))
                if "prepaid_order_id" not in lease_cols:
                    conn.execute(text("ALTER TABLE leases ADD COLUMN prepaid_order_id VARCHAR(36)"))
            dev_exists = conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='table' AND name='devices'")
            ).fetchone()
            if dev_exists:
                dev_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(devices)"))}
                if "machine_id" not in dev_cols:
                    conn.execute(text("ALTER TABLE devices ADD COLUMN machine_id VARCHAR(128) DEFAULT ''"))
            # server_settings created via create_all; ensure columns if an older empty table exists
            ss_exists = conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='table' AND name='server_settings'")
            ).fetchone()
            if ss_exists:
                ss_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(server_settings)"))}
                alters = {
                    "tailscale_auth_key": "ALTER TABLE server_settings ADD COLUMN tailscale_auth_key TEXT DEFAULT ''",
                    "tailscale_api_key": "ALTER TABLE server_settings ADD COLUMN tailscale_api_key TEXT DEFAULT ''",
                    "tailscale_tailnet": "ALTER TABLE server_settings ADD COLUMN tailscale_tailnet VARCHAR(255) DEFAULT ''",
                    "tailscale_tag": "ALTER TABLE server_settings ADD COLUMN tailscale_tag VARCHAR(128) DEFAULT ''",
                    "tailscale_mock": "ALTER TABLE server_settings ADD COLUMN tailscale_mock BOOLEAN",
                    "public_base_url": "ALTER TABLE server_settings ADD COLUMN public_base_url VARCHAR(512) DEFAULT ''",
                    "updated_at": "ALTER TABLE server_settings ADD COLUMN updated_at DATETIME",
                }
                for col, sql in alters.items():
                    if col not in ss_cols:
                        conn.execute(text(sql))
