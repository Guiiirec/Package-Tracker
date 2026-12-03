"""Rafraîchissement des colis et tâche de fond (suivi auto, e-mails, relances, archivage)."""
from __future__ import annotations

import logging
import re
import threading
from datetime import date, datetime, timedelta, timezone

from . import amazon, db, mailbox, notifier, providers
from .carriers import CARRIERS, carrier_from_number

log = logging.getLogger("tracker")
FINAL = ("delivered", "returned")
ORDER_ID = re.compile(r"^\d{3}-\d{7}-\d{7}$")  # numéro de commande, pas un numéro de suivi
_last_mail_check: datetime | None = None


def provider_for(package: dict, keys: dict | None = None) -> str | None:
    """Service qui peut suivre ce colis automatiquement, compte tenu des clés enregistrées."""
    number = package["tracking_number"]
    if not number or ORDER_ID.match(number):
        return None
    keys = keys or api_keys()
    postal = CARRIERS.get(package["carrier"], {}).get("auto") == "laposte" or carrier_from_number(number) in ("colissimo", "laposte")
    if postal and keys["laposte"]:
        return "laposte"
    return "17track" if keys["track17"] else None


def api_keys() -> dict:
    return {"laposte": db.get_setting("laposte_api_key"), "track17": db.get_setting("track17_api_key")}


def refresh(package_id: int) -> dict:
    """Interroge le transporteur ; renvoie {ok, message, changed}."""
    package = db.get_package(package_id)
    if not package:
        return {"ok": False, "message": "Colis introuvable.", "changed": False}
    keys = api_keys()
    provider = provider_for(package, keys)
    if not provider:
        return {"ok": False, "changed": False,
                "message": "Pas de suivi automatique pour ce colis : ajoutez une clé dans Automatisation ou changez le statut à la main."}

    number = package["tracking_number"]
    try:
        if provider == "laposte":
            result = providers.fetch_laposte(number, keys["laposte"])
        else:
            if not package["registered"]:
                providers.register_17track(number, keys["track17"])
                db.update_package(package_id, {"registered": 1}, touch=False)
            result = providers.fetch_17track(number, keys["track17"])
    except providers.TrackingError as exc:
        log.warning("Colis #%s (%s, %s) : %s", package_id, provider, number, exc)
        db.update_package(package_id, {"last_checked_at": db.now(), "last_error": str(exc)}, touch=False)
        return {"ok": False, "message": str(exc), "changed": False}

    new_labels = [
        e["label"] for e in result.events
        if db.add_event(package_id, e["label"], e["status"], "auto", e["date"])
    ]
    fields: dict = {"last_checked_at": db.now(), "last_error": None}
    status_changed = bool(result.status and result.status != package["status"])
    if status_changed:
        fields["status"] = result.status
    if result.expected_date and result.expected_date != package["expected_date"]:
        fields["expected_date"] = result.expected_date
    changed = status_changed or bool(new_labels)
    log.info("Colis #%s (%s, %s) : %d événement(s) nouveau(x)%s", package_id, provider, number, len(new_labels),
             f", statut {package['status']} -> {result.status}" if status_changed else "")
    if changed:
        fields["stale_notified_at"] = None
    db.update_package(package_id, fields, touch=changed)

    if changed:
        updated = db.get_package(package_id)
        if status_changed:
            notifier.status_changed(updated, new_labels[-1] if new_labels else "")
        elif db.get_setting("notify_events") == "1":
            notifier.new_event(updated, new_labels[-1])
    return {"ok": True, "message": "Suivi mis à jour." if changed else "Rien de nouveau.", "changed": changed}


def _parse(stamp: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(stamp) if stamp else None
    except ValueError:
        return None


def tick(force_mail: bool = False) -> None:
    """Un passage de la tâche de fond."""
    global _last_mail_check
    now = datetime.now(timezone.utc)
    poll = timedelta(minutes=max(5, int(db.get_setting("poll_minutes") or 30)))
    stale_days = int(db.get_setting("stale_days") or 0)
    archive_days = int(db.get_setting("archive_days") or 0)
    keys = api_keys()

    if mailbox.configured() and (force_mail or _last_mail_check is None or now - _last_mail_check >= poll):
        _last_mail_check = now
        outcome = mailbox.check()
        if not outcome["ok"]:
            log.warning("Relève des e-mails : %s", outcome["message"])

    # Amazon : une seule fois par jour, vers l'heure choisie (10 h par défaut), pour ne pas faire sauter la session.
    outcome = amazon.auto_sync()
    if outcome and not outcome["ok"]:
        log.warning("Synchronisation Amazon : %s", outcome["message"])

    for package in db.list_packages():
        if package["archived"]:
            continue
        pid = package["id"]
        updated = _parse(package["updated_at"])

        if package["status"] in FINAL:
            if archive_days and updated and now - updated >= timedelta(days=archive_days):
                db.update_package(pid, {"archived": 1}, touch=False)
            continue

        if provider_for(package, keys):
            checked = _parse(package["last_checked_at"])
            if checked is None or now - checked >= poll:
                refresh(pid)
                package = db.get_package(pid) or package
                if package["status"] in FINAL:
                    continue
                updated = _parse(package["updated_at"])

        if package["expected_date"] == date.today().isoformat() and package["eta_notified_on"] != package["expected_date"]:
            notifier.due_today(package)
            db.update_package(pid, {"eta_notified_on": package["expected_date"]}, touch=False)

        if stale_days and updated and not package["stale_notified_at"] and now - updated >= timedelta(days=stale_days):
            notifier.stale(package, (now - updated).days)
            db.update_package(pid, {"stale_notified_at": db.now()}, touch=False)


def start_background(stop: threading.Event) -> threading.Thread:
    def loop() -> None:
        while not stop.wait(60):
            try:
                tick()
            except Exception:  # la tâche de fond ne doit jamais mourir
                log.exception("Erreur pendant la vérification des colis")

    thread = threading.Thread(target=loop, name="tracker-poller", daemon=True)
    thread.start()
    return thread
