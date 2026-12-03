"""Connecteur Amazon (expérimental) : lit « Vos commandes » avec la session du navigateur de l'utilisateur.

Amazon ne propose aucune API pour les particuliers. Plutôt que de stocker le mot de passe Amazon (et de buter
sur le captcha et le code de vérification), on réutilise les cookies d'une session ouverte dans le navigateur.
Les pages sont lues comme un navigateur le ferait ; si Amazon change leur structure, la lecture peut échouer.
"""
from __future__ import annotations

import logging
import re
import os
import random
from datetime import date, datetime, timedelta
from html import unescape as html_unescape
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlparse, urlunparse

import requests

from . import carriers, db, notifier

log = logging.getLogger("amazon")

DOMAINS = ("amazon.fr", "amazon.com.be", "amazon.de", "amazon.es", "amazon.it", "amazon.nl", "amazon.co.uk", "amazon.com")
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
MAX_TRACKING_PAGES = 8  # pages de suivi lues par synchronisation, pour rester discret
FULL_TRACKING_PAGES = 25  # récupération forcée
FULL_ORDER_PAGES = 5  # récupération forcée : jusqu'à 5 pages de 10 commandes

ORDER_CARD = ["div.order-card", "div.js-order-card", "div.order"]
SHIPMENT_BOX = ["[data-component='shipments'] .a-box", "div.shipment", "div.delivery-box"]
STATUS_TEXT = ["span.delivery-box__primary-text", ".yohtmlc-shipment-status-primaryText",
               "div.js-shipment-info-container div.a-row", ".od-status-message"]
ITEM_TITLE = ["[data-component='itemTitle']", ".yohtmlc-product-title", ".yohtmlc-item a.a-link-normal",
              "a[href*='/dp/']", "a[href*='/gp/product/']"]
TRACK_LINK = ["span.track-package-button a", "a[href*='ship-track']", "a[href*='/progress-tracker/package?']",
              "a[href*='/progress-tracker/package/ref=']"]
TRACKING_NUMBER = [".pt-delivery-card-trackingId", "[data-testid='tracking-id']"]
TRACKING_CARRIER = [".tracking-event-carrier-header", ".carrierRelatedInfo-mfn-providerTitle"]

ORDER_ID = re.compile(r"\b\d{3}-\d{7}-\d{7}\b")
ORDER_IN_LINK = re.compile(r"order_?id=(\d{3}-\d{7}-\d{7})", re.I)
MONTHS = {m: i for i, m in enumerate(
    ["janvier", "fevrier", "mars", "avril", "mai", "juin", "juillet", "aout", "septembre", "octobre", "novembre", "decembre"], 1)}
MONTHS.update({m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"], 1)})

# Du plus décisif au moins décisif, sur le texte en minuscules sans accents.
STATUS_RULES = [
    ("cancelled", [r"\bannul", r"\bcancel", r"\brembours", r"\brefund"]),
    ("returned", [r"\bretour (effectue|recu|accepte)", r"\breturn(ed| complete| received)"]),
    # Avant « expédié » : « Pas encore expédié » contient le mot.
    ("ordered", [r"\bpas encore expedie", r"\ben (cours de )?preparation", r"\bcommande (passee|confirmee)",
                 r"\bnot yet shipped", r"\bpreparing"]),
    ("problem", [r"\bretard", r"\bprobleme", r"\bechec", r"\bundeliverable", r"\bdelayed", r"\bnon livre"]),
    ("delivered", [r"^livre", r"\blivree?s? le\b", r"\bcolis livre", r"^delivered"]),
    ("pickup", [r"\bdisponible (pour|en|au|dans)", r"\bpret a (etre )?retir", r"\bready for pick"]),
    ("out_for_delivery", [r"\ben cours de livraison", r"\barrivee? aujourd", r"\blivraison aujourd",
                          r"\bout for delivery", r"\barriving today"]),
    ("shipped", [r"\barrivee?s? (prevue|demain|le|lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche)",
                 r"\blivraison (prevue|estimee)", r"\bexpedie", r"\ben cours d.acheminement", r"\ben transit",
                 r"\bshipped", r"\barriving", r"\bon the way"]),
]


class AmazonError(Exception):
    """Erreur lisible par l'utilisateur."""


def _plain(text: str) -> str:
    import unicodedata
    text = unicodedata.normalize("NFKD", (text or "").lower())
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).replace("’", "'").split())


