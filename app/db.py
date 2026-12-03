"""Stockage SQLite : colis, événements, réglages."""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(os.environ.get("TRACKER_DB", Path(__file__).resolve().parent.parent / "data" / "tracker.db"))
_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS packages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    carrier TEXT NOT NULL DEFAULT 'other',
    carrier_name TEXT NOT NULL DEFAULT 'Autre',
    tracking_number TEXT NOT NULL DEFAULT '',
    tracking_url TEXT,
    status TEXT NOT NULL DEFAULT 'ordered',
    expected_date TEXT,
    notes TEXT NOT NULL DEFAULT '',
    archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_checked_at TEXT,
    last_error TEXT,
    stale_notified_at TEXT,
    eta_notified_on TEXT,
    registered INTEGER NOT NULL DEFAULT 0,
    source_ref TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id INTEGER NOT NULL REFERENCES packages(id) ON DELETE CASCADE,
    date TEXT NOT NULL,
    label TEXT NOT NULL,
    status TEXT,
    source TEXT NOT NULL DEFAULT 'manual',
    UNIQUE(package_id, date, label)
);
CREATE TABLE IF NOT EXISTS mail_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user TEXT NOT NULL UNIQUE,
    password TEXT NOT NULL,
    host TEXT NOT NULL DEFAULT '',
    folder TEXT NOT NULL DEFAULT 'INBOX',
    last_uid INTEGER NOT NULL DEFAULT 0,
    last_checked_at TEXT,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS notices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    status TEXT,
    package_id INTEGER
);
CREATE TABLE IF NOT EXISTS push_subscriptions (
    endpoint TEXT PRIMARY KEY,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    device TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect():
    with _lock:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()


def init() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(packages)")}
        if "registered" not in columns:  # bases créées avant le suivi universel
            conn.execute("ALTER TABLE packages ADD COLUMN registered INTEGER NOT NULL DEFAULT 0")
        if "source_ref" not in columns:  # bases créées avant le connecteur Amazon
            conn.execute("ALTER TABLE packages ADD COLUMN source_ref TEXT")


    # Reprise de la boîte unique des versions précédentes (ou du fichier .env).
    if not list_mail_accounts() and get_setting("imap_user") and get_setting("imap_password"):
        account = add_mail_account(get_setting("imap_user"), get_setting("imap_password"),
                                   get_setting("imap_host"), get_setting("imap_folder"))
        update_mail_account(account["id"], {"last_uid": int(get_setting("imap_last_uid") or 0)})


# ---------- notifications affichées par le navigateur ----------
def add_notice(title: str, body: str, status: str | None, package_id: int | None) -> int:
    with connect() as conn:
        cursor = conn.execute(
            "INSERT INTO notices(created_at, title, body, status, package_id) VALUES(?, ?, ?, ?, ?)",
            (now(), title, body, status, package_id),
        )
        conn.execute("DELETE FROM notices WHERE id <= (SELECT MAX(id) FROM notices) - 200")
        return cursor.lastrowid


def latest_notice_id() -> int:
    with connect() as conn:
        return conn.execute("SELECT COALESCE(MAX(id), 0) AS id FROM notices").fetchone()["id"]


def notices_after(notice_id: int, limit: int = 20) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM (SELECT * FROM notices WHERE id > ? ORDER BY id DESC LIMIT ?) ORDER BY id",
            (notice_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]


# ---------- appareils abonnés aux notifications push ----------
def list_push_subscriptions() -> list[dict]:
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM push_subscriptions ORDER BY created_at")]


def save_push_subscription(endpoint: str, p256dh: str, auth: str, device: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO push_subscriptions(endpoint, p256dh, auth, device, created_at) VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(endpoint) DO UPDATE SET p256dh = excluded.p256dh, auth = excluded.auth, device = excluded.device",
            (endpoint, p256dh, auth, device, now()),
        )


def delete_push_subscription(endpoint: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))


# ---------- boîtes mail ----------
def list_mail_accounts() -> list[dict]:
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM mail_accounts ORDER BY id")]


