@echo off
rem Double-cliquez sur ce fichier : installe ce qu'il faut puis ouvre le site.
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py) || (set PY=python)
if not exist .venv (
  echo Premiere installation, un instant...
  %PY% -m venv .venv || goto :error
  .venv\Scripts\python -m pip install -q -r requirements.txt || goto :error
)
if not exist .env copy .env.example .env >nul
.venv\Scripts\python run.py
goto :eof
:error
echo.
echo Installation impossible. Verifiez que Python 3.9 ou plus est installe : https://www.python.org/downloads/
pause
