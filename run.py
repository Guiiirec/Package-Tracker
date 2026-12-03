"""Lance le site : python run.py"""
import os
import threading
import webbrowser
from pathlib import Path

import uvicorn

if __name__ == "__main__":
    env = Path(__file__).with_name(".env")
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip("'\""))
    # Chez un hébergeur (Pterodactyl, etc.), le port est imposé par SERVER_PORT et il faut écouter sur 0.0.0.0.
    hosted = "SERVER_PORT" in os.environ
    host = os.environ.get("HOST") or ("0.0.0.0" if hosted else "127.0.0.1")
    port = int(os.environ.get("PORT") or os.environ.get("SERVER_PORT") or 8000)
    url = f"http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}"
    print(f"Suivi de colis : {url}  (Ctrl+C pour arrêter)")
    if host != "127.0.0.1" and not os.environ.get("APP_PASSWORD"):
        print("ATTENTION : le site est accessible depuis le réseau sans mot de passe. Définissez APP_PASSWORD dans .env.")

    from app import logs
    logs.setup()
    from app import updater
    if updater.enabled():
        # Avant de démarrer : on part toujours de la dernière version publiée sur GitHub.
        if updater.check_and_update() == "updated":
            updater.restart()
        print(f"Mise à jour automatique active ({updater.repo()}, version {updater.current()[:7] or 'inconnue'}).")
        updater.start_background()

    if not hosted and os.environ.get("NO_BROWSER") != "1":
        threading.Timer(1.5, webbrowser.open, args=(url,)).start()
    uvicorn.run("app.main:app", host=host, port=port)
