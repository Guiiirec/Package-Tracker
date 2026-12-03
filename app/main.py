"""API et service de l'interface."""
from __future__ import annotations

import logging
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import amazon, auth, logs, carriers, db, mailbox, notifier, push, tracker, updater

STATIC = Path(__file__).resolve().parent.parent / "static"


def _load_env() -> None:
    env = Path(__file__).resolve().parent.parent / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


@asynccontextmanager
async def lifespan(_: FastAPI):
    _load_env()
    logs.setup()
    db.init()
    _startup_summary()
    stop = threading.Event()
    if os.environ.get("TRACKER_NO_POLL") != "1":
        tracker.start_background(stop)
    yield
    stop.set()


app = FastAPI(title="Suivi de colis", lifespan=lifespan)
log = logging.getLogger("site")


def _startup_summary() -> None:
    log.info("Discord : %s | boîtes mail : %d | Amazon : %s | 17TRACK : %s | La Poste : %s | mot de passe du site : %s",
             "relié" if db.get_setting("discord_webhook") else "non relié", len(db.list_mail_accounts()),
             f"relié ({amazon.domain()})" if amazon.configured() else "non relié",
             "oui" if db.get_setting("track17_api_key") else "non", "oui" if db.get_setting("laposte_api_key") else "non",
             "oui" if auth.enabled() else "non")


@app.exception_handler(HTTPException)
async def log_http_errors(request: Request, exc: HTTPException):
    if exc.status_code >= 400 and exc.status_code != 401:
        log.warning("%s %s -> %s : %s", request.method, request.url.path, exc.status_code, exc.detail)
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=getattr(exc, "headers", None))


@app.exception_handler(RequestValidationError)
async def log_validation_errors(request: Request, exc: RequestValidationError):
    fields = ", ".join(".".join(str(p) for p in e.get("loc", [])[1:]) or "?" for e in exc.errors())
    log.warning("%s %s -> 422 : champ(s) refusé(s) : %s", request.method, request.url.path, fields)
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(Exception)
async def log_crashes(request: Request, exc: Exception):
    log.exception("%s %s : erreur inattendue", request.method, request.url.path)
    return JSONResponse({"detail": f"Erreur interne du site ({exc.__class__.__name__}). Détails dans la console du serveur."},
                        status_code=500)


OPEN_PATHS = ("/login", "/api/login", "/static/", "/manifest.webmanifest")


@app.middleware("http")
async def session_gate(request: Request, call_next):
    """Si APP_PASSWORD est défini, tout le site passe par la page de connexion."""
    path = request.url.path
    if auth.enabled() and not path.startswith(OPEN_PATHS) and not auth.valid_token(request.cookies.get(auth.COOKIE)):
        if path.startswith("/api/"):
            return JSONResponse({"detail": "Connexion requise."}, status_code=401)
        return RedirectResponse("/login", status_code=303)
    push.current_device.set(request.headers.get("x-device", "")[:64])
    response = await call_next(request)
    if path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"  # toujours revalider : une mise à jour se voit tout de suite
    return response


# ---------- modèles ----------
class PushKeys(BaseModel):
    p256dh: str = Field(..., min_length=20, max_length=200)
    auth: str = Field(..., min_length=10, max_length=100)


class PushIn(BaseModel):
    endpoint: str = Field(..., max_length=1000)
    keys: Optional[PushKeys] = None


class PackageIn(BaseModel):
    input: str = Field("", max_length=2000)
    title: str = Field("", max_length=120)
    carrier: Optional[str] = None
    expected_date: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    notes: str = Field("", max_length=2000)