def classify(text: str) -> str | None:
    text = _plain(text)
    for status, patterns in STATUS_RULES:
        if any(re.search(p, text) for p in patterns):
            return status
    return None


def expected_day(text: str, today: date | None = None) -> str | None:
    """« Arrivée prévue le 5 décembre », « Arrivée demain » -> date ISO."""
    today = today or date.today()
    text = _plain(text)
    if re.search(r"\b(aujourd'hui|today)\b", text):
        return today.isoformat()
    if re.search(r"\b(demain|tomorrow)\b", text):
        return (today + timedelta(days=1)).isoformat()
    found = re.search(r"\b(\d{1,2})(?:er)? (" + "|".join(MONTHS) + r")\b", text)
    if not found:
        return None
    day, month = int(found.group(1)), MONTHS[found.group(2)]
    try:
        candidate = date(today.year, month, day)
    except ValueError:
        return None
    if candidate < today - timedelta(days=60):  # « 3 janvier » lu en décembre : l'an prochain
        candidate = date(today.year + 1, month, day)
    return candidate.isoformat()


def soup(html: str):
    try:
        from bs4 import BeautifulSoup
    except ImportError as exc:  # le reste du site fonctionne sans ce module
        raise AmazonError("Module manquant sur le serveur : lancez « pip install -r requirements.txt ».") from exc
    if isinstance(html, str):
        # Les scripts JavaScript d'Amazon (plus de 150 Ko par commande) contiennent des chaînes comme "<script>"
        # que l'analyseur HTML de certaines versions de Python comprend de travers : il avale alors toute la
        # carte de commande. Ils ne servent à rien ici, on les vide avant l'analyse (comme le ferait un navigateur).
        html = SCRIPT_BLOCK.sub(_empty_js, html)
        # Le contenu des <template> serait ignoré par get_text() : Amazon y place parfois ses cartes de commande.
        html = re.sub(r"</?template\b[^>]*>", "", html, flags=re.I)
    return BeautifulSoup(html, "html.parser")


SCRIPT_BLOCK = re.compile(r"(<script\b[^>]*>)(.*?)(</script\s*>)", re.I | re.S)


def _empty_js(match) -> str:
    kind = re.search(r"""\btype\s*=\s*["']?([^"'\s>]+)""", match.group(1), re.I)
    if kind and kind.group(1).lower() not in JS_TYPES:
        return match.group(0)  # modèle HTML (text/template…) : gardé, il peut contenir la commande
    return match.group(1) + match.group(3)


# ---------- synchronisation automatique : une fois par jour ----------
def _zone():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(os.environ.get("TZ_SITE") or "Europe/Paris")
    except Exception:  # pas de base des fuseaux : heure du serveur
        return None


def local_now() -> datetime:
    zone = _zone()
    return datetime.now(zone) if zone else datetime.now()


def auto_hour() -> int | None:
    """Heure de la synchronisation automatique quotidienne, ou None si elle est désactivée."""
    try:
        hour = int(db.get_setting("amazon_hour"))
    except ValueError:
        return 10
    return hour if 0 <= hour <= 23 else None


def auto_time(day: date) -> datetime:
    """Heure du jour pour la synchronisation : l'heure choisie plus quelques minutes au hasard,
    différentes chaque jour, pour ne pas ressembler à un robot réglé à la seconde."""
    minute = random.Random(day.isoformat()).randint(0, 29)
    moment = datetime(day.year, day.month, day.day, auto_hour() or 0, minute)
    zone = _zone()
    return moment.replace(tzinfo=zone) if zone else moment


def auto_due(now: datetime | None = None) -> bool:
    if not configured() or auto_hour() is None:
        return False
    now = now or local_now()
    return db.get_setting("amazon_auto_day") != now.date().isoformat() and now >= auto_time(now.date())


def next_auto(now: datetime | None = None) -> datetime | None:
    if not configured() or auto_hour() is None:
        return None
    now = now or local_now()
    today = now.date()
    if db.get_setting("amazon_auto_day") != today.isoformat() and now < auto_time(today):
        return auto_time(today)
    return auto_time(today + timedelta(days=1))


