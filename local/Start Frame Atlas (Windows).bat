@echo off
rem Double-click to open Frame Atlas. No window stays open; quit with the Quit button inside Frame Atlas.
set "PY="
py -3.12 -c "" >nul 2>nul && set "PY=pyw -3.12"
if not defined PY py -3.11 -c "" >nul 2>nul && set "PY=pyw -3.11"
if not defined PY set "PY=pythonw"
start "" %PY% "%~dp0frameatlas_launcher.py" --app
