import os
import tempfile

os.environ["TRACKER_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["TRACKER_NO_POLL"] = "1"
os.environ.pop("DISCORD_WEBHOOK_URL", None)

import pytest
from fastapi.testclient import TestClient

from app import carriers, notifier, providers
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.mark.parametrize("raw, carrier, number", [
    ("6A12345678901", "colissimo", "6A12345678901"),
    ("6a 123 456 789 01", "colissimo", "6A12345678901"),
    ("CP123456789FR", "colissimo", "CP123456789FR"),
    ("XW123456789JB", "laposte", "XW123456789JB"),
    ("1Z999AA10123456784", "ups", "1Z999AA10123456784"),
    ("402-1234567-1234567", "amazon", "402-1234567-1234567"),
    ("https://www.laposte.fr/outils/suivre-vos-envois?code=6A12345678901", "colissimo", "6A12345678901"),
    ("https://www.amazon.fr/gp/your-account/order-details?orderID=402-1234567-1234567", "amazon", "402-1234567-1234567"),
    ("https://www.chronopost.fr/tracking-no-cms/suivi-page?listeNumerosLT=XW123456789JB", "chronopost", "XW123456789JB"),
    ("https://secure.fnac.com/MyAccount/Order", "fnac", ""),
    ("https://www.ups.com/track?tracknum=1Z999AA10123456784", "ups", "1Z999AA10123456784"),
    ("https://boutique-inconnue.example/suivi/abc", "other", ""),
])
def test_detect(raw, carrier, number):
    found = carriers.detect(raw)
    assert found["carrier"] == carrier
    assert found["tracking_number"] == number


def test_detect_builds_link_and_rejects_bad_schemes():
    assert carriers.detect("6A12345678901")["tracking_url"].endswith("code=6A12345678901")
    assert carriers.detect("https://boutique.example/x")["carrier_name"] == "boutique.example"
    assert carriers.safe_url("javascript:alert(1)") is None


def test_parse_laposte():
    result = providers.parse_laposte({
        "isFinal": False, "estimDate": "2026-11-14T00:00:00+01:00",
        "event": [
            {"code": "ET1", "label": "En cours d'acheminement", "date": "2026-11-11T08:00:00+01:00"},
            {"code": "PC1", "label": "Pris en charge", "date": "2026-11-10T18:00:00+01:00"},
        ],
    })
    assert result.status == "in_transit"
    assert result.expected_date == "2026-11-14"
    assert [e["status"] for e in result.events] == ["shipped", "in_transit"]
    assert providers.parse_laposte({"isFinal": True, "event": []}).status == "delivered"


def test_webhook_validation():
    assert notifier.valid_webhook("https://discord.com/api/webhooks/123/abc-DEF_1")
    assert not notifier.valid_webhook("https://evil.example/api/webhooks/123/abc")
    assert not notifier.valid_webhook("http://discord.com/api/webhooks/123/abc")


def test_package_lifecycle(client, monkeypatch):
    sent = []
    monkeypatch.setattr(notifier, "send", lambda payload, webhook=None: (sent.append(payload), (True, "ok"))[1])

    assert client.post("/api/packages", json={"input": ""}).status_code == 422

    created = client.post("/api/packages", json={"input": "402-1234567-1234567", "title": "Casque"}).json()
    assert created["carrier"] == "amazon" and created["status"] == "ordered" and not created["auto"]
    assert len(sent) == 1
    pid = created["id"]

    patched = client.patch(f"/api/packages/{pid}", json={"status": "in_transit"}).json()
    assert patched["status"] == "in_transit"
    assert patched["events"][0]["label"] == "En transit"
    assert len(sent) == 2
    assert "En transit" in sent[-1]["embeds"][0]["title"]

    client.patch(f"/api/packages/{pid}", json={"notes": "chez le gardien"})
    assert len(sent) == 2  # une simple note ne notifie pas

    assert client.patch(f"/api/packages/{pid}", json={"status": "nope"}).status_code == 422
    assert client.patch(f"/api/packages/{pid}", json={"tracking_url": "javascript:alert(1)"}).status_code == 422

    refreshed = client.post(f"/api/packages/{pid}/refresh").json()
    assert refreshed["ok"] is False

    assert client.delete(f"/api/packages/{pid}").status_code == 204
    assert client.get("/api/packages").json() == []


def test_settings_never_leak_secrets(client):
    assert client.put("/api/settings", json={"discord_webhook": "https://example.com/hook"}).status_code == 422
    secret = "https://discord.com/api/webhooks/123456/tokenSECRET"
    body = client.put("/api/settings", json={"discord_webhook": secret, "poll_minutes": 15}).json()
    assert body["discord_webhook_set"] and body["poll_minutes"] == 15
    assert "tokenS" not in str(body)
    client.put("/api/settings", json={"discord_webhook": ""})


# ---------- suivi universel et e-mails ----------
from email.message import EmailMessage

from app import db, mailbox, tracker


def _mail(sender, subject, body, date="Tue, 10 Nov 2026 09:00:00 +0100"):
    message = EmailMessage()
    message["From"], message["Subject"], message["Date"] = sender, subject, date
    message.set_content(body)
    return message.as_bytes()


def test_parse_17track():
    result = providers.parse_17track({
        "latest_status": {"status": "OutForDelivery", "sub_status": "OutForDelivery_Other"},
        "time_metrics": {"estimated_delivery_date": {"from": "2026-11-12T00:00:00Z", "to": "2026-11-13T00:00:00Z"}},
        "tracking": {"providers": [{"events": [
            {"time_iso": "2026-11-11T07:10:00+01:00", "description": "Out for delivery", "location": "Lyon", "stage": "OutForDelivery"},
            {"time_iso": "2026-11-10T20:00:00+01:00", "description": "Departed facility", "location": "", "stage": "Departure"},
        ]}]},
    })
    assert result.status == "out_for_delivery" and result.expected_date == "2026-11-13"
    assert result.events[-1]["label"] == "Out for delivery · Lyon"
    assert providers.parse_17track({"latest_status": {"status": "NotFound"}}).status is None


@pytest.mark.parametrize("subject, status", [
    ('Expédié : "Casque Sony WH-1000XM5"', "shipped"),
    ('Livré : "Casque Sony WH-1000XM5"', "delivered"),
    ("Votre colis est en cours de livraison", "out_for_delivery"),
    ("Votre colis est disponible en point relais", "pickup"),
    ("Confirmation de votre commande n°123", "ordered"),
    ("Votre colis sera livré demain", None),
    ("Nos offres de la semaine", None),
])
def test_classify(subject, status):
    assert mailbox.classify(subject) == status


def test_mail_ignores_unrelated_senders():
    assert mailbox.parse_message(_mail("promo@boutique.example", "Votre commande a été expédiée", "Merci !")) is None
    assert mailbox.parse_message(_mail("news@amazon.fr", "Nos offres de la semaine", "Promos")) is None


def test_mail_creates_then_advances(client, monkeypatch):
    sent = []
    monkeypatch.setattr(notifier, "send", lambda payload, webhook=None: (sent.append(payload), (True, "ok"))[1])
    order = "Commande n° 405-7654321-7654321"

    shipped = mailbox.parse_message(_mail("Amazon.fr <expedition@amazon.fr>", 'Expédié : "Lampe de bureau"', order))
    assert shipped["merchant"] == "amazon" and shipped["order"] == "405-7654321-7654321"
    assert mailbox.apply(shipped) == "created"
    assert mailbox.apply(shipped) is None  # le même e-mail n'est jamais compté deux fois

    package = next(p for p in db.list_packages() if p["tracking_number"] == "405-7654321-7654321")
    assert package["title"] == "Lampe de bureau" and package["status"] == "shipped"

    delivered = mailbox.parse_message(_mail("livraison@amazon.fr", 'Livré : "Lampe de bureau"', order,
                                            "Thu, 12 Nov 2026 14:00:00 +0100"))
    assert mailbox.apply(delivered) == "updated"
    assert db.get_package(package["id"])["status"] == "delivered"

    late = mailbox.parse_message(_mail("expedition@amazon.fr", "Votre colis est en route", order,
                                       "Wed, 11 Nov 2026 08:00:00 +0100"))
    mailbox.apply(late)
    assert db.get_package(package["id"])["status"] == "delivered"  # un ancien e-mail ne fait pas reculer le statut
    assert len(sent) == 2
    db.delete_package(package["id"])


def test_mail_upgrades_order_to_real_tracking_number(client, monkeypatch):
    monkeypatch.setattr(notifier, "send", lambda payload, webhook=None: (True, "ok"))
    first = mailbox.parse_message(_mail("commande@fnac.com", "Confirmation de votre commande", "Merci pour votre achat."))
    assert mailbox.apply(first) == "created"
    second = mailbox.parse_message(_mail("commande@fnac.com", "Votre commande a été expédiée",
                                         "Suivez votre colis Colissimo 6A12345678901 sur laposte.fr",
                                         "Wed, 11 Nov 2026 08:00:00 +0100"))
    assert mailbox.apply(second) == "updated"
    package = next(p for p in db.list_packages() if p["tracking_number"] == "6A12345678901")
    assert package["carrier"] == "fnac" and package["status"] == "shipped"
    assert "laposte.fr" in package["tracking_url"]
    third = mailbox.parse_message(_mail("commande@fnac.com", "Votre colis est en cours de livraison", "À tout de suite.",
                                        "Thu, 12 Nov 2026 08:00:00 +0100"))
    assert mailbox.apply(third) == "updated"
    assert db.get_package(package["id"])["status"] == "out_for_delivery"

    assert tracker.provider_for(package) is None
    db.set_setting("track17_api_key", "k")
    assert tracker.provider_for(package) == "17track"
    db.set_setting("laposte_api_key", "k")
    assert tracker.provider_for(package) == "laposte"
    assert tracker.provider_for({"tracking_number": "402-1234567-1234567", "carrier": "amazon"}) is None
    db.set_setting("track17_api_key", ""); db.set_setting("laposte_api_key", "")
    db.delete_package(package["id"])


def test_delivered_packages_are_archived_automatically(client, monkeypatch):
    monkeypatch.setattr(notifier, "send", lambda payload, webhook=None: (True, "ok"))
    pid = client.post("/api/packages", json={"input": "", "title": "Vieux colis"}).json()["id"]
    db.update_package(pid, {"status": "delivered", "updated_at": "2026-01-01T00:00:00+00:00"}, touch=False)
    tracker.tick()
    assert db.get_package(pid)["archived"] is True
    db.delete_package(pid)


def test_login_flow(client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "secret")
    client.cookies.clear()
    assert client.get("/api/packages").status_code == 401
    page = client.get("/", follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"] == "/login"
    assert client.get("/login").status_code == 200
    assert client.get("/static/app.css").status_code == 200

    assert client.post("/api/login", json={"password": "faux"}).status_code == 401
    assert client.post("/api/login", json={"password": "secret"}).status_code == 200
    assert client.get("/api/packages").status_code == 200
    assert client.get("/login", follow_redirects=False).status_code == 303

    client.cookies.clear()
    forged = {"Cookie": "colis_session=9999999999.deadbeef"}
    assert client.get("/api/packages", headers=forged).status_code == 401  # cookie falsifié
    for _ in range(8):
        client.post("/api/login", json={"password": "faux"})
    assert client.post("/api/login", json={"password": "secret"}).status_code == 429  # verrouillage après trop d'essais
    from app import auth
    auth._failures.clear()


def test_several_mail_accounts(client, monkeypatch):
    seen = []

    def fake(account, full=False):
        seen.append(account["user"])
        if account["user"].startswith("bad"):
            return {"ok": False, "message": "Connexion refusée.", "created": 0, "updated": 0}
        return {"ok": True, "message": "Boîte relevée.", "created": 1, "updated": 0}

    monkeypatch.setattr(mailbox, "check_account", fake)
    assert client.post("/api/mail-accounts", json={"user": "pas-une-adresse", "password": "x"}).status_code == 422
    assert client.post("/api/mail-accounts", json={"user": "moi@domaine-inconnu.example", "password": "x"}).status_code == 422

    first = client.post("/api/mail-accounts", json={"user": "Moi@Gmail.com", "password": "app-pass"}).json()
    assert first["ok"] and first["account"]["user"] == "moi@gmail.com" and first["account"]["host"] == "imap.gmail.com"
    second = client.post("/api/mail-accounts", json={"user": "bad@orange.fr", "password": "x"}).json()
    assert not second["ok"] and second["account"]["last_error"] == "Connexion refusée."

    listing = client.get("/api/mail-accounts").json()
    assert [a["user"] for a in listing] == ["moi@gmail.com", "bad@orange.fr"]
    assert "app-pass" not in str(listing) and "password" not in listing[0]
    assert client.get("/api/settings").json()["mail_count"] == 2

    seen.clear()
    outcome = mailbox.check()
    assert seen == ["moi@gmail.com", "bad@orange.fr"]  # une boîte en erreur n'empêche pas de relever les autres
    assert not outcome["ok"] and outcome["created"] == 1 and "bad@orange.fr" in outcome["message"]

    for account in listing:
        assert client.delete(f"/api/mail-accounts/{account['id']}").status_code == 204
    assert client.get("/api/mail-accounts").json() == []


def test_notices_feed_for_the_browser(client, monkeypatch):
    monkeypatch.setattr(notifier, "send", lambda payload, webhook=None: (False, "Aucun webhook Discord configuré."))
    start = client.get("/api/notices").json()
    assert start["items"] == []  # un navigateur qui arrive ne rejoue pas l'historique

    pid = client.post("/api/packages", json={"input": "", "title": "Clavier"}).json()["id"]
    client.patch(f"/api/packages/{pid}", json={"status": "delivered"})
    feed = client.get(f"/api/notices?after={start['latest']}").json()
    assert [n["title"] for n in feed["items"]] == ["Nouveau suivi : Clavier", "Clavier : Livré"]  # même sans Discord
    assert feed["items"][1]["status"] == "delivered" and feed["items"][1]["package_id"] == pid
    assert client.get(f"/api/notices?after={feed['latest']}").json()["items"] == []
    assert client.get("/sw.js").headers["content-type"].startswith("application/javascript")
    db.delete_package(pid)


# ---------- notifications push (site fermé) ----------
import base64
import json

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app import push


class Browser:
    """Joue le rôle du navigateur : possède les clés et déchiffre ce que le serveur envoie."""

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.auth = b"0123456789abcdef"
        self.point = self.key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        self.subscription = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc",
                             "keys": {"p256dh": push.b64(self.point), "auth": push.b64(self.auth)}}

    def decrypt(self, body: bytes) -> dict:
        salt, size, sender_point = body[:16], body[20], body[21:86]
        assert size == 65 and int.from_bytes(body[16:20], "big") == 4096
        sender = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender_point)
        shared = self.key.exchange(ec.ECDH(), sender)
        ikm = HKDF(hashes.SHA256(), 32, self.auth, b"WebPush: info\x00" + self.point + sender_point).derive(shared)
        key = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\x00").derive(ikm)
        nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\x00").derive(ikm)
        plain = AESGCM(key).decrypt(nonce, body[86:], None)
        assert plain.endswith(b"\x02")
        return json.loads(plain[:-1])