def auto_sync() -> dict | None:
    """Appelée par la tâche de fond : synchronise une seule fois par jour, à l'heure choisie."""
    if not auto_due():
        return None
    db.set_setting("amazon_auto_day", local_now().date().isoformat())
    log.info("Synchronisation automatique quotidienne")
    outcome = sync()
    following = next_auto()
    if following:
        log.info("Prochaine synchronisation automatique : %s", following.strftime("%d/%m à %H:%M"))
    return outcome


# ---------- session ----------
def configured() -> bool:
    return bool(db.get_setting("amazon_cookies"))


def domain() -> str:
    value = db.get_setting("amazon_domain") or "amazon.fr"
    return value if value in DOMAINS else "amazon.fr"


def clean_cookies(raw: str) -> str:
    """Accepte la valeur collée telle quelle, avec ou sans « cookie: » devant."""
    raw = (raw or "").strip()
    raw = re.sub(r"^\s*cookie\s*:\s*", "", raw, flags=re.I)
    return " ".join(raw.split())


def _session() -> requests.Session:
    session = requests.Session()
    session.headers.update({
        "User-Agent": USER_AGENT, "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.6",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    })
    # Les cookies sont rattachés au domaine Amazon : ils ne partent jamais vers un autre site, même après redirection.
    for part in db.get_setting("amazon_cookies").split(";"):
        name, _, value = part.strip().partition("=")
        if name and value:
            session.cookies.set(name, value, domain="." + domain(), path="/")
    return session


def _get(session: requests.Session, url: str) -> "BeautifulSoup":
    """Page Amazon lisible. Si Amazon l'envoie chiffrée (déchiffrée par JavaScript dans le navigateur),
    on suit la redirection prévue pour les navigateurs sans JavaScript, qui donne la version en clair."""
    page, final = _fetch(session, url)
    if not _encrypted(page):
        return page
    target = _no_js_url(page, final)
    log.info("Page chiffrée par Amazon (%d bloc(s) csd-encrypted-sensitive) : version sans JavaScript -> %s",
             len(page.select(".csd-encrypted-sensitive")), _shown(target))
    plain, _ = _fetch(session, target)
    if _encrypted(plain):
        log.error("La version sans JavaScript est toujours chiffrée : Amazon ne laisse pas lire cette page")
    return plain


def _encrypted(page) -> bool:
    """Blocs chiffrés présents et rien de lisible : ni carte de commande avec numéro, ni numéro de suivi."""
    if page.select_one(".csd-encrypted-sensitive") is None:
        return False
    cards = page.select(",".join(ORDER_CARD))
    if any(_order_of(card) for card in cards):
        return False
    return cards != [] or not _text(_first(page, TRACKING_NUMBER))


def _no_js_url(page, current: str) -> str:
    """Adresse de la balise <noscript><meta http-equiv="refresh" content="0; url=…">, sinon disableCsd=no-js."""
    for meta in page.select("noscript meta[http-equiv], meta[http-equiv]"):
        if (meta.get("http-equiv") or "").lower() != "refresh":
            continue
        found = re.search(r"url\s*=\s*['\"]?([^'\">]+)", meta.get("content") or "", re.I)
        if found:
            target = urljoin(current, html_unescape(found.group(1).strip()))
            host = (urlparse(target).hostname or "").lower()
            if host == domain() or host.endswith("." + domain()):
                return target
    parts = urlparse(current)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "disableCsd"] + [("disableCsd", "no-js")]
    return urlunparse(parts._replace(query=urlencode(query)))


def _shown(url: str) -> str:
    parts = urlparse(url)
    return parts.path + ("?" + "&".join(sorted({k for k, _ in parse_qsl(parts.query)})) if parts.query else "")


