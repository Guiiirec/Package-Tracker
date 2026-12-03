"""Détection du transporteur / marchand à partir d'un lien ou d'un numéro de suivi."""
from __future__ import annotations

import re
from urllib.parse import parse_qs, quote, urlparse

# auto = fournisseur de suivi automatique disponible pour ce transporteur
CARRIERS: dict[str, dict] = {
    "colissimo": {
        "name": "Colissimo", "color": "#F2A900", "auto": "laposte",
        "domains": ["colissimo.fr", "laposte.fr", "laposte.net"],
        "url": "https://www.laposte.fr/outils/suivre-vos-envois?code={n}",
    },
    "chronopost": {
        "name": "Chronopost", "color": "#0A6CD6", "auto": "laposte",
        "domains": ["chronopost.fr", "chronopost.com"],
        "url": "https://www.chronopost.fr/tracking-no-cms/suivi-page?listeNumerosLT={n}",
    },
    "laposte": {
        "name": "La Poste", "color": "#E8B500", "auto": "laposte",
        "domains": [],
        "url": "https://www.laposte.fr/outils/suivre-vos-envois?code={n}",
    },
    "amazon": {
        "name": "Amazon", "color": "#FF9900", "auto": None,
        "domains": ["amazon.fr", "amazon.com", "amazon.de", "amazon.es", "amazon.it",
                    "amazon.co.uk", "amazon.com.be", "amazon.nl", "amzn.eu", "amzn.to"],
        "url": "https://www.amazon.fr/gp/your-account/order-details?orderID={n}",
    },
    "fnac": {
        "name": "Fnac", "color": "#E1A400", "auto": None,
        "domains": ["fnac.com", "fnac.be", "fnac.ch"],
        "url": "https://secure.fnac.com/MyAccount/Order",
    },
    "darty": {"name": "Darty", "color": "#E2001A", "auto": None, "domains": ["darty.com"], "url": None},
    "cdiscount": {"name": "Cdiscount", "color": "#0B5FA5", "auto": None, "domains": ["cdiscount.com"], "url": None},
    "ups": {
        "name": "UPS", "color": "#6B4423", "auto": None, "domains": ["ups.com"],
        "url": "https://www.ups.com/track?loc=fr_FR&tracknum={n}",
    },
    "dhl": {
        "name": "DHL", "color": "#D40511", "auto": None, "domains": ["dhl.com", "dhl.fr", "dhl.de"],
        "url": "https://www.dhl.com/fr-fr/home/tracking.html?tracking-id={n}",
    },
    "fedex": {
        "name": "FedEx", "color": "#4D148C", "auto": None, "domains": ["fedex.com"],
        "url": "https://www.fedex.com/fedextrack/?trknbr={n}",
    },
    "dpd": {
        "name": "DPD", "color": "#DC0032", "auto": None, "domains": ["dpd.fr", "dpd.com", "dpdgroup.com"],
        "url": "https://trace.dpd.fr/fr/trace/{n}",
    },
    "gls": {
        "name": "GLS", "color": "#172B85", "auto": None, "domains": ["gls-group.com", "gls-group.eu", "gls-france.com"],
        "url": "https://gls-group.com/FR/fr/suivi-colis?match={n}",
    },
    "mondialrelay": {
        "name": "Mondial Relay", "color": "#96154A", "auto": None, "domains": ["mondialrelay.fr", "mondialrelay.com"],
        "url": "https://www.mondialrelay.fr/suivi-de-colis/?numeroExpedition={n}",
    },
    "relaiscolis": {
        "name": "Relais Colis", "color": "#00857D", "auto": None, "domains": ["relaiscolis.com"],
        "url": "https://www.relaiscolis.com/suivi-de-colis/index/tracking/?valeur={n}",
    },
    "colisprive": {
        "name": "Colis Privé", "color": "#0079C1", "auto": None, "domains": ["colisprive.com", "colisprive.fr"],
        "url": "https://www.colisprive.com/moncolis/pages/detailColis.aspx?numColis={n}",
    },
    "vinted": {"name": "Vinted", "color": "#007782", "auto": None, "domains": ["vinted.fr", "vinted.com"], "url": None},
    "aliexpress": {"name": "AliExpress", "color": "#E43225", "auto": None, "domains": ["aliexpress.com", "aliexpress.us"], "url": None},
    "zalando": {"name": "Zalando", "color": "#FF6900", "auto": None, "domains": ["zalando.fr", "zalando.com"], "url": None},
    "shein": {"name": "Shein", "color": "#222222", "auto": None, "domains": ["shein.com"], "url": None},
    "temu": {"name": "Temu", "color": "#FB7701", "auto": None, "domains": ["temu.com"], "url": None},
    "other": {"name": "Autre", "color": "#5B6B8C", "auto": None, "domains": [], "url": None},
}

