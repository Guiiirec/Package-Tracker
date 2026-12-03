"""Notifications push du navigateur (Web Push, RFC 8030/8291/8292) : arrivent même site fermé.

Implémenté avec la seule bibliothèque `cryptography` pour s'installer partout.
"""
from __future__ import annotations

import base64
import contextvars
import json
import logging
import os
import threading
import time
from urllib.parse import urlparse

import requests

from . import db

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    AVAILABLE = True
except ImportError:  # le site fonctionne sans, les notifications se limitent alors à l'onglet ouvert
    AVAILABLE = False

log = logging.getLogger("push")

# Seuls les services de push des navigateurs sont contactés (l'adresse vient du navigateur).
PUSH_HOSTS = ("fcm.googleapis.com", ".push.services.mozilla.com", ".notify.windows.com", ".push.apple.com")

# Appareil à l'origine de la requête en cours : inutile de lui notifier sa propre action.
current_device: contextvars.ContextVar[str] = contextvars.ContextVar("current_device", default="")


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def allowed_endpoint(endpoint: str) -> bool:
    parsed = urlparse(endpoint or "")
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and any(host == h or host.endswith(h) for h in PUSH_HOSTS)


# ---------- clés du serveur (VAPID) ----------
def _private_key():
    stored = db.get_setting("vapid_private_key")
    if not stored:
        key = ec.generate_private_key(ec.SECP256R1())
        stored = b64(key.private_numbers().private_value.to_bytes(32, "big"))
        db.set_setting("vapid_private_key", stored)
    return ec.derive_private_key(int.from_bytes(unb64(stored), "big"), ec.SECP256R1())


def _point(public_key) -> bytes:
    return public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def public_key() -> str:
    """Clé publique à donner au navigateur pour s'abonner."""
    return b64(_point(_private_key().public_key())) if AVAILABLE else ""


def _vapid_header(endpoint: str) -> str:
    key = _private_key()
    origin = "{0.scheme}://{0.netloc}".format(urlparse(endpoint))
    contact = os.environ.get("PUSH_CONTACT", "mailto:admin@example.com")
    head = b64(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = b64(json.dumps({"aud": origin, "exp": int(time.time()) + 12 * 3600, "sub": contact},
                            separators=(",", ":")).encode())
    r, s = decode_dss_signature(key.sign(f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256())))
    signature = b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return f"vapid t={head}.{claims}.{signature}, k={b64(_point(key.public_key()))}"


# ---------- chiffrement du message (aes128gcm) ----------
def encrypt(payload: bytes, p256dh: str, auth: str) -> bytes:
    client_point = unb64(p256dh)
    client_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), client_point)
    sender = ec.generate_private_key(ec.SECP256R1())
    sender_point = _point(sender.public_key())
    shared = sender.exchange(ec.ECDH(), client_key)

    ikm = HKDF(hashes.SHA256(), 32, unb64(auth), b"WebPush: info\x00" + client_point + sender_point).derive(shared)
    salt = os.urandom(16)
    key = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\x00").derive(ikm)
    sealed = AESGCM(key).encrypt(nonce, payload + b"\x02", None)
    return salt + (4096).to_bytes(4, "big") + bytes([len(sender_point)]) + sender_point + sealed


def send_one(subscription: dict, message: dict) -> int:
    """Envoie à un appareil ; renvoie le code HTTP du service de push (0 si injoignable)."""
    body = encrypt(json.dumps(message, ensure_ascii=False).encode(), subscription["p256dh"], subscription["auth"])
    try:
        response = requests.post(subscription["endpoint"], data=body, timeout=10, headers={
            "Authorization": _vapid_header(subscription["endpoint"]),
            "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
            "TTL": "86400", "Urgency": "normal",
        })
    except requests.RequestException:
        return 0
    return response.status_code


def broadcast(message: dict, skip_device: str = "") -> dict:
    """Envoie à tous les appareils abonnés ; oublie ceux dont l'abonnement n'existe plus."""
    sent = failed = 0
    if not AVAILABLE:
        return {"sent": 0, "failed": 0}
    for subscription in db.list_push_subscriptions():
        if skip_device and subscription["device"] == skip_device:
            continue
        try:
            code = send_one(subscription, message)
        except Exception:  # abonnement illisible : on ne bloque pas les autres
            log.exception("Notification push impossible")
            code = -1
        if code in (404, 410):
            db.delete_push_subscription(subscription["endpoint"])
        if 200 <= code < 300:
            sent += 1
        else:
            failed += 1
            log.warning("Service de push : réponse %s", code)
    return {"sent": sent, "failed": failed}


def broadcast_async(message: dict) -> None:
    """Version non bloquante, appelée à chaque mise à jour d'un colis."""
    if not AVAILABLE or not db.list_push_subscriptions():
        return
    threading.Thread(target=broadcast, args=(message, current_device.get()), daemon=True).start()