def _fetch(session: requests.Session, url: str):
    shown = urlparse(url).path + ("?" + urlparse(url).query if urlparse(url).query else "")
    try:
        response = session.get(url, timeout=25)
    except requests.RequestException as exc:
        log.error("GET %s : Amazon injoignable (%s: %s)", shown, exc.__class__.__name__, exc)
        raise AmazonError(f"Amazon est injoignable ({exc.__class__.__name__}).") from exc
    final = response.url or url
    log.info("GET %s -> HTTP %s, %d octets, arrivé sur %s", shown, response.status_code, len(response.text or ""),
             urlparse(final).path)
    host = (urlparse(final).hostname or "").lower()
    if not (host == domain() or host.endswith("." + domain())):
        log.error("Redirection hors d'Amazon vers %s : arrêt", host)
        raise AmazonError("Amazon a redirigé vers un autre site : synchronisation arrêtée.")
    if "/ap/signin" in final or "/ap/mfa" in final or "/ap/cvf" in final:
        log.error("Amazon renvoie vers la page de connexion (%s) : cookies expirés, incomplets ou refusés",
                  urlparse(final).path)
        raise AmazonError("Session Amazon expirée ou refusée : recollez les cookies de votre navigateur.")
    page = soup(response.text)
    if "validateCaptcha" in final or page.select_one("form[action*='validateCaptcha']"):
        log.error("Amazon affiche un captcha : synchronisation impossible pour le moment")
        raise AmazonError("Amazon demande de résoudre un captcha. Ouvrez Amazon dans votre navigateur, "
                          "puis recollez les cookies dans quelques heures.")
    if response.status_code >= 400:
        log.error("Amazon a répondu HTTP %s (titre de la page : %r)", response.status_code, _title(page))
        raise AmazonError(f"Amazon a répondu HTTP {response.status_code}.")
    if page.select_one("form[name='signIn']"):
        log.error("La page contient le formulaire de connexion Amazon : cookies expirés, incomplets ou refusés")
        raise AmazonError("Session Amazon expirée ou refusée : recollez les cookies de votre navigateur.")
    return page, final


def _title(page) -> str:
    node = page.select_one("title")
    return " ".join(node.get_text(" ", strip=True).split())[:120] if node is not None else ""


def _snapshot(html_page, name: str) -> str:
    """Copie locale d'une page non comprise, pour diagnostiquer (reste sur le serveur)."""
    path = db.DB_PATH.parent / name
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(html_page), encoding="utf-8")
    except OSError:
        return ""
    return str(path)


def _first(node, selectors: list[str]):
    for selector in selectors:
        found = node.select_one(selector)
        if found is not None:
            return found
    return None


def _text(node) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node is not None else ""


# ---------- lecture des pages ----------
def _order_of(node) -> str:
    """Numéro de commande d'une carte : dans le texte, sinon dans un lien (orderID=…)."""
    found = ORDER_ID.search(_text(node))
    if found:
        return found.group(0)
    for link in node.select("a[href]"):
        found = ORDER_IN_LINK.search(link["href"])
        if found:
            return found.group(1)
    return ""


def _orders_in(node) -> set:
    ids = set(ORDER_ID.findall(_text(node)))
    ids.update(m.group(1) for a in node.select("a[href]") for m in [ORDER_IN_LINK.search(a["href"])] if m)
    return ids


def _cards_by_number(page) -> list:
    """Dernier recours : on part de chaque numéro de commande et on remonte jusqu'au plus grand bloc
    qui ne contient que cette commande-là. Indépendant des noms de classes d'Amazon."""
    starts = []
    for string in page.find_all(string=ORDER_ID):
        if string.parent is not None and string.parent.name not in ("script", "style"):
            starts.append(string.parent)
    starts += [a for a in page.select("a[href]") if ORDER_IN_LINK.search(a["href"])]
    cards, seen = [], set()
    for node in starts:
        order = _order_of(node)
        if not order or order in seen:
            continue
        while node.parent is not None and node.parent.name not in ("body", "html", "[document]") \
                and len(_orders_in(node.parent)) <= 1:
            node = node.parent
        seen.add(order)
        cards.append(node)
    return cards


JS_TYPES = ("", "text/javascript", "application/javascript", "module", "text/ecmascript")


def _hidden_html(text: str) -> str:
    """HTML caché dans un commentaire ou un script (parfois échappé façon JSON), sinon chaîne vide."""
    return text if re.search(r"<(div|span|a|li|ul|section|h\d)\b", text, re.I) else ""


def _expand(node) -> int:
    """Affiche le contenu qu'Amazon garde caché (commentaires, scripts-modèles) : renvoie le nombre de blocs dépliés."""
    from bs4 import BeautifulSoup, Comment
    hidden = [s for s in node.find_all(string=lambda s: isinstance(s, Comment))]
    hidden += [s for s in node.find_all("script") if (s.get("type") or "").lower() not in JS_TYPES]
    count = 0
    for item in hidden:
        html = _hidden_html(str(item) if isinstance(item, Comment) else (item.string or ""))
        if not html:
            continue
        fragment = BeautifulSoup(re.sub(r"</?template\b[^>]*>", "", html, flags=re.I), "html.parser")
        for child in list(fragment.contents):
            item.insert_before(child)
        item.extract()
        count += 1
    return count