def test_push_reaches_other_devices_encrypted_and_signed(client, monkeypatch):
    monkeypatch.setattr(notifier, "send", lambda payload, webhook=None: (True, "ok"))
    monkeypatch.setattr(push.threading, "Thread", lambda target, args, daemon: type("T", (), {"start": lambda self: target(*args)})())
    posted = []

    class Reply:
        status_code = 201

    monkeypatch.setattr(push.requests, "post", lambda url, data, timeout, headers: (posted.append((url, data, headers)), Reply())[1])

    phone, laptop = Browser(), Browser()
    laptop.subscription["endpoint"] = "https://updates.push.services.mozilla.com/wpush/v2/xyz"
    bad = {"endpoint": "https://evil.example/push", "keys": phone.subscription["keys"]}
    assert client.post("/api/push/subscribe", json=bad).status_code == 422  # jamais d'envoi vers une adresse arbitraire
    assert client.post("/api/push/subscribe", json=phone.subscription, headers={"X-Device": "phone"}).status_code == 200
    assert client.post("/api/push/subscribe", json=laptop.subscription, headers={"X-Device": "laptop"}).json()["devices"] == 2

    # Action faite depuis l'ordinateur : seul le téléphone est prévenu.
    pid = client.post("/api/packages", json={"input": "", "title": "Écouteurs"}, headers={"X-Device": "laptop"}).json()["id"]
    assert [url for url, _, _ in posted] == [phone.subscription["endpoint"]]
    url, body, headers = posted[0]
    assert phone.decrypt(body)["title"] == "Nouveau suivi : Écouteurs"
    assert headers["Content-Encoding"] == "aes128gcm"

    # La signature VAPID se vérifie avec la clé publique donnée aux navigateurs.
    token, key = headers["Authorization"][len("vapid t="):].split(", k=")
    assert key == client.get("/api/push/key").json()["key"]
    head, claims, signature = token.split(".")
    raw = push.unb64(signature)
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), push.unb64(key))
    public.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                  f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    assert json.loads(push.unb64(claims))["aud"] == "https://fcm.googleapis.com"

    # Mise à jour venue de la tâche de fond : tous les appareils ; un abonnement expiré est oublié.
    posted.clear()
    Reply.status_code = 410
    notifier.status_changed(db.get_package(pid))
    assert len(posted) == 2 and db.list_push_subscriptions() == []
    assert client.post("/api/push/test").status_code == 400
    db.delete_package(pid)


