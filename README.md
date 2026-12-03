<div align="center">

# 📦 Colis en route

**Tous vos colis au même endroit. Collez un lien ou un numéro : le transporteur est reconnu tout seul.**

Suivi automatique · Notifications Discord et navigateur · Lecture des e-mails de commande · Auto-hébergé, en Python

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/apercu-sombre.png">
  <img src="docs/apercu-clair.png" alt="Aperçu de Colis en route : liste de colis avec leur transporteur, leur statut et leur progression" width="900">
</picture>

</div>

---

## Sommaire

- [Fonctionnalités](#fonctionnalités)
- [Installation](#installation)
- [Automatiser le suivi](#automatiser-le-suivi)
- [Configuration (`.env`)](#configuration-env)
- [Mettre le site en ligne](#mettre-le-site-en-ligne)
- [Mise à jour automatique depuis GitHub](#mise-à-jour-automatique-depuis-github)
- [Logs et diagnostic](#logs-et-diagnostic)
- [Développement](#développement)
- [Sécurité et vie privée](#sécurité-et-vie-privée)
- [Avertissement](#avertissement)

## Fonctionnalités

- **Ajout en un geste** : collez un lien ou un numéro de suivi n'importe où sur la page, le transporteur est reconnu et le lien de suivi construit.
- **20 transporteurs et boutiques reconnus** : Colissimo, Chronopost, La Poste, Amazon, Fnac, Darty, Cdiscount, UPS, DHL, FedEx, DPD, GLS, Mondial Relay, Relais Colis, Colis Privé, Vinted, AliExpress, Zalando, Shein, Temu.
- **Suivi automatique** des transporteurs via les API gratuites de [17TRACK](https://api.17track.net) et de [La Poste](https://developer.laposte.fr/products/suivi/2).
- **Lecture des e-mails** (IMAP, plusieurs boîtes) : les confirmations de commande et d'expédition créent les colis et font avancer leur statut, sans rien saisir.
- **Compte Amazon** (expérimental) : lecture de la page « Vos commandes », une fois par jour.
- **Notifications** partout :
  - **Discord** par webhook, avec un message illustré à chaque étape ;
  - **notifications du navigateur**, même site fermé (Web Push, aussi sur iPhone une fois le site ajouté à l'écran d'accueil).
- **Relances** : livraison prévue aujourd'hui, colis bloqué depuis plusieurs jours.
- **Rangement automatique** : les colis livrés sont archivés après quelques jours.
- **Interface soignée** : thème clair et sombre, utilisable sur mobile, installable comme une application (PWA).
- **Simple à héberger** : Python 3.9 ou plus, base SQLite, aucun service externe obligatoire.
- **Se met à jour tout seul** à chaque commit sur GitHub (facultatif).

## Installation

Il faut seulement **Python 3.9 ou plus**.

```bash
git clone https://github.com/Guiiirec/Package-Tracker.git
```

```bash
cd Package-Tracker
```

Puis lancez :

- **Windows** : double-cliquez sur `start.bat`.
- **macOS / Linux** : `./start.sh`.

Le script installe les dépendances, puis le site s'ouvre dans le navigateur sur <http://127.0.0.1:8000>.

Lancement manuel, si vous préférez :

```bash
pip install -r requirements.txt
```

```bash
python run.py
```

Sans aucun réglage, le site fonctionne déjà : on colle un lien ou un numéro, et un bouton fait avancer le statut à la main. Tout le reste est facultatif.

## Automatiser le suivi

Tout se règle dans le site, bouton **Automatisation**. Chaque branchement est indépendant.

| Branchement | Ce qu'il apporte |
| --- | --- |
| **Notifications du navigateur** | Une notification système à chaque mise à jour, même site fermé. Un clic par appareil. |
| **Webhook Discord** | Un message à chaque ajout, changement de statut, livraison prévue aujourd'hui ou colis bloqué. |
| **Boîtes mail** | Les colis Amazon, Fnac et des autres boutiques sont créés et mis à jour à partir des e-mails. Les e-mails ne sont ni modifiés ni marqués comme lus. |
| **Clé 17TRACK** (gratuite) | Suivi automatique de presque tous les transporteurs : UPS, DHL, DPD, GLS, Mondial Relay, FedEx, Colissimo… |
| **Clé La Poste** (gratuite) | Colissimo, Chronopost et lettres suivies, directement à la source. Facultative avec 17TRACK. |
| **Compte Amazon** (expérimental) | Les commandes Amazon récentes, leur statut et, quand Amazon l'affiche, le transporteur et son numéro. |

### Notifications du navigateur

- Le site doit être servi en `https://`, ou ouvert en `localhost`. En `http://`, les navigateurs refusent les notifications.
- Le serveur doit pouvoir joindre les services de push des navigateurs (`fcm.googleapis.com`, `*.push.services.mozilla.com`, `*.push.apple.com`, `*.notify.windows.com`).
- **Android** : fonctionne navigateur fermé.
- **Ordinateur** : le navigateur doit tourner, au moins en arrière-plan.
- **iPhone / iPad** : ajoutez d'abord le site à l'écran d'accueil (iOS 16.4 ou plus).
- L'appareil qui fait une action n'est pas notifié de sa propre action, les autres oui.

### Boîtes mail

- Ajoutez autant de boîtes que vous voulez, avec un **mot de passe d'application** (Gmail, Outlook, iCloud…) plutôt que votre mot de passe principal. Le serveur IMAP est deviné à partir de l'adresse.
- Le statut est déduit de mots-clés dans l'objet (« Expédié », « Livré », « En cours de livraison »…). Un e-mail formulé autrement peut être ignoré ; le statut reste modifiable d'un clic.
- **Tout relire (30 jours)** relit aussi les e-mails déjà traités, sans créer de doublons.

### Compte Amazon (expérimental)

Amazon n'offre aucun accès officiel pour les particuliers. Le site lit donc la page « Vos commandes » comme le ferait un navigateur, avec les cookies d'une session que vous avez ouverte. Le guide pas à pas (Chrome, Edge, Firefox, Safari) est dans **Automatisation**. Votre mot de passe Amazon n'est jamais demandé.

- **Synchronisation automatique une fois par jour**, vers 10 h (heure de Paris), avec quelques minutes d'écart variables, pour ménager la session. L'heure est réglable, et la synchro automatique peut être désactivée.
- **Synchroniser maintenant** lit la première page des commandes. **Tout récupérer (3 mois)** importe aussi les commandes déjà livrées, sans notification.
- Un colis déjà créé à partir d'un e-mail est repris, pas dupliqué.
- La session finit par expirer : déconnexion, changement de mot de passe, ou décision d'Amazon. Le site l'indique, et il suffit de recoller les cookies.

> [!WARNING]
> Les cookies d'une session Amazon valent une connexion à votre compte : ne les partagez avec personne. Amazon interdit en principe les accès automatisés, et peut demander un captcha ou couper la session. Si Amazon change ses pages, la lecture peut cesser de fonctionner jusqu'à une mise à jour. **La lecture des e-mails reste la méthode la plus fiable.**

## Configuration (`.env`)

Tous les réglages se font dans l'interface. Vous pouvez aussi les mettre dans un fichier `.env`, à créer à partir de [`.env.example`](.env.example). Ce fichier n'est jamais versionné.

| Variable | Rôle |
| --- | --- |
| `APP_PASSWORD` | Mot de passe demandé pour ouvrir le site. **Indispensable s'il est accessible depuis Internet.** |
| `DISCORD_WEBHOOK_URL` | Webhook Discord qui reçoit les notifications. |
| `TRACK17_API_KEY` | Clé API 17TRACK. |
| `LAPOSTE_API_KEY` | Clé API La Poste « Suivi v2 ». |
| `IMAP_USER`, `IMAP_PASSWORD`, `IMAP_HOST`, `IMAP_FOLDER` | Première boîte mail à relever. Les suivantes s'ajoutent dans le site. |
| `AMAZON_DOMAIN` | Site Amazon (`amazon.fr` par défaut). |
| `AMAZON_HOUR` | Heure de la synchronisation Amazon quotidienne, de `0` à `23`. `-1` pour la désactiver. |
| `HOST`, `PORT` | Adresse et port d'écoute. Par défaut `127.0.0.1:8000`. |
| `PUSH_CONTACT` | Contact transmis aux services de push, par exemple `mailto:vous@exemple.fr`. |
| `UPDATE_REPO`, `UPDATE_BRANCH`, `UPDATE_TOKEN`, `UPDATE_MINUTES`, `AUTO_UPDATE` | Mise à jour automatique (voir plus bas). |
| `LOG_LEVEL` | `DEBUG` pour des logs plus détaillés. |
| `TRACKER_DB` | Emplacement de la base SQLite (par défaut `data/tracker.db`). |

## Mettre le site en ligne

**Sur un serveur ou chez un hébergeur** (VPS, Raspberry Pi, Pterodactyl…), la commande de démarrage est `python run.py`.

- Le port attribué par l'hébergeur (`SERVER_PORT`) est repris automatiquement, et le site écoute alors sur toutes les interfaces.
- Ailleurs, définissez `HOST=0.0.0.0` et `PORT` dans `.env`.

**Avec un nom de domaine en HTTPS**, nécessaire pour les notifications du navigateur :

1. Placez le site derrière un proxy qui fournit le certificat : Cloudflare, Caddy, Nginx, Traefik…
2. Avec **Cloudflare**, le plus simple est un **Cloudflare Tunnel** (`cloudflared`). Il relie `colis.exemple.fr` à `http://localhost:PORT` sans ouvrir de port sur votre box.
3. Un simple enregistrement DNS ne suffit pas pour un port autre que 80/443 : un DNS pointe vers une adresse IP, pas vers un port.

**Définissez toujours `APP_PASSWORD`** dès que le site est joignable depuis le réseau.

## Mise à jour automatique depuis GitHub

Avec `UPDATE_REPO=proprietaire/depot` dans `.env`, le site vérifie le dépôt toutes les 2 minutes et à chaque démarrage. À chaque nouveau commit sur la branche suivie, il :

1. télécharge la nouvelle version ;
2. installe les dépendances si `requirements.txt` a changé ;
3. vérifie qu'elle démarre, puis l'installe et redémarre tout seul.

Discord et le navigateur sont prévenus.

- **Version cassée** : si la nouvelle version ne démarre pas, elle est refusée et le site continue sur l'ancienne.
- **Jamais touchés** : `.env` et `data/`, c'est-à-dire vos réglages et vos colis.
- **Dépôt public** : aucun jeton nécessaire.
- **Dépôt privé** : jeton GitHub « fine-grained » limité au dépôt, permission *Contents* en lecture seule, dans `UPDATE_TOKEN`.
- **Branche suivie** : la branche par défaut, ou `UPDATE_BRANCH`. Réglez `AUTO_UPDATE=0` pour désactiver.

> [!CAUTION]
> Le serveur exécute le code du dépôt qu'il suit. Ne suivez qu'un dépôt que vous contrôlez (le vôtre ou votre fork), jamais celui de quelqu'un d'autre.

## Logs et diagnostic

- **Console du serveur** :
  - au démarrage, un résumé de ce qui est relié ;
  - ensuite, chaque relève d'e-mails, synchronisation Amazon, envoi Discord et erreur, avec l'heure et le module (`amazon`, `mail`, `discord`, `tracker`, `site`).
- **Console du navigateur** (F12 → Console) : les lignes `[Colis]` détaillent chaque appel au serveur et chaque erreur.
- **Amazon** : si aucune commande n'est lue, une copie de la page reçue est enregistrée dans `data/amazon-debug.html` pour diagnostic. Elle contient vos données personnelles : ne la partagez pas.

Les mots de passe et les valeurs des cookies ne sont jamais écrits dans les logs.

## Développement

```text
app/
  main.py       API FastAPI, pages et connexion
  carriers.py   reconnaissance des liens et numéros de suivi
  providers.py  suivi automatique La Poste et 17TRACK
  mailbox.py    lecture des e-mails (IMAP)
  amazon.py     connecteur Amazon (expérimental)
  tracker.py    tâche de fond : vérifications, relances, archivage
  notifier.py   messages Discord
  push.py       notifications Web Push (VAPID, chiffrement aes128gcm)
  updater.py    mise à jour automatique depuis GitHub
  auth.py       mot de passe du site et sessions
  db.py         base SQLite
  logs.py       format des logs
static/         interface : HTML, CSS et JavaScript, sans dépendance ni étape de build
tests/          tests (pytest)
```

Lancer les tests :

```bash
pip install pytest httpx
```

```bash
python -m pytest
```

## Sécurité et vie privée

- **Tout reste chez vous.** Les données sont dans `data/` (SQLite) et les réglages dans `.env` ; aucun des deux n'est versionné. Le site ne contacte que les services que vous branchez.
- **En local**, le site n'écoute que sur `127.0.0.1` et ne demande pas de mot de passe.
- **Accessible depuis le réseau**, définissez `APP_PASSWORD` :
  - le site affiche une page de connexion ;
  - la session dure 30 jours par appareil ;
  - une adresse est bloquée 5 minutes après 8 mots de passe faux.
- **Secrets stockés en clair** : les mots de passe des boîtes mail et les cookies Amazon sont dans la base locale. Utilisez des mots de passe d'application, révocables à tout moment, et protégez l'accès au serveur.
- **Cookies Amazon** : ils ne sont envoyés qu'aux domaines Amazon, jamais ailleurs, même en cas de redirection.

## Avertissement

Projet personnel, sans lien avec Amazon, La Poste, Colissimo, Chronopost, 17TRACK, Discord ni aucune des marques citées, qui appartiennent à leurs propriétaires respectifs. Il est fourni tel quel, sans garantie. Vous restez responsable de l'usage que vous en faites, notamment du respect des conditions d'utilisation des services que vous y reliez.
