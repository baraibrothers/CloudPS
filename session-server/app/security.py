from __future__ import annotations

import hashlib
import secrets

from passlib.context import CryptContext

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_device_token() -> str:
    return secrets.token_urlsafe(32)


def generate_system_username() -> str:
    return f"cloudps-{secrets.token_hex(3)}"


def verify_admin_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


def hash_admin_password(plain: str) -> str:
    return pwd_context.hash(plain)