# ---------- mise à jour automatique ----------
from app import updater


def _release(folder, main_code="VALUE = 2\n"):
    source = folder / "depot-abc123"
    (source / "app").mkdir(parents=True)
    (source / "static").mkdir()
    (source / "app" / "main.py").write_text(main_code)
    (source / "app" / "__init__.py").write_text("")
    (source / "static" / "app.js").write_text("// v2")
    (source / "run.py").write_text("print('v2')")
    (source / ".env").write_text("SECRET=venant-du-depot")
    return source


def test_update_replaces_code_but_keeps_secrets_and_data(tmp_path):
    site = tmp_path / "site"
    (site / "app").mkdir(parents=True)
    (site / "data").mkdir()
    (site / "app" / "main.py").write_text("VALUE = 1\n")
    (site / "app" / "ancien.py").write_text("# supprimé du dépôt")
    (site / ".env").write_text("SECRET=le-mien")
    (site / "data" / "tracker.db").write_text("mes colis")

    updater.install(_release(tmp_path), site)
    assert (site / "app" / "main.py").read_text() == "VALUE = 2\n"
    assert not (site / "app" / "ancien.py").exists()
    assert (site / "run.py").exists() and (site / "static" / "app.js").exists()
    assert (site / ".env").read_text() == "SECRET=le-mien"
    assert (site / "data" / "tracker.db").read_text() == "mes colis"


