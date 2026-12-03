"""Notifications Discord par webhook."""
from __future__ import annotations

import logging
import re
import time

import requests

from . import db, push

log = logging.getLogger("discord")

WEBHOOK_RE = re.compile(r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+$")

STATUSES = {
    "ordered": {"label": "Commande enregistrée", "emoji": "🧾", "color": 0x7A869A, "step": 0},
    "shipped": {"label": "Pris en charge", "emoji": "📦", "color": 0x3D7BFF, "step": 1},
    "in_transit": {"label": "En transit", "emoji": "🚚", "color": 0x3D7BFF, "step": 2},
    "out_for_delivery": {"label": "En cours de livraison", "emoji": "🛵", "color": 0xFF8A1F, "step": 3},
    "pickup": {"label": "Disponible en point de retrait", "emoji": "🏪", "color": 0xFF8A1F, "step": 3},
    "delivered": {"label": "Livré", "emoji": "✅", "color": 0x1FB86B, "step": 4},
    "problem": {"label": "Incident", "emoji": "⚠️", "color": 0xE5484D, "step": 2},
    "returned": {"label": "Retourné à l'expéditeur", "emoji": "↩️", "color": 0xE5484D, "step": 2},
}


def valid_webhook(url: str) -> bool:
    return bool(WEBHOOK_RE.match(url or ""))


def _progress(status: str) -> str:
    step = STATUSES.get(status, STATUSES["ordered"])["step"]
    return "".join("🟩" if i <= step else "⬜" for i in range(5))


def send(payload: dict, webhook: str | None = None) -> tuple[bool, str]:
    """Envoie un message ; renvoie (succès, détail), et l'écrit dans la console."""
    ok, detail = _send(payload, webhook)
    title = ((payload.get("embeds") or [{}])[0].get("title") or "")[:80]
    if ok:
        log.info("Message envoyé : %s", title)
    elif "Aucun webhook" not in detail:
        log.warning("Message non envoyé (%s) : %s", detail, title)
    return ok, detail


def _send(payload: dict, webhook: str | None = None) -> tuple[bool, str]:
    webhook = webhook or db.get_setting("discord_webhook")
    if not webhook:
        return False, "Aucun webhook Discord configuré."
    if not valid_webhook(webhook):
        return False, "L'adresse du webhook Discord n'est pas valide."
    payload = {"username": "Suivi de colis", **payload}
    for _ in range(2):
        try:
            response = requests.post(webhook, json=payload, timeout=10)
        except requests.RequestException as exc:
            return False, f"Discord est injoignable ({exc.__class__.__name__})."
        if response.status_code == 429:
            try:
                delay = float(response.json().get("retry_after", 1))
            except ValueError:
                delay = 1.0
            time.sleep(min(delay, 5))
            continue
        if response.status_code < 300:
            return True, "Envoyé."
        if response.status_code in (401, 404):
            return False, "Discord ne reconnaît pas ce webhook (supprimé ou incorrect)."
        return False, f"Discord a refusé le message (HTTP {response.status_code})."
    return False, "Discord limite les envois, réessayez dans un instant."


def _embed(package: dict, title: str, description: str = "", status: str | None = None) -> dict:
    status = status or package["status"]
    meta = STATUSES.get(status, STATUSES["ordered"])
    fields = [{"name": "Transporteur", "value": package["carrier_name"], "inline": True}]
    if package.get("tracking_number"):
        fields.append({"name": "N° de suivi", "value": f"`{package['tracking_number']}`", "inline": True})
    if package.get("expected_date") and status != "delivered":
        day = package["expected_date"]
        fields.append({"name": "Livraison prévue", "value": f"{day[8:10]}/{day[5:7]}/{day[0:4]}", "inline": True})
    embed = {
        "title": f"{meta['emoji']} {title}"[:256],
        "description": f"{description}\n\n{_progress(status)}  **{meta['label']}**".strip()[:4000],
        "color": meta["color"],
        "fields": fields,
        "footer": {"text": package["title"][:200]},
    }
    if package.get("tracking_url"):
        embed["url"] = package["tracking_url"]
    return {"embeds": [embed]}


def _announce(package: dict, title: str, description: str = "", status: str | None = None) -> None:
    """Prévient partout : le navigateur (via la liste des notifications) et Discord."""
    status = status or package["status"]
    label = STATUSES.get(status, STATUSES["ordered"])["label"]
    body = (description or label)[:300]
    notice_id = db.add_notice(title[:200], body, status, package.get("id"))
    push.broadcast_async({"id": notice_id, "title": title[:200], "body": body})
    send(_embed(package, title, description, status))


def package_added(package: dict) -> None:
    _announce(package, f"Nouveau suivi : {package['title']}", "Le colis est maintenant suivi.")


def status_changed(package: dict, detail: str = "") -> None:
    meta = STATUSES.get(package["status"], STATUSES["ordered"])
    _announce(package, f"{package['title']} : {meta['label']}", detail)


def new_event(package: dict, label: str) -> None:
    _announce(package, package["title"], label)


def stale(package: dict, days: int) -> None:
    _announce(package, f"{package['title']} : aucune nouvelle depuis {days} jours",
              "Le suivi n'a pas bougé. Pensez à vérifier auprès du transporteur ou du vendeur.", "problem")


def due_today(package: dict) -> None:
    _announce(package, f"{package['title']} : livraison prévue aujourd'hui", "Gardez un œil sur la boîte aux lettres.")


def test(webhook: str | None = None) -> tuple[bool, str]:
    return send({"embeds": [{
        "title": "🔔 Notifications activées",
        "description": "Ce salon recevra les mises à jour de vos colis.\n\n🟩🟩🟩⬜⬜  **Exemple : En transit**",
        "color": 0x3D7BFF,
    }]}, webhook)
