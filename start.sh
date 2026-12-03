#!/bin/sh
# Lance le site : installe ce qu'il faut au premier démarrage, puis ouvre le navigateur.
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  echo "Première installation, un instant..."
  python3 -m venv .venv
  .venv/bin/python -m pip install -q -r requirements.txt
fi
[ -f .env ] || cp .env.example .env
exec .venv/bin/python run.py