def test_broken_release_is_rejected_and_not_retried(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError, match="ne démarre pas"):
        updater.verify(_release(tmp_path, "raise SystemExit('cassé')\n"))

    state = tmp_path / "version.txt"
    state.write_text("aaa111\n")
    installed, announced = [], []
    monkeypatch.setattr(updater, "_state_file", lambda: state)
    monkeypatch.setattr(updater, "latest", lambda: {"sha": "bbb222", "message": "Nouvelle version"})
    monkeypatch.setattr(updater, "download", lambda sha, target: _release(target, "import module_inexistant\n"))
    monkeypatch.setattr(updater, "install", lambda source: installed.append(source))
    monkeypatch.setattr(updater, "install_requirements", lambda source: None)
    monkeypatch.setattr(updater, "_announce", lambda title, body, ok: announced.append(ok))

    assert updater.check_and_update() == "failed"
    assert updater.check_and_update() == "failed"  # pas de nouvel essai tant qu'il n'y a pas de nouveau commit
    assert installed == [] and announced == [False] and updater.current() == "aaa111"

    monkeypatch.setattr(updater, "latest", lambda: {"sha": "ccc333", "message": "Correctif"})
    monkeypatch.setattr(updater, "download", lambda sha, target: _release(target))
    assert updater.check_and_update() == "updated"
    assert len(installed) == 1 and updater.current() == "ccc333"
    assert updater.check_and_update() == "current"


