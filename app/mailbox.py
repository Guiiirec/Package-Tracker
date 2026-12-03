"""Lecture des e-mails d'expédition (Amazon, Fnac, boutiques, transporteurs) pour suivre les colis sans rien saisir."""
from __future__ import annotations

import email
import email.policy
import email.utils
import html
import imaplib
import logging
import re
import unicodedata
from datetime import datetime, timedelta, timezone

from . import carriers, db, notifier

log = logging.getLogger("mail")

# Domaines d'expéditeurs qui ne sont pas ceux du site web du transporteur.
MAIL_DOMAINS = {"laposte.info": "colissimo", "notif-colissimo-laposte.info": "colissimo"}

IMAP_HOSTS = {
    "gmail.com": "imap.gmail.com", "googlemail.com": "imap.gmail.com",
    "outlook.com": "outlook.office365.com", "outlook.fr": "outlook.office365.com",
    "hotmail.com": "outlook.office365.com", "hotmail.fr": "outlook.office365.com", "live.fr": "outlook.office365.com",
    "yahoo.com": "imap.mail.yahoo.com", "yahoo.fr": "imap.mail.yahoo.com",
    "icloud.com": "imap.mail.me.com", "me.com": "imap.mail.me.com",
    "orange.fr": "imap.orange.fr", "wanadoo.fr": "imap.orange.fr", "free.fr": "imap.free.fr",
    "sfr.fr": "imap.sfr.fr", "laposte.net": "imap.laposte.net", "bbox.fr": "imap.bbox.fr",
}

# Du plus décisif au moins décisif ; testé sur le texte en minuscules sans accents.
RULES: list[tuple[str, list[str]]] = [
    ("problem", [r"\bretard", r"n.a pas pu etre livre", r"echec de (la )?livraison", r"\bincident\b",
                 r"delivery (attempt )?failed", r"tentative de livraison"]),
    ("delivered", [r"\b(a|ont) (bien )?ete (livre|remis|distribue)", r"^livre\b", r"\bcolis (est )?livre\b",
                   r"\bcommande (est |a ete )?livree\b", r"\bhas been delivered\b", r"^delivered\b"]),
    ("out_for_delivery", [r"en cours de livraison", r"arrive(ra)? aujourd", r"livraison (prevue )?aujourd",
                          r"sera livre aujourd", r"out for delivery"]),
    ("pickup", [r"disponible (en|dans|au|a) (votre )?(point|relais|magasin|bureau|consigne|locker)",
                r"pret a etre retire", r"\ba retirer\b", r"vous attend", r"ready for pick ?up"]),
    ("shipped", [r"\bexpedie", r"\ben route\b", r"en cours d.acheminement", r"pris en charge",
                 r"remis au transporteur", r"\bshipped\b", r"a quitte"]),
    ("ordered", [r"confirmation de (votre |la )?commande", r"commande (est |a ete )?(confirmee|enregistree|validee)",
                 r"merci (pour|de) votre commande", r"order confirm"]),
]
RANK = {"ordered": 0, "shipped": 1, "in_transit": 2, "pickup": 3, "out_for_delivery": 3, "delivered": 4}

ORDER_ID = re.compile(r"\b\d{3}-\d{7}-\d{7}\b")
STRICT_NUMBERS = [
    ("ups", re.compile(r"\b1Z[0-9A-Z]{16}\b")),
    ("amazon", re.compile(r"\bTBA\d{12}\b")),
    ("colissimo", re.compile(r"\b\d[A-Z]\d{11}\b")),
    ("colissimo", re.compile(r"\b[A-Z]{2}\d{9}FR\b")),
    ("laposte", re.compile(r"\b[A-Z]{2}\d{9}[A-Z]{2}\b")),
]


def guess_host(address: str) -> str:
    return IMAP_HOSTS.get(address.rsplit("@", 1)[-1].lower(), "")


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c)).replace("’", "'")


def classify(text: str) -> str | None:
    text = _plain(text).strip()
    for status, patterns in RULES:
        if any(re.search(p, text) for p in patterns):
            return status
    return None


def _body(message) -> str:
    part = message.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        content = part.get_content()
    except (LookupError, ValueError):
        return ""
    if part.get_content_type() == "text/html":
        content = re.sub(r"(?is)<(script|style).*?</\1>", " ", content)
        content = html.unescape(re.sub(r"<[^>]+>", " ", content))
    return re.sub(r"\s+", " ", content)


