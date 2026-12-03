"""Suivi automatique via l'API officielle La Poste « Suivi v2 » (Colissimo, Chronopost, La Poste)."""
from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import quote

import requests

LAPOSTE_URL = "https://api.laposte.fr/suivi/v2/idships/{number}"

# Codes événement La Poste -> statut interne
LAPOSTE_CODES = {
    "DR1": "ordered",
    "PC1": "shipped", "PC2": "shipped",
    "ET1": "in_transit", "ET2": "in_transit", "ET3": "in_transit", "ET4": "in_transit",
    "EP1": "in_transit", "DO1": "in_transit", "DO2": "in_transit", "DO3": "in_transit",
    "MD2": "out_for_delivery",
    "AG1": "pickup",
    "DI1": "delivered",
    "DI2": "returned", "RE1": "returned",
    "PB1": "problem", "PB2": "problem", "ND1": "problem",
}


class TrackingError(Exception):
    """Erreur lisible par l'utilisateur."""


@dataclass
class TrackingResult:
    status: str | None = None
    expected_date: str | None = None
    events: list[dict] = field(default_factory=list)  # {date, label, status}


def fetch_laposte(number: str, api_key: str) -> TrackingResult:
    try:
        response = requests.get(
            LAPOSTE_URL.format(number=quote(number, safe="")),
            params={"lang": "fr_FR"},
            headers={"X-Okapi-Key": api_key, "Accept": "application/json"},
            timeout=15,
        )
    except requests.RequestException as exc:
        raise TrackingError(f"La Poste est injoignable ({exc.__class__.__name__}).") from exc

    if response.status_code in (401, 403):
        raise TrackingError("Clé API La Poste refusée. Vérifiez-la dans les réglages.")
    if response.status_code == 404:
        raise TrackingError("Numéro inconnu de La Poste pour l'instant (colis pas encore pris en charge ?).")
    if response.status_code == 400:
        raise TrackingError("Numéro de suivi invalide pour La Poste.")
    if response.status_code == 429:
        raise TrackingError("Quota de l'API La Poste atteint, nouvel essai plus tard.")
    if response.status_code >= 400:
        raise TrackingError(f"Erreur La Poste (HTTP {response.status_code}).")

    try:
        shipment = response.json().get("shipment") or {}
    except ValueError as exc:
        raise TrackingError("Réponse La Poste illisible.") from exc
    return parse_laposte(shipment)


def parse_laposte(shipment: dict) -> TrackingResult:
    result = TrackingResult()
    for event in shipment.get("event") or []:
        date, label = event.get("date"), (event.get("label") or "").strip()
        if not date or not label:
            continue
        result.events.append({"date": date, "label": label, "status": LAPOSTE_CODES.get(event.get("code"))})
    result.events.sort(key=lambda e: e["date"])

    for event in reversed(result.events):
        if event["status"]:
            result.status = event["status"]
            break
    if shipment.get("isFinal") and result.status not in ("returned", "problem"):
        result.status = "delivered"

    estimate = shipment.get("estimDate") or shipment.get("deliveryDate")
    if estimate and result.status != "delivered":
        result.expected_date = str(estimate)[:10]
    return result


# ---------- 17TRACK : suivi universel (UPS, DHL, DPD, GLS, Mondial Relay, Amazon Logistics…) ----------
T17_URL = "https://api.17track.net/track/v2.2/"
T17_ALREADY_REGISTERED = -18019901

T17_STATUS = {
    "InfoReceived": "ordered", "InTransit": "in_transit", "AvailableForPickup": "pickup",
    "OutForDelivery": "out_for_delivery", "DeliveryFailure": "problem", "Delivered": "delivered",
    "Exception": "problem", "Expired": "problem",
}
T17_STAGE = {
    "InfoReceived": "ordered", "PickedUp": "shipped", "Departure": "in_transit", "Arrival": "in_transit",
    "AvailableForPickup": "pickup", "OutForDelivery": "out_for_delivery", "Delivered": "delivered",
    "Returning": "returned", "Returned": "returned",
}


def _t17(path: str, key: str, number: str) -> dict:
    try:
        response = requests.post(T17_URL + path, json=[{"number": number}], headers={"17token": key}, timeout=20)
    except requests.RequestException as exc:
        raise TrackingError(f"17TRACK est injoignable ({exc.__class__.__name__}).") from exc
    if response.status_code in (401, 403):
        raise TrackingError("Clé 17TRACK refusée. Vérifiez-la dans Automatisation.")
    if response.status_code == 429:
        raise TrackingError("Quota 17TRACK atteint, nouvel essai plus tard.")
    try:
        body = response.json()
    except ValueError as exc:
        raise TrackingError(f"Réponse 17TRACK illisible (HTTP {response.status_code}).") from exc
    if body.get("code") != 0:
        raise TrackingError(f"17TRACK a refusé la demande (code {body.get('code')}).")
    return body.get("data") or {}


def register_17track(number: str, key: str) -> None:
    """Déclare le numéro à 17TRACK (une fois par colis, compte dans le quota)."""
    for item in _t17("register", key, number).get("rejected") or []:
        error = item.get("error") or {}
        if error.get("code") != T17_ALREADY_REGISTERED:
            raise TrackingError(f"17TRACK ne reconnaît pas ce numéro ({error.get('message') or error.get('code')}).")


def fetch_17track(number: str, key: str) -> TrackingResult:
    accepted = _t17("gettrackinfo", key, number).get("accepted") or []
    if not accepted:
        return TrackingResult()
    return parse_17track(accepted[0].get("track_info") or {})


def parse_17track(info: dict) -> TrackingResult:
    result = TrackingResult()
    for provider in (info.get("tracking") or {}).get("providers") or []:
        for event in provider.get("events") or []:
            date = event.get("time_iso") or event.get("time_utc")
            label = (event.get("description") or "").strip()
            if not date or not label:
                continue
            if event.get("location"):
                label = f"{label} · {event['location']}"
            result.events.append({"date": date, "label": label[:300], "status": T17_STAGE.get(event.get("stage"))})
    result.events.sort(key=lambda e: e["date"])

    latest = info.get("latest_status") or {}
    sub = latest.get("sub_status") or ""
    if "Return" in sub:
        result.status = "returned"
    elif sub == "InTransit_PickedUp":
        result.status = "shipped"
    else:
        result.status = T17_STATUS.get(latest.get("status"))

    estimate = ((info.get("time_metrics") or {}).get("estimated_delivery_date") or {})
    day = estimate.get("to") or estimate.get("from")
    if day and result.status != "delivered":
        result.expected_date = str(day)[:10]
    return result