# ---------- connecteur Amazon ----------
from datetime import date as _date

import requests as requests_lib

from app import amazon

ORDERS_PAGE = """
<html><body><div id="nav-logo"></div>
<div class="order-card js-order-card">
  <div class="yohtmlc-order-id"><span dir="ltr">402-1111111-1111111</span></div>
  <div class="delivery-box">
    <span class="delivery-box__primary-text">Arrivée prévue le 5 décembre</span>
    <div class="yohtmlc-product-title">Clavier mécanique</div>
    <span class="track-package-button"><a href="/gp/your-account/ship-track?itemId=x&orderId=402-1111111-1111111&shipmentId=S1">Suivre</a></span>
  </div>
  <div class="delivery-box">
    <span class="delivery-box__primary-text">Pas encore expédié</span>
    <div class="yohtmlc-product-title">Tapis de souris</div>
    <span class="track-package-button"><a href="/progress-tracker/package?orderId=402-1111111-1111111&shipmentId=S2">Suivre</a></span>
  </div>
</div>
<div class="order-card js-order-card">
  <div class="yohtmlc-order-id"><span dir="ltr">402-2222222-2222222</span></div>
  <div class="delivery-box"><span class="delivery-box__primary-text">Livré le 20 novembre</span>
    <div class="yohtmlc-product-title">Vieille commande</div></div>
</div>
<div class="order-card js-order-card">
  <div class="yohtmlc-order-id"><span dir="ltr">402-3333333-3333333</span></div>
  <div class="delivery-box"><span class="delivery-box__primary-text">Commande annulée</span>
    <div class="yohtmlc-product-title">Annulée</div></div>
</div>
<div class="order-card js-order-card">
  <div class="yohtmlc-order-id"><span dir="ltr">405-7654321-7654321</span></div>
  <div class="delivery-box"><span class="delivery-box__primary-text">En cours de livraison</span>
    <div class="yohtmlc-product-title">Lampe</div></div>
</div>
</body></html>"""

TRACKING_PAGE = """<div class="pt-main-container">
  <div class="tracking-event-carrier-header">Livré par Colissimo</div>
  <div class="pt-delivery-card-trackingId">Numéro de suivi : 6A12345678901</div></div>"""


class FakeResponse:
    def __init__(self, url, text, status=200):
        self.url, self.text, self.status_code = url, text, status


@pytest.mark.parametrize("text, status", [
    ("Arrivée prévue le 5 décembre", "shipped"), ("Arrivée demain", "shipped"),
    ("En cours de livraison", "out_for_delivery"), ("Arrivée aujourd'hui", "out_for_delivery"),
    ("Livré le 20 novembre", "delivered"), ("Livrée", "delivered"), ("Pas encore expédié", "ordered"),
    ("Commande annulée", "cancelled"), ("Disponible pour retrait au point relais", "pickup"),
    ("Retard de livraison", "problem"), ("Delivered November 20", "delivered"),
])
def test_amazon_status_words(text, status):
    assert amazon.classify(text) == status


def test_amazon_expected_dates():
    today = _date(2026, 12, 3)
    assert amazon.expected_day("Arrivée prévue le 5 décembre", today) == "2026-12-05"
    assert amazon.expected_day("Arrivée demain", today) == "2026-12-04"
    assert amazon.expected_day("Arrivée prévue le 3 janvier", today) == "2027-01-03"
    assert amazon.expected_day("En transit", today) is None


def test_amazon_cookies_stay_on_amazon(client):
    assert amazon.clean_cookies("cookie: session-id=1;  at-acbfr=abc ") == "session-id=1; at-acbfr=abc"
    db.set_setting("amazon_cookies", "session-id=1; at-acbfr=abc")
    session = amazon._session()
    request = requests_lib.Request("GET", "https://www.amazon.fr/your-orders/orders")
    assert "at-acbfr=abc" in session.prepare_request(request).headers.get("Cookie", "")
    other = requests_lib.Request("GET", "https://evil.example/")
    assert "Cookie" not in session.prepare_request(other).headers
    db.set_setting("amazon_cookies", "")