def parse_message(raw: bytes) -> dict | None:
    """Extrait d'un e-mail ce qui concerne un colis ; None si ce n'est pas un e-mail de livraison."""
    message = email.message_from_bytes(raw, policy=email.policy.default)
    subject = re.sub(r"\s+", " ", str(message.get("Subject") or "")).strip()
    sender_name, sender = email.utils.parseaddr(str(message.get("From") or ""))
    domain = sender.rsplit("@", 1)[-1].lower()
    body = _body(message)

    carrier = carriers.carrier_from_host(domain)
    if carrier is None:
        carrier = next((c for d, c in MAIL_DOMAINS.items() if domain == d or domain.endswith("." + d)), None)
    status = classify(subject) or (classify(body[:600]) if carrier else None)
    if not status:
        return None

    text = f"{subject} {body}"
    number, number_carrier = "", None
    for key, pattern in STRICT_NUMBERS:
        found = pattern.search(text)
        if found:
            number, number_carrier = found.group(0), key
            break
    if not number and carrier:
        for candidate in re.findall(r"\b\d{8,15}\b", text):
            if carriers.carrier_from_number(candidate) == carrier:
                number, number_carrier = candidate, carrier
                break
    order = ORDER_ID.search(text)

    if carrier is None and not number:
        return None  # expéditeur inconnu et aucun numéro fiable : on ignore

    quoted = re.search(r"[«\"“]\s*(.{3,80}?)\s*[»\"”]", subject)
    try:
        date = email.utils.parsedate_to_datetime(str(message.get("Date"))).astimezone(timezone.utc)
    except (TypeError, ValueError):
        date = datetime.now(timezone.utc)

    return {
        "merchant": carrier, "merchant_name": carriers.CARRIERS[carrier]["name"] if carrier else (sender_name or domain),
        "status": status, "subject": subject[:300], "title": quoted.group(1) if quoted else "",
        "number": number, "number_carrier": number_carrier, "order": order.group(0) if order else "",
        "date": date.isoformat(timespec="seconds"),
    }


def apply(parsed: dict) -> str | None:
    """Reporte un e-mail sur les colis ; renvoie 'created', 'updated' ou None."""
    packages = [p for p in db.list_packages() if not p["archived"]]
    keys = {k for k in (parsed["number"], parsed["order"]) if k}
    package = next((p for p in packages if p["tracking_number"] in keys), None)
    if package is None and not parsed["order"] and parsed["merchant"]:
        same = [p for p in packages if p["carrier"] == parsed["merchant"] and p["status"] not in ("delivered", "returned")]
        package = same[0] if len(same) == 1 else None

    created = False
    if package is None:
        if parsed["status"] == "problem":
            return None
        carrier = parsed["merchant"] or parsed["number_carrier"] or "other"
        number = parsed["number"] or parsed["order"]
        name = parsed["merchant_name"]
        package = db.create_package({
            "title": (parsed["title"] or f"Commande {name}" + (f" {number[-7:]}" if number else ""))[:120],
            "carrier": carrier,
            "carrier_name": carriers.CARRIERS[carrier]["name"] if carrier != "other" else name[:60],
            "tracking_number": number,
            "tracking_url": carriers.build_url(parsed["number_carrier"] or carrier, number),
            "status": parsed["status"],
        })
        created = True
    elif parsed["number"] and package["tracking_number"] != parsed["number"]:
        # Le vendeur communique enfin le vrai numéro du transporteur : le colis devient suivable automatiquement.
        # On garde le vendeur comme nom, le numéro suffit à choisir le bon service de suivi.
        db.update_package(package["id"], {
            "tracking_number": parsed["number"], "registered": 0,
            "tracking_url": carriers.build_url(parsed["number_carrier"], parsed["number"]) or package["tracking_url"],
        })

    if not db.add_event(package["id"], parsed["subject"], parsed["status"], "mail", parsed["date"]):
        return None  # e-mail déjà pris en compte

    current = package["status"]
    advance = parsed["status"] == "problem" and current not in ("delivered", "returned")
    advance = advance or RANK.get(parsed["status"], -1) > RANK.get(current, 2)
    if created:
        notifier.package_added(db.get_package(package["id"]))
    elif advance:
        db.update_package(package["id"], {"status": parsed["status"], "stale_notified_at": None})
        notifier.status_changed(db.get_package(package["id"]), parsed["subject"])
    else:
        db.update_package(package["id"], {"stale_notified_at": None})
    return "created" if created else "updated"


