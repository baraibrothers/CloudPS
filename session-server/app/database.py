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
            if "account_id" not in cols:
                conn.execute(text("ALTER TABLE console_config ADD COLUMN account_id VARCHAR(64) DEFAULT ''"))
            # server_settings created via create_all; ensure columns if an older empty table exists
            ss_exists = conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='table' AND name='server_settings'")
            ).fetchone()
            if ss_exists:
                ss_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(server_settings)"))}
                alters = {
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