def test_amazon_sync(client, monkeypatch):
    monkeypatch.setattr(notifier, "send", lambda payload, webhook=None: (True, "ok"))
    monkeypatch.setattr(push, "broadcast_async", lambda message: None)
    for p in db.list_packages():
        db.delete_package(p["id"])
    # Colis déjà créé par la lecture des e-mails, avec le numéro de commande.
    existing = db.create_package({"title": "Lampe", "carrier": "amazon", "carrier_name": "Amazon",
                                  "tracking_number": "405-7654321-7654321", "status": "shipped"})
    pages = {"/your-orders/orders": ORDERS_PAGE, "/gp/your-account/ship-track": TRACKING_PAGE}
    calls = []

    def fake_get(self, url, timeout):
        calls.append(url)
        path = amazon.urlparse(url).path
        return FakeResponse(url, pages.get(path, "<html></html>"))

    monkeypatch.setattr(amazon.requests.Session, "get", fake_get)
    assert client.put("/api/settings", json={"amazon_cookies": "cookie: session-id=1; at-acbfr=x"}).status_code == 200
    result = client.post("/api/amazon/sync").json()
    assert "2 colis ajouté(s), 1 mis à jour" in result["message"]

    packages = {p["title"]: p for p in db.list_packages()}
    assert "Vieille commande" not in packages and "Annulée" not in packages  # ni historique livré, ni annulation
    keyboard = packages["Clavier mécanique"]
    assert keyboard["tracking_number"] == "6A12345678901" and keyboard["carrier_name"] == "Amazon · Colissimo"
    assert keyboard["status"] == "shipped" and keyboard["expected_date"].endswith("-12-05")
    assert packages["Tapis de souris"]["status"] == "ordered"
    lamp = db.get_package(existing["id"])
    assert lamp["status"] == "out_for_delivery" and lamp["source_ref"] == "amazon:405-7654321-7654321:0"
    assert len([p for p in db.list_packages() if p["title"] == "Lampe"]) == 1  # repris, pas dupliqué
    assert sum("ship-track" in u for u in calls) == 1  # page de suivi lue seulement quand elle sert

    calls.clear()
    assert "rien de nouveau" in client.post("/api/amazon/sync").json()["message"]
    assert not any("ship-track" in u for u in calls)

    # Session expirée : message clair, rien n'est modifié.
    monkeypatch.setattr(amazon.requests.Session, "get",
                        lambda self, url, timeout: FakeResponse("https://www.amazon.fr/ap/signin?x=1", "<form name='signIn'>"))
    failed = client.post("/api/amazon/sync")
    assert failed.status_code == 400 and "expirée" in failed.json()["detail"]
    assert "expirée" in client.get("/api/settings").json()["amazon_error"]
    assert "at-acbfr" not in str(client.get("/api/settings").json())

    monkeypatch.setattr(amazon.requests.Session, "get",
                        lambda self, url, timeout: FakeResponse("https://www.amazon.fr/errors/validateCaptcha", ""))
    assert "captcha" in client.post("/api/amazon/sync").json()["detail"]

    client.put("/api/settings", json={"amazon_cookies": ""})
    for p in db.list_packages():
        db.delete_package(p["id"])


def test_update_installs_dependencies_before_checking_startup(tmp_path, monkeypatch):
    order = []
    state = tmp_path / "version.txt"
    monkeypatch.setattr(updater, "_state_file", lambda: state)
    monkeypatch.setattr(updater, "latest", lambda: {"sha": "ddd444", "message": "Nouvelle dépendance"})
    monkeypatch.setattr(updater, "download", lambda sha, target: _release(target))
    monkeypatch.setattr(updater, "install_requirements", lambda source: order.append("dépendances"))
    monkeypatch.setattr(updater, "verify", lambda source: order.append("vérification"))
    monkeypatch.setattr(updater, "install", lambda source: order.append("copie"))
    monkeypatch.setattr(updater, "_announce", lambda title, body, ok: None)
    assert updater.check_and_update() == "updated"
    assert order == ["dépendances", "vérification", "copie"]


def test_site_starts_without_beautifulsoup():
    """Une ancienne version du programme de mise à jour teste le démarrage avant d'installer les dépendances."""
    import subprocess
    import sys
    code = "import sys; sys.modules['bs4'] = None; import app.main; from app import amazon; print('ok')"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                            env={**os.environ, "TRACKER_NO_POLL": "1"})
    assert result.stdout.strip() == "ok", result.stderr
    with pytest.raises(amazon.AmazonError, match="pip install"):
        import builtins
        real = builtins.__import__
        builtins.__import__ = lambda name, *a, **k: (_ for _ in ()).throw(ImportError()) if name == "bs4" else real(name, *a, **k)
        try:
            amazon.soup("<html></html>")
        finally:
            builtins.__import__ = real