def configured() -> bool:
    return bool(db.list_mail_accounts())


def _fail(message: str, created: int = 0, updated: int = 0) -> dict:
    return {"ok": False, "message": message, "created": created, "updated": updated}


def check_account(account: dict, full: bool = False) -> dict:
    """Relève une boîte ; renvoie {ok, message, created, updated}."""
    user = account["user"]
    host = account["host"] or guess_host(user)
    if not host:
        return _fail("Serveur de messagerie inconnu : indiquez le serveur IMAP.")

    created = updated = 0
    log.info("%s : connexion à %s%s", user, host, " (relecture complète, 30 jours)" if full else "")
    try:
        box = imaplib.IMAP4_SSL(host, 993, timeout=20)
    except OSError as exc:
        log.error("%s : serveur %s injoignable (%s: %s)", user, host, exc.__class__.__name__, exc)
        return _fail(f"Serveur {host} injoignable ({exc.__class__.__name__}).")
    try:
        try:
            box.login(user, account["password"])
        except imaplib.IMAP4.error as exc:
            log.error("%s : connexion refusée par %s (%s)", user, host, exc)
            return _fail("Connexion refusée. Utilisez un mot de passe d'application (Gmail, Yahoo, iCloud).")
        folder = account["folder"] or "INBOX"
        if box.select(f'"{folder}"', readonly=True)[0] != "OK":
            log.error("%s : dossier %r introuvable", user, folder)
            return _fail(f"Dossier « {folder} » introuvable.")

        last = int(account["last_uid"] or 0)
        if last and not full:
            criteria = f"UID {last + 1}:*"
        else:  # première relève : 14 jours ; relecture forcée : 30 jours, même les e-mails déjà lus
            since = (datetime.now(timezone.utc) - timedelta(days=30 if full else 14)).strftime("%d-%b-%Y")
            criteria = f"SINCE {since}"
        _, data = box.uid("search", None, criteria)
        uids = [int(u) for u in (data[0] or b"").split() if full or int(u) > last][-300:]
        log.info("%s : %d e-mail(s) à lire (critère %s)", user, len(uids), criteria)

        for uid in uids:
            _, parts = box.uid("fetch", str(uid), "(RFC822)")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
            if raw:
                parsed = parse_message(raw)
                outcome = apply(parsed) if parsed else None
                if parsed:
                    log.info("%s : e-mail %r (%s, %s) -> %s", user, parsed["subject"][:70], parsed["merchant_name"],
                             parsed["status"], outcome or "déjà pris en compte")
                else:
                    log.debug("%s : e-mail %s sans rapport avec une livraison", user, uid)
                created += outcome == "created"
                updated += outcome == "updated"
            last = max(last, uid)
        db.update_mail_account(account["id"], {"last_uid": last})
    except (imaplib.IMAP4.error, OSError) as exc:
        log.error("%s : lecture interrompue (%s: %s)", user, exc.__class__.__name__, exc)
        return _fail(f"Lecture interrompue ({exc.__class__.__name__}).", created, updated)
    finally:
        try:
            box.logout()
        except (imaplib.IMAP4.error, OSError):
            pass
    return {"ok": True, "message": "Boîte relevée.", "created": created, "updated": updated}


def check(account_id: int | None = None, full: bool = False) -> dict:
    """Relève toutes les boîtes (ou une seule) ; renvoie {ok, message, created, updated}."""
    accounts = [a for a in db.list_mail_accounts() if account_id in (None, a["id"])]
    if not accounts:
        return _fail("Aucune boîte mail reliée.")
    created = updated = 0
    failures = []
    for account in accounts:
        outcome = check_account(account, full)
        created += outcome["created"]
        updated += outcome["updated"]
        db.update_mail_account(account["id"], {
            "last_checked_at": db.now(), "last_error": None if outcome["ok"] else outcome["message"],
        })
        if not outcome["ok"]:
            failures.append(f"{account['user']} : {outcome['message']}")
    if failures:
        return _fail(failures[0], created, updated)
    count = "Boîte relevée" if len(accounts) == 1 else f"{len(accounts)} boîtes relevées"
    if created or updated:
        return {"ok": True, "message": f"{count} : {created} colis ajouté(s), {updated} mis à jour.",
                "created": created, "updated": updated}
    return {"ok": True, "message": f"{count} : aucun nouvel e-mail de livraison.", "created": 0, "updated": 0}