def add_mail_account(user: str, password: str, host: str = "", folder: str = "INBOX") -> dict:
    """Ajoute une boîte, ou met à jour celle qui porte déjà cette adresse."""
    with connect() as conn:
        conn.execute(
            "INSERT INTO mail_accounts(user, password, host, folder) VALUES(?, ?, ?, ?) "
            "ON CONFLICT(user) DO UPDATE SET password = excluded.password, host = excluded.host, "
            "folder = excluded.folder, last_error = NULL",
            (user, password, host, folder or "INBOX"),
        )
        return dict(conn.execute("SELECT * FROM mail_accounts WHERE user = ?", (user,)).fetchone())


def update_mail_account(account_id: int, fields: dict) -> None:
    assignments = ", ".join(f"{k} = ?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE mail_accounts SET {assignments} WHERE id = ?", (*fields.values(), account_id))


def delete_mail_account(account_id: int) -> bool:
    with connect() as conn:
        return conn.execute("DELETE FROM mail_accounts WHERE id = ?", (account_id,)).rowcount > 0


# ---------- réglages ----------
DEFAULTS = {
    "discord_webhook": lambda: os.environ.get("DISCORD_WEBHOOK_URL", ""),
    "laposte_api_key": lambda: os.environ.get("LAPOSTE_API_KEY", ""),
    "poll_minutes": lambda: "30",
    "stale_days": lambda: "5",
    "notify_events": lambda: "1",
    "track17_api_key": lambda: os.environ.get("TRACK17_API_KEY", ""),
    "imap_host": lambda: os.environ.get("IMAP_HOST", ""),
    "imap_user": lambda: os.environ.get("IMAP_USER", ""),
    "imap_password": lambda: os.environ.get("IMAP_PASSWORD", ""),
    "imap_folder": lambda: os.environ.get("IMAP_FOLDER", "INBOX"),
    "imap_last_uid": lambda: "",
    "archive_days": lambda: "7",
    "session_secret": lambda: "",
    "vapid_private_key": lambda: "",
    "amazon_cookies": lambda: os.environ.get("AMAZON_COOKIES", ""),
    "amazon_domain": lambda: os.environ.get("AMAZON_DOMAIN", "amazon.fr"),
    "amazon_last_sync": lambda: "",
    "amazon_error": lambda: "",
    "amazon_hour": lambda: os.environ.get("AMAZON_HOUR", "10"),  # -1 : pas de synchronisation automatique
    "amazon_auto_day": lambda: "",
}


def get_setting(key: str) -> str:
    with connect() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else DEFAULTS[key]()


def set_setting(key: str, value: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


# ---------- colis ----------
def _with_events(conn, row) -> dict:
    package = dict(row)
    package["archived"] = bool(package["archived"])
    package["events"] = [
        dict(e)
        for e in conn.execute(
            "SELECT id, date, label, status, source FROM events WHERE package_id = ? ORDER BY date DESC, id DESC",
            (package["id"],),
        )
    ]
    return package


def list_packages() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM packages ORDER BY archived, updated_at DESC").fetchall()
        return [_with_events(conn, r) for r in rows]


def get_package(package_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM packages WHERE id = ?", (package_id,)).fetchone()
        return _with_events(conn, row) if row else None


def create_package(fields: dict) -> dict:
    stamp = now()
    fields = {**fields, "created_at": stamp, "updated_at": stamp}
    columns = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    with connect() as conn:
        cursor = conn.execute(f"INSERT INTO packages({columns}) VALUES({marks})", tuple(fields.values()))
        package_id = cursor.lastrowid
    return get_package(package_id)


def update_package(package_id: int, fields: dict, touch: bool = True) -> None:
    if touch:
        fields = {**fields, "updated_at": now()}
    if not fields:
        return
    assignments = ", ".join(f"{k} = ?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE packages SET {assignments} WHERE id = ?", (*fields.values(), package_id))


def delete_package(package_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM packages WHERE id = ?", (package_id,))


def add_event(package_id: int, label: str, status: str | None, source: str, date: str | None = None) -> bool:
    """Ajoute un événement ; renvoie False s'il existait déjà."""
    with connect() as conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO events(package_id, date, label, status, source) VALUES(?, ?, ?, ?, ?)",
            (package_id, date or now(), label, status, source),
        )
        return cursor.rowcount > 0