def test_amazon_forced_retrieval(client, monkeypatch):
    sent = []
    monkeypatch.setattr(notifier, "send", lambda payload, webhook=None: (sent.append(payload), (True, "ok"))[1])
    monkeypatch.setattr(push, "broadcast_async", lambda message: None)
    for p in db.list_packages():
        db.delete_package(p["id"])
    page2 = ORDERS_PAGE.replace("402-1111111-1111111", "402-4444444-4444444").replace("Clavier mécanique", "Écran")
    page2 = page2.replace("402-2222222-2222222", "402-5555555-5555555").replace("Vieille commande", "Câble livré")
    calls = []

    def fake_get(self, url, timeout):
        calls.append(url)
        parsed = amazon.urlparse(url)
        if parsed.path == "/your-orders/orders":
            start = amazon.parse_qs(parsed.query).get("startIndex", ["0"])[0]
            return FakeResponse(url, {"0": ORDERS_PAGE, "10": page2}.get(start, ORDERS_PAGE))
        return FakeResponse(url, TRACKING_PAGE)

    monkeypatch.setattr(amazon.requests.Session, "get", fake_get)
    db.set_setting("amazon_cookies", "session-id=1")

    normal = client.post("/api/amazon/sync").json()["message"]
    assert "Vieille commande" not in {p["title"] for p in db.list_packages()}
    sent.clear()

    forced = client.post("/api/amazon/sync?full=true").json()["message"]
    assert forced.startswith("Récupération complète Amazon")
    titles = {p["title"]: p for p in db.list_packages()}
    assert titles["Vieille commande"]["status"] == "delivered"  # l'historique livré est récupéré…
    assert "Écran" in titles and "Câble livré" in titles  # …sur plusieurs pages
    assert not any("Vieille commande" in str(m) or "Câble livré" in str(m) for m in sent)  # …sans notification
    assert sum("startIndex=" in u for u in calls) == 2  # s'arrête à la première page sans nouveauté

    count = len(db.list_packages())
    client.post("/api/amazon/sync?full=true")
    assert len(db.list_packages()) == count  # relancer ne crée pas de doublons
    db.set_setting("amazon_cookies", "")
    for p in db.list_packages():
        db.delete_package(p["id"])


def test_mail_forced_rereads_already_seen(client, monkeypatch):
    searches = []

    class FakeBox:
        def __init__(self, host, port, timeout): pass
        def login(self, user, password): pass
        def select(self, folder, readonly): return ("OK", [b"3"])
        def logout(self): pass

        def uid(self, command, *args):
            if command == "search":
                searches.append(args[1])
                return ("OK", [b"5 6 7"])
            return ("OK", [(b"1", _mail("x@boutique.example", "Promo", "rien"))])

    monkeypatch.setattr(mailbox.imaplib, "IMAP4_SSL", FakeBox)
    account = db.add_mail_account("moi@gmail.com", "x")
    db.update_mail_account(account["id"], {"last_uid": 7})

    mailbox.check()
    assert searches[-1] == "UID 8:*"  # relève normale : seulement les nouveaux e-mails
    assert client.post("/api/mail-accounts/check?full=true").status_code == 200
    assert searches[-1].startswith("SINCE ")  # relecture forcée : par date, même les e-mails déjà lus
    assert db.list_mail_accounts()[0]["last_uid"] == 7
    db.delete_mail_account(account["id"])


def test_pages_bust_the_browser_cache(client):
    page = client.get("/").text
    assert '/static/app.js?v=' in page and '/static/app.css?v=' in page
    assert client.get("/static/app.js").headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("html", [
    # Cartes enveloppées dans <template> : get_text() les ignorerait.
    '<div class="order-card"><template><span>N° de commande 405-1234567-7654321</span>'
    '<span class="delivery-box__primary-text">Arrivée demain</span>'
    '<a href="/dp/B01">Casque audio</a></template></div>',
    # Numéro seulement dans un lien.
    '<div class="order-card"><span class="delivery-box__primary-text">Arrivée demain</span>'
    '<a href="/gp/your-account/order-details?orderID=405-1234567-7654321">Détails</a>'
    '<a href="/dp/B01">Casque audio</a></div>',
    # Classes inconnues : on retrouve la commande par son numéro.
    '<section class="nouvelle-carte"><p>Commande 405-1234567-7654321</p><p>Arrivée demain</p>'
    '<a href="/dp/B01">Casque audio</a></section>'
    '<section class="nouvelle-carte"><p>Commande 405-7777777-1111111</p><p>Livré le 2 décembre</p>'
    '<a href="/dp/B02">Câble</a></section>',
])
def test_amazon_cards_in_new_layouts(html):
    from app import amazon
    shipments = amazon.parse_orders(amazon.soup(f"<html><body>{html}</body></html>"), "https://www.amazon.fr")
    first = shipments[0]
    assert first["order"] == "405-1234567-7654321"
    assert first["status"] == "shipped"
    assert first["title"] == "Casque audio"
    if "405-7777777" in html:
        assert [s["order"] for s in shipments] == ["405-1234567-7654321", "405-7777777-1111111"]
        assert shipments[1]["status"] == "delivered"


@pytest.mark.parametrize("hidden", [
    '<!-- <div class="order-header">N° de commande 405-1234567-7654321</div>'
    '<span class="delivery-box__primary-text">Arrivée demain</span><a href="/dp/B01">Casque audio</a> -->',
    '<script type="text/template"><div>N° 405-1234567-7654321</div>'
    '<span class="delivery-box__primary-text">Arrivée demain</span><a href="/dp/B01">Casque audio</a></script>',
])
def test_amazon_hidden_card_content(hidden):
    from app import amazon
    html = f'<html><body><div class="order-card js-order-card"><div class="a-box">{hidden}</div></div></body></html>'
    shipments = amazon.parse_orders(amazon.soup(html), "https://www.amazon.fr")
    assert [(s["order"], s["status"], s["title"]) for s in shipments] == [("405-1234567-7654321", "shipped", "Casque audio")]


