from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "cloudps-session-server"
    database_url: str = "sqlite:////data/session.db"
    admin_password: str = "changeme"
    admin_session_secret: str = "change-this-session-secret"
    session_default_minutes: int = 60
    heartbeat_interval_sec: int = 15
    heartbeat_grace_sec: int = 90
    # Pending "Needs attention" without a live CloudPS client (no re-request poll).
    # Abandon → paused if banked time, else revoke. Keeps banked progress; clears Accept prompt.
    pending_abandon_grace_sec: int = 90
    # After a session is paused (disconnect), the console stays reserved for that customer
    # this long so they can rejoin. When it lapses the console is free for anyone again;
    # the customer keeps their banked time and can resume once a console is free (0 = no hold).
    pause_rejoin_grace_sec: int = 120
    sweeper_interval_sec: int = 15
    tailscale_auth_key: str = ""  # tskey-auth-… handed to Chiaki clients
    tailscale_api_key: str = ""  # optional tskey-api-… for mint/cleanup
    tailscale_tailnet: str = "-"
    tailscale_tag: str = "tag:cloudps-session"
    tailscale_mock: bool = False
    public_base_url: str = "https://cloudps5.knightflix.in"
    cors_origins: str = "*"
    # ps5-capture service (ActRemoteLink wrapper) — Chromebox host port 18082
    capture_url: str = "http://192.168.1.7:18082"
    ps5_lan_host: str = "192.168.1.21"
    # GameVault server-to-server booking API (Bearer / X-Booking-Key)
    booking_api_key: str = ""
    # Unredeemed prepaid orders expire after this many days (0 = never)
    booking_order_ttl_days: int = 7


@lru_cache
def get_settings() -> Settings:
    return Settings()


def ensure_data_dir(database_url: str) -> None:
    if database_url.startswith("sqlite:///"):
        path = database_url.replace("sqlite:///", "", 1)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