class PackagePatch(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=120)
    status: Optional[str] = None
    carrier: Optional[str] = None
    tracking_number: Optional[str] = Field(None, max_length=60)
    tracking_url: Optional[str] = Field(None, max_length=2000)
    expected_date: Optional[str] = Field(None, pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    notes: Optional[str] = Field(None, max_length=2000)
    archived: Optional[bool] = None


class EventIn(BaseModel):
    label: str = Field(..., min_length=1, max_length=300)


class SettingsIn(BaseModel):
    discord_webhook: Optional[str] = Field(None, max_length=300)
    laposte_api_key: Optional[str] = Field(None, max_length=200)
    poll_minutes: Optional[int] = Field(None, ge=5, le=1440)
    stale_days: Optional[int] = Field(None, ge=0, le=90)
    notify_events: Optional[bool] = None
    track17_api_key: Optional[str] = Field(None, max_length=200)
    amazon_cookies: Optional[str] = Field(None, max_length=20000)
    amazon_domain: Optional[str] = Field(None, max_length=40)
    amazon_hour: Optional[int] = Field(None, ge=-1, le=23)
    archive_days: Optional[int] = Field(None, ge=0, le=365)


class MailAccountIn(BaseModel):
    user: str = Field(..., min_length=3, max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(..., min_length=1, max_length=200)
    host: str = Field("", max_length=200)
    folder: str = Field("INBOX", max_length=100)


class LoginIn(BaseModel):
    password: str = Field("", max_length=200)


def _account(account: dict) -> dict:
    return {
        "id": account["id"], "user": account["user"], "folder": account["folder"],
        "host": account["host"] or mailbox.guess_host(account["user"]),
        "last_checked_at": account["last_checked_at"], "last_error": account["last_error"],
    }


def _public(package: dict) -> dict:
    meta = carriers.CARRIERS.get(package["carrier"], carriers.CARRIERS["other"])
    auto = bool(tracker.provider_for(package))
    if auto:
        mode = "api"
    elif (package.get("source_ref") or "").startswith("amazon:") and amazon.configured():
        mode = "amazon"
    else:
        mode = "mail" if mailbox.configured() else None
    return {**package, "color": meta["color"], "auto": auto, "auto_mode": mode}


def _require(package_id: int) -> dict:
    package = db.get_package(package_id)
    if not package:
        raise HTTPException(404, "Colis introuvable.")
    return package


def _mask(secret: str) -> str:
    return ("•" * 8 + secret[-4:]) if secret else ""


def _settings() -> dict:
    return {
        "discord_webhook_set": bool(db.get_setting("discord_webhook")),
        "discord_webhook_hint": _mask(db.get_setting("discord_webhook")),
        "laposte_api_key_set": bool(db.get_setting("laposte_api_key")),
        "laposte_api_key_hint": _mask(db.get_setting("laposte_api_key")),
        "poll_minutes": int(db.get_setting("poll_minutes")),
        "stale_days": int(db.get_setting("stale_days")),
        "notify_events": db.get_setting("notify_events") == "1",
        "track17_api_key_set": bool(db.get_setting("track17_api_key")),
        "amazon_set": amazon.configured(),
        "amazon_domain": amazon.domain(),
        "amazon_last_sync": db.get_setting("amazon_last_sync"),
        "amazon_error": db.get_setting("amazon_error"),
        "amazon_hour": amazon.auto_hour() if amazon.auto_hour() is not None else -1,
        "amazon_next": (lambda n: n.isoformat() if n else "")(amazon.next_auto()),
        "track17_api_key_hint": _mask(db.get_setting("track17_api_key")),
        "mail_count": len(db.list_mail_accounts()),
        "auth_enabled": auth.enabled(),
        "push_devices": len(db.list_push_subscriptions()),
        "version": updater.current()[:7],
        "auto_update": updater.enabled(),
        "archive_days": int(db.get_setting("archive_days")),
    }


# ---------- routes ----------
@app.get("/api/meta")
def meta():
    return {"carriers": carriers.public_list(), "statuses": notifier.STATUSES}


@app.get("/api/detect")
def detect(q: str = ""):
    found = carriers.detect(q[:2000])
    number = found["tracking_number"]
    found["trackable"] = bool(number) and not tracker.ORDER_ID.match(number)
    found["auto"] = bool(tracker.provider_for({"tracking_number": number, "carrier": found["carrier"]}))
    return found


@app.get("/api/packages")
def list_packages():
    return [_public(p) for p in db.list_packages()]


@app.post("/api/packages", status_code=201)
def create_package(body: PackageIn):
    found = carriers.detect(body.input)
    if not found["tracking_number"] and not found["tracking_url"] and not body.title.strip():
        raise HTTPException(422, "Collez un lien, un numéro de suivi, ou donnez au moins un nom au colis.")

    carrier, carrier_name, url = found["carrier"], found["carrier_name"], found["tracking_url"]
    if body.carrier and body.carrier in carriers.CARRIERS and body.carrier != carrier:
        carrier = body.carrier
        carrier_name = carriers.CARRIERS[carrier]["name"]
        if not (url and body.input.strip().lower().startswith("http")):
            url = carriers.build_url(carrier, found["tracking_number"])

    title = body.title.strip() or (
        f"{carrier_name} {found['tracking_number'][-6:]}" if found["tracking_number"] else f"Colis {carrier_name}"
    )
    package = db.create_package({
        "title": title, "carrier": carrier, "carrier_name": carrier_name,
        "tracking_number": found["tracking_number"], "tracking_url": carriers.safe_url(url),
        "expected_date": body.expected_date, "notes": body.notes.strip(),
    })
    db.add_event(package["id"], "Suivi créé", "ordered", "manual")
    notifier.package_added(package)
    if tracker.provider_for(package):
        tracker.refresh(package["id"])
    return _public(db.get_package(package["id"]))


@app.patch("/api/packages/{package_id}")
def patch_package(package_id: int, body: PackagePatch):
    package = _require(package_id)
    fields = body.model_dump(exclude_unset=True)

    if "status" in fields and fields["status"] not in notifier.STATUSES:
        raise HTTPException(422, "Statut inconnu.")
    if "carrier" in fields:
        if fields["carrier"] not in carriers.CARRIERS:
            raise HTTPException(422, "Transporteur inconnu.")
        if fields["carrier"] != package["carrier"]:
            fields["carrier_name"] = carriers.CARRIERS[fields["carrier"]]["name"]
        else:
            fields.pop("carrier")
    if "tracking_number" in fields:
        fields["tracking_number"] = carriers.clean_number(fields["tracking_number"] or "")
    if "tracking_url" in fields:
        raw = (fields["tracking_url"] or "").strip()
        fields["tracking_url"] = carriers.safe_url(raw)
        if raw and not fields["tracking_url"]:
            raise HTTPException(422, "Le lien doit commencer par http:// ou https://.")
    if "expected_date" in fields:
        fields["expected_date"] = fields["expected_date"] or None
        fields["eta_notified_on"] = None
    if "archived" in fields:
        fields["archived"] = int(fields["archived"])

    status_changed = "status" in fields and fields["status"] != package["status"]
    if status_changed:
        fields["stale_notified_at"] = None
    db.update_package(package_id, fields)
    if status_changed:
        db.add_event(package_id, notifier.STATUSES[fields["status"]]["label"], fields["status"], "manual")
        notifier.status_changed(db.get_package(package_id))
    return _public(db.get_package(package_id))


@app.delete("/api/packages/{package_id}", status_code=204)
def delete_package(package_id: int):
    _require(package_id)
    db.delete_package(package_id)


@app.post("/api/packages/{package_id}/events")
def add_event(package_id: int, body: EventIn):
    _require(package_id)
    label = body.label.strip()
    if not label:
        raise HTTPException(422, "Écrivez une note.")
    db.add_event(package_id, label, None, "manual")
    db.update_package(package_id, {"stale_notified_at": None})
    package = db.get_package(package_id)
    if db.get_setting("notify_events") == "1":
        notifier.new_event(package, label)
    return _public(package)


@app.post("/api/packages/{package_id}/refresh")
def refresh_package(package_id: int):
    _require(package_id)
    outcome = tracker.refresh(package_id)
    return {**outcome, "package": _public(db.get_package(package_id))}


@app.post("/api/refresh")
def refresh_all():
    checked = updated = 0
    errors: list[str] = []
    # Amazon n'est pas interrogé ici : une fois par jour suffit (ou le bouton « Synchroniser maintenant »).
    if mailbox.configured():
        outcome = mailbox.check()
        checked += 1
        updated += outcome["created"] + outcome["updated"]
        if not outcome["ok"]:
            errors.append(outcome["message"])
    for package in db.list_packages():
        if package["archived"] or package["status"] in tracker.FINAL or not tracker.provider_for(package):
            continue
        checked += 1
        outcome = tracker.refresh(package["id"])
        updated += outcome["changed"]
        if not outcome["ok"] and outcome["message"] not in errors:
            errors.append(outcome["message"])
    return {"checked": checked, "updated": updated, "errors": errors}


@app.get("/api/settings")
def get_settings():
    return _settings()


@app.put("/api/settings")
def put_settings(body: SettingsIn):
    fields = body.model_dump(exclude_unset=True)
    if "discord_webhook" in fields:
        webhook = (fields["discord_webhook"] or "").strip()
        if webhook and not notifier.valid_webhook(webhook):
            raise HTTPException(422, "Ce lien n'est pas un webhook Discord. Il ressemble à https://discord.com/api/webhooks/…")
        db.set_setting("discord_webhook", webhook)
    if "laposte_api_key" in fields:
        db.set_setting("laposte_api_key", (fields["laposte_api_key"] or "").strip())
    if "amazon_domain" in fields:
        if fields["amazon_domain"] not in amazon.DOMAINS:
            raise HTTPException(422, "Site Amazon inconnu.")
        db.set_setting("amazon_domain", fields["amazon_domain"])
    if fields.get("amazon_hour") is not None:
        db.set_setting("amazon_hour", str(fields["amazon_hour"]))
    if "amazon_cookies" in fields:
        cookies = amazon.clean_cookies(fields["amazon_cookies"] or "")
        if cookies and "=" not in cookies:
            raise HTTPException(422, "Ce texte ne ressemble pas à des cookies : copiez toute la valeur de « cookie ».")
        db.set_setting("amazon_cookies", cookies)
        db.set_setting("amazon_error", "")
    if "track17_api_key" in fields:
        db.set_setting("track17_api_key", (fields["track17_api_key"] or "").strip())
    for key in ("poll_minutes", "stale_days", "archive_days"):
        if fields.get(key) is not None:
            db.set_setting(key, str(fields[key]))
    if fields.get("notify_events") is not None:
        db.set_setting("notify_events", "1" if fields["notify_events"] else "0")
    return _settings()


@app.post("/api/settings/test")
def test_webhook():
    ok, message = notifier.test()
    if not ok:
        raise HTTPException(400, message)
    return {"message": "Message de test envoyé sur Discord."}


# ---------- notifications du navigateur ----------
@app.get("/api/notices")
def notices(after: Optional[int] = None):
    """Sans `after`, renvoie seulement le dernier identifiant : le navigateur part de là."""
    latest = db.latest_notice_id()
    if after is None or after > latest:
        return {"latest": latest, "items": []}
    return {"latest": latest, "items": db.notices_after(after)}


@app.get("/api/push/key")
def push_key():
    return {"available": push.AVAILABLE, "key": push.public_key()}


@app.post("/api/push/subscribe")
def push_subscribe(body: PushIn, request: Request):
    if not push.AVAILABLE:
        raise HTTPException(400, "Le module « cryptography » n'est pas installé sur le serveur : pip install -r requirements.txt")
    if not body.keys or not push.allowed_endpoint(body.endpoint):
        raise HTTPException(422, "Ce navigateur utilise un service de notifications non reconnu.")
    db.save_push_subscription(body.endpoint, body.keys.p256dh, body.keys.auth, request.headers.get("x-device", "")[:64])
    return {"devices": len(db.list_push_subscriptions())}


@app.post("/api/push/unsubscribe")
def push_unsubscribe(body: PushIn):
    db.delete_push_subscription(body.endpoint)
    return {"devices": len(db.list_push_subscriptions())}


@app.post("/api/push/test")
def push_test():
    outcome = push.broadcast({"title": "Casque audio : En cours de livraison", "body": "Exemple de notification."})
    if not outcome["sent"]:
        raise HTTPException(400, "Aucun appareil n'a pu être joint. Réactivez les notifications sur cet appareil."
                            if outcome["failed"] else "Aucun appareil abonné.")
    return {"message": f"Notification envoyée à {outcome['sent']} appareil(s)."}


@app.get("/manifest.webmanifest")
def manifest():
    return JSONResponse({
        "name": "Colis en route", "short_name": "Colis", "start_url": "/", "display": "standalone",
        "background_color": "#e9edf3", "theme_color": "#e9edf3", "lang": "fr",
        "icons": [{"src": f"/static/icon-{size}.png", "sizes": f"{size}x{size}", "type": "image/png"} for size in (192, 512)],
    }, media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    return FileResponse(STATIC / "sw.js", media_type="application/javascript", headers={"Cache-Control": "no-cache"})


# ---------- compte Amazon ----------
@app.post("/api/amazon/sync")
def amazon_sync(full: bool = False):
    outcome = amazon.sync(full=full)
    if not outcome["ok"]:
        raise HTTPException(400, outcome["message"])
    return {"message": outcome["message"]}


# ---------- boîtes mail ----------
@app.get("/api/mail-accounts")
def list_mail_accounts():
    return [_account(a) for a in db.list_mail_accounts()]


@app.post("/api/mail-accounts", status_code=201)
def add_mail_account(body: MailAccountIn):
    user = body.user.strip().lower()
    host = body.host.strip()
    if not host and not mailbox.guess_host(user):
        raise HTTPException(422, "Serveur inconnu pour cette adresse : indiquez le serveur IMAP (par exemple imap.votre-fournisseur.fr).")
    account = db.add_mail_account(user, body.password, host, body.folder.strip() or "INBOX")
    outcome = mailbox.check(account["id"])
    account = next(a for a in db.list_mail_accounts() if a["id"] == account["id"])
    return {"account": _account(account), "ok": outcome["ok"], "message": outcome["message"]}


@app.delete("/api/mail-accounts/{account_id}", status_code=204)
def delete_mail_account(account_id: int):
    if not db.delete_mail_account(account_id):
        raise HTTPException(404, "Boîte mail introuvable.")


@app.post("/api/mail-accounts/check")
def check_mail_accounts(full: bool = False):
    outcome = mailbox.check(full=full)
    if not outcome["ok"]:
        raise HTTPException(400, outcome["message"])
    return {"message": outcome["message"]}


# ---------- connexion ----------
@app.post("/api/login")
def login(body: LoginIn, request: Request):
    client = request.client.host if request.client else "?"
    if auth.locked(client):
        raise HTTPException(429, "Trop d'essais. Réessayez dans quelques minutes.")
    if not auth.check_password(client, body.password):
        raise HTTPException(401, "Mot de passe incorrect.")
    response = JSONResponse({"ok": True})
    response.set_cookie(auth.COOKIE, auth.new_token(), max_age=auth.LIFETIME, httponly=True, samesite="lax",
                        secure=request.url.scheme == "https")
    return response


@app.post("/api/logout")
def logout():
    response = JSONResponse({"ok": True})
    response.delete_cookie(auth.COOKIE)
    return response


@app.get("/login")
def login_page(request: Request):
    if not auth.enabled() or auth.valid_token(request.cookies.get(auth.COOKIE)):
        return RedirectResponse("/", status_code=303)
    return _page("login.html")


def _asset_version() -> str:
    """Change dès qu'un fichier du site change : sert à contourner le cache du navigateur."""
    stamp = max(int(p.stat().st_mtime) for p in STATIC.iterdir() if p.is_file())
    return f"{stamp:x}"


def _page(name: str) -> HTMLResponse:
    html = (STATIC / name).read_text(encoding="utf-8")
    version = _asset_version()
    for asset in ("app.css", "app.js"):
        html = html.replace(f'"/static/{asset}"', f'"/static/{asset}?v={version}"')
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.get("/")
def index():
    return _page("index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