# Motifs de numéros, du plus spécifique au plus ambigu.
NUMBER_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("ups", re.compile(r"^1Z[0-9A-Z]{16}$")),
    ("amazon", re.compile(r"^\d{3}-\d{7}-\d{7}$")),
    ("amazon", re.compile(r"^TBA\d{12}$")),
    ("colissimo", re.compile(r"^\d[A-Z]\d{11}$")),          # 6A12345678901
    ("colissimo", re.compile(r"^[A-Z]{2}\d{9}FR$")),        # CP123456789FR
    ("laposte", re.compile(r"^[A-Z]{2}\d{9}[A-Z]{2}$")),    # format postal international S10
    ("dhl", re.compile(r"^JJD\d{15,20}$")),
    ("dpd", re.compile(r"^\d{14}$")),
    ("gls", re.compile(r"^\d{11}$")),
    ("fedex", re.compile(r"^\d{15}$")),
    ("mondialrelay", re.compile(r"^(\d{8}|\d{10}|\d{12})$")),
]

QUERY_KEYS = [
    "code", "tracknum", "trknbr", "tracking-id", "trackingid", "trackingnumber", "tracking_number",
    "tracking", "listenumeroslt", "numeroexpedition", "match", "numcolis", "valeur",
    "orderid", "order_id", "ordernumber", "itemid", "shipmentid", "parcelnumber", "num", "id",
]

_GENERIC = re.compile(r"^[A-Z0-9][A-Z0-9-]{6,34}$")


def clean_number(value: str) -> str:
    return re.sub(r"[\s.]", "", value or "").upper()


def carrier_from_number(number: str) -> str | None:
    for key, pattern in NUMBER_PATTERNS:
        if pattern.match(number):
            return key
    return None


def carrier_from_host(host: str) -> str | None:
    host = host.lower().removeprefix("www.")
    for key, carrier in CARRIERS.items():
        for domain in carrier["domains"]:
            if host == domain or host.endswith("." + domain):
                return key
    return None


def build_url(carrier: str, number: str) -> str | None:
    template = CARRIERS.get(carrier, {}).get("url")
    if not template:
        return None
    return template.replace("{n}", quote(number, safe="")) if number else None


def safe_url(url: str | None) -> str | None:
    """N'accepte que des liens http(s) (jamais javascript:, data:, etc.)."""
    if not url:
        return None
    url = url.strip()
    parsed = urlparse(url)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return url
    return None


def _number_from_url(parsed) -> str:
    query = {k.lower(): v for k, v in parse_qs(parsed.query).items()}
    for key in QUERY_KEYS:
        for value in query.get(key, []):
            number = clean_number(value)
            if _GENERIC.match(number) and any(c.isdigit() for c in number):
                return number
    for segment in reversed([s for s in parsed.path.split("/") if s]):
        number = clean_number(segment)
        if carrier_from_number(number):
            return number
    return ""


def detect(raw: str) -> dict:
    """Analyse une saisie libre (lien ou numéro) et renvoie ce qui a été reconnu."""
    raw = (raw or "").strip()
    result = {"carrier": "other", "tracking_number": "", "tracking_url": None, "recognized": False}
    if not raw:
        return _finish(result)

    candidate = raw if re.match(r"^https?://", raw, re.I) else None
    if not candidate and re.match(r"^[\w-]+(\.[\w-]+)+/", raw):
        candidate = "https://" + raw

    if candidate and safe_url(candidate):
        parsed = urlparse(candidate)
        number = _number_from_url(parsed)
        carrier = carrier_from_host(parsed.netloc.split(":")[0])
        if carrier is None and number:
            carrier = carrier_from_number(number)
        result.update(
            carrier=carrier or "other",
            tracking_number=number,
            tracking_url=candidate,
            recognized=carrier is not None,
        )
        if carrier is None:
            result["host"] = parsed.netloc.lower().removeprefix("www.")
        return _finish(result)

    number = clean_number(raw)
    carrier = carrier_from_number(number)
    result.update(
        carrier=carrier or "other",
        tracking_number=number,
        tracking_url=build_url(carrier, number) if carrier else None,
        recognized=carrier is not None,
    )
    return _finish(result)


def _finish(result: dict) -> dict:
    carrier = CARRIERS[result["carrier"]]
    result["carrier_name"] = result.pop("host", None) or carrier["name"]
    result["color"] = carrier["color"]
    result["auto"] = bool(carrier["auto"] and result["tracking_number"])
    return result


def public_list() -> list[dict]:
    return [
        {"key": key, "name": c["name"], "color": c["color"], "auto": bool(c["auto"])}
        for key, c in CARRIERS.items()
    ]