def _describe(node) -> str:
    """Structure d'une carte (balises, types de contenu, tailles), sans son contenu personnel."""
    from bs4 import Comment
    parts = []
    for tag in node.find_all(True)[:12]:
        attrs = ",".join(k for k in tag.attrs if k != "class")
        parts.append(f"{tag.name}.{'.'.join(tag.get('class') or [])}" + (f"[{attrs}]" if attrs else "")
                     + (f"(type={tag.get('type')})" if tag.get("type") else ""))
    comments = [len(c) for c in node.find_all(string=lambda s: isinstance(s, Comment))]
    scripts = [len(s.string or "") for s in node.find_all("script")]
    return (f"<{node.name} class={' '.join(node.get('class') or [])!r}> {len(node.find_all(True))} balise(s), "
            f"{len(str(node))} caractère(s) de HTML, {len(node.select('a[href]'))} lien(s), "
            f"commentaires {comments[:5]}, scripts {scripts[:5]}, texte visible {len(_text(node))} car. ; "
            f"balises : {' > '.join(parts)}")


def parse_orders(page, base: str) -> list[dict]:
    """Une entrée par envoi : {key, order, title, status, status_text, expected, track_url}."""
    cards = []
    for selector in ORDER_CARD:
        found = page.select(selector)
        if found and not any(_order_of(card) for card in found):
            log.info("Cartes vides en apparence (%s), dépliage du contenu caché…", _describe(found[0]))
            unfolded = sum(_expand(card) for card in found)
            log.info("%d bloc(s) caché(s) déplié(s)", unfolded)
        cards = [card for card in found if _order_of(card)]
        if found:
            log.info("Sélecteur « %s » : %d carte(s), dont %d avec un numéro de commande", selector, len(found), len(cards))
            if not cards:
                log.warning("Cartes sans numéro, exemple de structure : %s", _describe(found[0]))
        if cards:
            break
    if not cards:
        log.info("%d bloc(s) caché(s) déplié(s) dans toute la page", _expand(page))
        cards = _cards_by_number(page)
        log.info("Recherche par numéro de commande dans toute la page : %d commande(s) trouvée(s)", len(cards))
        if not cards:
            log.warning("Aucun numéro de commande (format 123-1234567-1234567) dans la page. Copie enregistrée : %s",
                        _snapshot(page, "amazon-debug.html"))
    log.info("Page de commandes : %d carte(s) de commande retenue(s)", len(cards))
    shipments = []
    for card in cards:
        order_id = _order_of(card)
        boxes = []
        for selector in SHIPMENT_BOX:
            boxes = card.select(selector)
            if boxes:
                break
        for index, box in enumerate(boxes or [card]):
            status_text = _text(_first(box, STATUS_TEXT))
            status = classify(status_text)
            if status is None:
                # Repli : Amazon a peut-être changé l'emplacement du statut ; on cherche dans tout l'envoi.
                fallback = classify(_text(box)[:400])
                log.warning("Commande %s : statut introuvable à l'emplacement habituel (texte lu : %r)%s",
                            order_id, status_text[:80],
                            f", déduit du reste de la carte : {fallback}" if fallback else ", envoi ignoré")
                status = fallback
                status_text = status_text or _text(box)[:160]
            if status is None:
                continue
            if status == "cancelled":
                log.info("Commande %s : annulée, ignorée", order_id)
                continue
            title_node = _first(box, ITEM_TITLE) or _first(card, ITEM_TITLE)
            title = _text(title_node)
            if not title:
                image = box.select_one("img[alt]") or card.select_one("img[alt]")
                title = (image.get("alt") or "").strip() if image else ""
            link = _first(box, TRACK_LINK)
            track_url = urljoin(base, link["href"]) if link is not None and link.get("href") else None
            shipment_id = (parse_qs(urlparse(track_url).query).get("shipmentId") or [""])[0] if track_url else ""
            log.info("Commande %s : « %s » -> %s, produit %r, lien de suivi %s", order_id, status_text[:80],
                     status, title[:60], "oui" if track_url else "non")
            shipments.append({
                "key": f"amazon:{order_id}:{shipment_id or index}",
                "order": order_id, "title": title[:120] or f"Commande Amazon {order_id[-7:]}",
                "status": status, "status_text": status_text[:300], "expected": expected_day(status_text),
                "track_url": track_url,
            })
    return shipments


