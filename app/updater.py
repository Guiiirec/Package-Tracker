"""Mise à jour automatique depuis GitHub : dès qu'un commit arrive, le site se met à jour et redémarre.

Réglages (.env) : UPDATE_REPO=proprietaire/depot, UPDATE_TOKEN (dépôt privé), UPDATE_BRANCH, UPDATE_MINUTES.
Le fichier .env et le dossier data/ ne sont jamais touchés.
"""
from __future__ import annotations

import io
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from pathlib import Path

import requests

log = logging.getLogger("updater")
ROOT = Path(__file__).resolve().parent.parent
API = "https://api.github.com/repos/{repo}/{path}"
KEEP = {".env", "data", ".venv", ".git", "__pycache__", ".pytest_cache"}  # jamais remplacés ni supprimés
MANAGED_DIRS = ("app", "static", "tests")  # remplacés en entier (les fichiers disparus du dépôt sont retirés)


def repo() -> str:
    return os.environ.get("UPDATE_REPO", "").strip().strip("/")


def enabled() -> bool:
    return bool(repo()) and os.environ.get("AUTO_UPDATE", "1") != "0"


def _state_file() -> Path:
    return ROOT / "data" / "version.txt"


def current() -> str:
    try:
        return _state_file().read_text(encoding="utf-8").split()[0]
    except (OSError, IndexError):
        return ""


def _remember(sha: str, note: str = "") -> None:
    _state_file().parent.mkdir(parents=True, exist_ok=True)
    _state_file().write_text(f"{sha} {note}".strip() + "\n", encoding="utf-8")


def _get(path: str, **kwargs):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "site-updater",
               "X-GitHub-Api-Version": "2022-11-28"}
    token = os.environ.get("UPDATE_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return requests.get(API.format(repo=repo(), path=path), headers=headers, timeout=30, **kwargs)


def latest() -> dict | None:
    """Dernier commit de la branche suivie : {sha, message}. None si GitHub ne répond pas."""
    branch = os.environ.get("UPDATE_BRANCH", "").strip() or "HEAD"  # HEAD = branche par défaut du dépôt
    try:
        response = _get(f"commits/{branch}")
    except requests.RequestException as exc:
        log.warning("GitHub injoignable (%s)", exc.__class__.__name__)
        return None
    if response.status_code in (401, 403, 404):
        log.warning("GitHub refuse l'accès au dépôt %s (HTTP %s) : vérifiez UPDATE_REPO et UPDATE_TOKEN.",
                    repo(), response.status_code)
        return None
    if response.status_code != 200:
        log.warning("GitHub a répondu HTTP %s", response.status_code)
        return None
    data = response.json()
    return {"sha": data["sha"], "message": (data.get("commit", {}).get("message") or "").splitlines()[0][:200]}


def download(sha: str, target: Path) -> Path:
    """Télécharge et décompresse le dépôt à ce commit ; renvoie le dossier du code."""
    response = _get(f"zipball/{sha}")
    response.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        for name in archive.namelist():  # refuse tout chemin qui sortirait du dossier
            if name.startswith("/") or ".." in Path(name).parts:
                raise ValueError(f"Chemin suspect dans l'archive : {name}")
        archive.extractall(target)
    folders = [p for p in target.iterdir() if p.is_dir()]
    if len(folders) != 1 or not (folders[0] / "app" / "main.py").exists() or not (folders[0] / "run.py").exists():
        raise ValueError("L'archive ne contient pas le site attendu.")
    return folders[0]


def verify(source: Path) -> None:
    """La nouvelle version doit au moins se charger, sinon on garde l'ancienne."""
    env = {**os.environ, "TRACKER_NO_POLL": "1", "TRACKER_DB": str(source / "check.db")}
    result = subprocess.run([sys.executable, "-c", "import app.main"], cwd=source, env=env,
                            capture_output=True, text=True, timeout=120)
    (source / "check.db").unlink(missing_ok=True)
    if result.returncode != 0:
        raise RuntimeError("La nouvelle version ne démarre pas : " + result.stderr.strip().splitlines()[-1][:300])


def install_requirements(source: Path, root: Path | None = None) -> None:
    """Installe les dépendances de la nouvelle version si elles ont changé (avant de la tester)."""
    root = root or ROOT
    old_requirements = (root / "requirements.txt").read_text(encoding="utf-8") if (root / "requirements.txt").exists() else ""
    new_requirements = (source / "requirements.txt").read_text(encoding="utf-8") if (source / "requirements.txt").exists() else ""
    if new_requirements and new_requirements != old_requirements:
        result = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", str(source / "requirements.txt")],
                                capture_output=True, text=True, timeout=600)
        if result.returncode != 0:
            raise RuntimeError("Installation des dépendances impossible : " + result.stderr.strip().splitlines()[-1][:300])


def install(source: Path, root: Path | None = None) -> None:
    """Copie la nouvelle version par-dessus l'actuelle, sans toucher à .env ni à data/."""
    root = root or ROOT
    for item in source.iterdir():
        if item.name in KEEP:
            continue
        destination = root / item.name
        if item.is_dir():
            if item.name in MANAGED_DIRS and destination.exists():
                shutil.rmtree(destination)
            shutil.copytree(item, destination, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(item, destination)


def check_and_update() -> str:
    """Renvoie 'updated' (il faut redémarrer), 'current', 'failed' ou 'unreachable'."""
    head = latest()
    if head is None:
        return "unreachable"
    known = current()
    if head["sha"] == known:
        return "current"
    try:
        failed = _state_file().read_text(encoding="utf-8")
    except OSError:
        failed = ""
    if f"failed:{head['sha']}" in failed:
        return "failed"  # déjà essayée : on attend le prochain commit

    log.info("Nouvelle version %s : %s", head["sha"][:7], head["message"])
    try:
        with tempfile.TemporaryDirectory() as folder:
            source = download(head["sha"], Path(folder))
            install_requirements(source)
            verify(source)
            install(source)
    except Exception as exc:
        log.error("Mise à jour %s abandonnée : %s", head["sha"][:7], exc)
        _remember(known or "inconnue", f"failed:{head['sha']}")
        _announce(f"Mise à jour {head['sha'][:7]} abandonnée", f"{exc}. Le site continue avec la version précédente.", False)
        return "failed"

    _remember(head["sha"])
    _announce(f"Site mis à jour ({head['sha'][:7]})", head["message"], True)
    return "updated"


def _announce(title: str, body: str, ok: bool) -> None:
    try:
        from . import db, notifier
        db.init()
        db.add_notice(title, body[:300], None, None)
        notifier.send({"embeds": [{"title": ("🚀 " if ok else "⚠️ ") + title, "description": body[:1000],
                                   "color": 0x1FB86B if ok else 0xE5484D}]})
    except Exception:  # prévenir est un plus, jamais un blocage
        log.exception("Annonce de mise à jour impossible")


def restart() -> None:
    """Relance le site avec le nouveau code (même commande, même environnement)."""
    log.info("Redémarrage sur la nouvelle version…")
    sys.stdout.flush()
    os.execv(sys.executable, [sys.executable, *sys.argv])


def start_background() -> None:
    minutes = max(1, int(os.environ.get("UPDATE_MINUTES", "2") or 2))

    def loop() -> None:
        stop = threading.Event()
        while not stop.wait(minutes * 60):
            try:
                if check_and_update() == "updated":
                    restart()
            except Exception:
                log.exception("Erreur pendant la recherche de mise à jour")

    threading.Thread(target=loop, name="updater", daemon=True).start()