def test_amazon_script_with_script_string_does_not_swallow_card():
    """Le JavaScript d'Amazon contient "<script>" : la carte doit rester lisible quelle que soit la version de Python."""
    from app import amazon
    js = 'l=function(e){return"<script>"+e+"<\\/script>"};' + "x" * 5000
    html = (f'<html><body><div class="order-card js-order-card"><div class="a-box-group">'
            f'<script type="text/javascript">{js}</script>'
            '<div class="a-box order-header">N° de commande 405-1234567-7654321</div>'
            '<div class="a-box delivery-box"><span class="delivery-box__primary-text">Livré : 1 décembre</span>'
            '<a href="/dp/B01">Casque audio</a></div></div></div></body></html>')
    page = amazon.soup(html)
    assert "return" not in page.get_text()  # JavaScript vidé
    shipments = amazon.parse_orders(page, "https://www.amazon.fr")
    assert [(s["order"], s["status"], s["title"]) for s in shipments] == [("405-1234567-7654321", "delivered", "Casque audio")]


def test_amazon_follows_no_js_version_of_encrypted_page(client):
    from types import SimpleNamespace
    from app import amazon
    encrypted = ('<html><head><title>Vos commandes</title></head><body><p>Dernière commande 524-9527629-7699642</p>'
                 '<div class="order-card js-order-card">'
                 '<div class="a-box-group"><script type="text/javascript">decrypt()</script>'
                 '<div class="csd-encrypted-sensitive" id="csd-1">QmFzZTY0Li4u</div>'
                 '<noscript><meta http-equiv="refresh" content="0; url=/your-orders/orders?timeFilter=months-3&amp;disableCsd=no-js"></noscript>'
                 '</div></div></body></html>')
    plain = ('<html><body><div class="order-card js-order-card"><div class="order-header">N° 405-1234567-7654321</div>'
             '<span class="delivery-box__primary-text">Arrive le 10 décembre</span><a href="/dp/B01">Casque</a>'
             '</div></body></html>')
    asked = []

    def get(url, timeout):
        asked.append(url)
        return SimpleNamespace(url=url, status_code=200, text=plain if "disableCsd" in url else encrypted)

    page = amazon._get(SimpleNamespace(get=get), "https://www.amazon.fr/your-orders/orders?timeFilter=months-3")
    assert asked[1] == "https://www.amazon.fr/your-orders/orders?timeFilter=months-3&disableCsd=no-js"
    assert [s["order"] for s in amazon.parse_orders(page, "https://www.amazon.fr")] == ["405-1234567-7654321"]

    # Sans balise <noscript>, on tente quand même la version sans JavaScript, sans quitter Amazon.
    asked.clear()
    encrypted = encrypted.replace("<noscript>", "<!--").replace("</noscript>", "-->")
    amazon._get(SimpleNamespace(get=get), "https://www.amazon.fr/your-orders/orders?timeFilter=months-3")
    assert asked[1] == "https://www.amazon.fr/your-orders/orders?timeFilter=months-3&disableCsd=no-js"


def test_amazon_syncs_once_a_day_around_chosen_hour(client, monkeypatch):
    from datetime import datetime, timedelta
    from app import amazon, db, tracker
    db.set_setting("amazon_cookies", "session-id=x; at-acbfr=y")
    calls = []
    monkeypatch.setattr(amazon, "sync", lambda full=False: calls.append(full) or {"ok": True, "message": "", "created": 0, "updated": 0})
    zone = amazon._zone()
    day = datetime(2026, 12, 3, tzinfo=zone)
    planned = amazon.auto_time(day.date())
    assert planned.hour == 10 and 0 <= planned.minute <= 29

    clock = {"now": planned - timedelta(minutes=1)}
    monkeypatch.setattr(amazon, "local_now", lambda: clock["now"])
    tracker.tick()
    assert calls == []  # avant l'heure : rien
    assert amazon.next_auto() == planned

    clock["now"] = planned + timedelta(minutes=2)
    tracker.tick(); tracker.tick(force_mail=True)
    clock["now"] = planned.replace(hour=18)
    tracker.tick()
    assert calls == [False]  # une seule fois dans la journée, même si on force la relève des mails
    assert amazon.next_auto().date() == (day + timedelta(days=1)).date()

    clock["now"] = amazon.auto_time((day + timedelta(days=1)).date()) + timedelta(minutes=1)
    tracker.tick()
    assert calls == [False, False]  # le lendemain : de nouveau une fois

    # Le bouton « Tout actualiser » n'interroge plus Amazon.
    client.post("/api/refresh")
    assert len(calls) == 2

    # Réglage de l'heure, puis désactivation.
    assert client.put("/api/settings", json={"amazon_hour": 7}).json()["amazon_hour"] == 7
    assert client.put("/api/settings", json={"amazon_hour": -1}).json()["amazon_next"] == ""
    clock["now"] = clock["now"] + timedelta(days=3)
    tracker.tick()
    assert len(calls) == 2
    assert client.put("/api/settings", json={"amazon_hour": 30}).status_code == 422