def parse_tracking(page) -> dict:
    """Transporteur et numéro de suivi, quand Amazon les affiche."""
    number_text = _text(_first(page, TRACKING_NUMBER))
    candidates = re.findall(r"\b[A-Z0-9]{8,30}\b", number_text.upper())
    number = max(candidates, key=len) if candidates else ""
    carrier_text = _text(_first(page, TRACKING_CARRIER))
    carrier_text = re.sub(r"^(exp[ée]di[ée]e? (avec|par)|livr[ée]e? par|transporteur\s*:?|shipped with|delivered by|"
                          r"delivery (facilitated )?by|carrier:?)\s*", "", carrier_text, flags=re.I).strip()
    return {"number": number, "carrier": carrier_text[:60]}


def carrier_key(name: str, number: str) -> str | None:
    plain = _plain(name).replace(" ", "")
    for key, carrier in carriers.CARRIERS.items():
        if key not in ("other", "amazon") and _plain(carrier["name"]).replace(" ", "") in plain and plain:
            return key
    return carriers.carrier_from_number(number) if number else None


# ---------- synchronisation ----------
def _find(packages: list[dict], shipment: dict) -> dict | None:
    for package in packages:
        if package.get("source_ref") == shipment["key"]:
            return package
    # Colis déjà créé par la lecture des e-mails (numéro de commande) : on le reprend au lieu d'en créer un second.
    for package in packages:
        if not package.get("source_ref") and package["tracking_number"] == shipment["order"]:
            return package
    return None


def sync(full: bool = False) -> dict:
    """Lit les commandes récentes ; renvoie {ok, message, created, updated}.

    full=True force une récupération complète : toutes les pages des 3 derniers mois, y compris les commandes
    déjà livrées (importées sans notification), et davantage de pages de suivi pour trouver les numéros.
    """
    if not configured():
        return {"ok": False, "message": "Aucun compte Amazon relié.", "created": 0, "updated": 0}
    base = f"https://www.{domain()}"
    created = updated = 0
    names = [p.split("=", 1)[0].strip() for p in db.get_setting("amazon_cookies").split(";") if "=" in p]
    log.info("Synchronisation %s sur %s (%d cookie(s) : %s)", "complète" if full else "normale", domain(),
             len(names), ", ".join(names[:12]) or "aucun")
    if not {"at-acbfr", "at-main", "session-token", "x-acbfr", "x-main"} & set(names):
        log.warning("Aucun cookie de connexion (at-acbfr, x-acbfr, session-token…) : la valeur copiée est sans doute "
                    "incomplète ; copiez toute la ligne « cookie » de la requête orders")
    try:
        session = _session()
        page = _get(session, f"{base}/your-orders/orders?timeFilter=months-3")
        shipments = parse_orders(page, base)
        if not shipments:
            log.warning("Aucun envoi retenu sur la page (titre : %r). Copie enregistrée pour diagnostic : %s",
                        _title(page), _snapshot(page, "amazon-debug.html") or "impossible")
            if not page.select_one("#nav-orders, #navFooter, #nav-logo"):
                raise AmazonError("Page « Vos commandes » illisible : Amazon a peut-être changé sa présentation.")
            if not full:
                db.set_setting("amazon_error", "")
                db.set_setting("amazon_last_sync", db.now())
                return {"ok": True, "created": 0, "updated": 0,
                        "message": f"Amazon : aucune commande lisible sur la page « {_title(page)[:60]} ». "
                                   "Détails dans la console du serveur."}
        if full:
            seen = {s["order"] for s in shipments}
            for index in range(1, FULL_ORDER_PAGES):
                more = parse_orders(_get(session, f"{base}/your-orders/orders?timeFilter=months-3&startIndex={index * 10}"), base)
                fresh = [s for s in more if s["order"] not in seen]
                if not fresh:
                    break
                seen.update(s["order"] for s in fresh)
                shipments += fresh

        packages = db.list_packages()
        tracking_reads = 0
        for shipment in shipments:
            package = _find(packages, shipment)
            if package is None and shipment["status"] in ("delivered", "returned") and not full:
                log.info("Commande %s : déjà livrée, non importée (utilisez « Tout récupérer » pour l'historique)",
                         shipment["order"])
                continue  # on n'importe pas l'historique déjà livré (sauf récupération forcée)
            details = {"number": "", "carrier": ""}
            needs_number = package is None or package["tracking_number"] in ("", shipment["order"])
            skip_status = ("ordered",) if full else ("ordered", "delivered")
            if (shipment["track_url"] and needs_number and shipment["status"] not in skip_status
                    and tracking_reads < (FULL_TRACKING_PAGES if full else MAX_TRACKING_PAGES)):
                tracking_reads += 1
                try:
                    details = parse_tracking(_get(session, shipment["track_url"]))
                    log.info("Commande %s : transporteur %r, numéro %s", shipment["order"], details["carrier"] or "?",
                             details["number"] or "non affiché")
                except AmazonError as exc:
                    log.warning("Commande %s : page de suivi illisible (%s)", shipment["order"], exc)  # le suivi détaillé est un plus ; la commande reste suivie
            if _apply(package, shipment, details):
                if package is None:
                    created += 1
                    log.info("Commande %s : colis créé", shipment["order"])
                else:
                    updated += 1
                    log.info("Commande %s : colis #%s mis à jour", shipment["order"], package["id"])
            else:
                log.debug("Commande %s : rien de nouveau", shipment["order"])
            packages = db.list_packages() if package is None else packages
    except AmazonError as exc:
        log.error("Synchronisation arrêtée : %s", exc)
        db.set_setting("amazon_error", str(exc))
        db.set_setting("amazon_last_sync", db.now())
        return {"ok": False, "message": str(exc), "created": created, "updated": updated}

    db.set_setting("amazon_error", "")
    db.set_setting("amazon_last_sync", db.now())
    found = len(shipments)
    log.info("Synchronisation terminée : %d envoi(s) lu(s), %d créé(s), %d mis à jour", found, created, updated)
    if full:
        return {"ok": True, "created": created, "updated": updated,
                "message": f"Récupération complète Amazon : {found} envoi(s) lu(s), {created} ajouté(s), {updated} mis à jour."}
    if created or updated:
        message = f"Amazon : {created} colis ajouté(s), {updated} mis à jour."
    else:
        message = f"Amazon : {found} envoi(s) lu(s), rien de nouveau."
    return {"ok": True, "message": message, "created": created, "updated": updated}


