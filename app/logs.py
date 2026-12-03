"""Journal affiché dans la console du serveur : heure, module, message. Jamais de mot de passe ni de cookie."""
from __future__ import annotations

import logging
import os

FORMAT = "%(asctime)s  %(levelname)-7s %(name)-8s %(message)s"


def setup() -> None:
    root = logging.getLogger()
    level = logging.DEBUG if os.environ.get("LOG_LEVEL", "").upper() == "DEBUG" else logging.INFO
    if not any(getattr(h, "_colis", False) for h in root.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter(FORMAT, datefmt="%H:%M:%S"))
        handler._colis = True
        for old in list(root.handlers):
            root.removeHandler(old)
        root.addHandler(handler)
    root.setLevel(level)
    for noisy in ("urllib3", "requests", "httpx", "multipart"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
