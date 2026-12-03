"""Connexion au site par mot de passe (APP_PASSWORD) avec une session en cookie signé."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time

from . import db

COOKIE = "colis_session"
LIFETIME = 30 * 24 * 3600
MAX_FAILURES, LOCK_SECONDS = 8, 300
_failures: dict[str, list[float]] = {}


def password() -> str:
    return os.environ.get("APP_PASSWORD", "")


def enabled() -> bool:
    return bool(password())


def _key() -> bytes:
    secret = db.get_setting("session_secret")
    if not secret:
        secret = secrets.token_hex(32)
        db.set_setting("session_secret", secret)
    # Changer le mot de passe invalide toutes les sessions ouvertes.
    return hashlib.sha256(f"{secret}:{password()}".encode()).digest()


def _sign(expiry: str) -> str:
    return hmac.new(_key(), expiry.encode(), hashlib.sha256).hexdigest()


def new_token() -> str:
    expiry = str(int(time.time()) + LIFETIME)
    return f"{expiry}.{_sign(expiry)}"


def valid_token(token: str | None) -> bool:
    expiry, _, signature = (token or "").partition(".")
    if not expiry.isdigit() or int(expiry) < time.time():
        return False
    return hmac.compare_digest(signature, _sign(expiry))


def locked(client: str) -> bool:
    recent = [t for t in _failures.get(client, []) if time.time() - t < LOCK_SECONDS]
    _failures[client] = recent
    return len(recent) >= MAX_FAILURES


def check_password(client: str, given: str) -> bool:
    if hmac.compare_digest(given.encode(), password().encode()):
        _failures.pop(client, None)
        return True
    _failures.setdefault(client, []).append(time.time())
    return False