def _apply(package: dict | None, shipment: dict, details: dict) -> bool:
    number = details["number"]
    key = carrier_key(details["carrier"], number) if (number or details["carrier"]) else None
    carrier_name = f"Amazon · {carriers.CARRIERS[key]['name']}" if key else (
        f"Amazon · {details['carrier']}" if details["carrier"] else "Amazon")

    if package is None:
        package = db.create_package({
            "title": shipment["title"], "carrier": "amazon", "carrier_name": carrier_name[:60],
            "tracking_number": number or shipment["order"],
            "tracking_url": shipment["track_url"] or carriers.build_url("amazon", shipment["order"]),
            "status": shipment["status"], "expected_date": shipment["expected"], "source_ref": shipment["key"],
        })
        db.add_event(package["id"], shipment["status_text"] or "Commande lue sur Amazon", shipment["status"], "amazon")
        if shipment["status"] not in ("delivered", "returned"):  # pas de notification pour l'historique
            notifier.package_added(db.get_package(package["id"]))
        return True

    fields: dict = {"source_ref": shipment["key"]}
    if number and package["tracking_number"] != number:
        fields.update(tracking_number=number, carrier_name=carrier_name[:60], registered=0)
    if shipment["track_url"] and not package["tracking_url"]:
        fields["tracking_url"] = shipment["track_url"]
    if shipment["expected"] and shipment["expected"] != package["expected_date"] and shipment["status"] != "delivered":
        fields["expected_date"] = shipment["expected"]

    last_amazon = next((e["label"] for e in package["events"] if e["source"] == "amazon"), None)
    new_text = shipment["status_text"] and shipment["status_text"] != last_amazon
    status_changed = shipment["status"] != package["status"] and package["status"] not in ("delivered", "returned")
    if status_changed:
        fields.update(status=shipment["status"], stale_notified_at=None)
    db.update_package(package["id"], fields, touch=bool(status_changed or new_text or number))
    if new_text:
        db.add_event(package["id"], shipment["status_text"], shipment["status"], "amazon")
    if status_changed:
        notifier.status_changed(db.get_package(package["id"]), shipment["status_text"])
    return bool(status_changed or new_text or len(fields) > 1)
