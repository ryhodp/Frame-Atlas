@echo off
title Frame Atlas
rem Double-click to open Frame Atlas. Keep this window open; press Enter in it to quit.
set "PYCMD="
py -3.12 -c "" >nul 2>nul && set "PYCMD=py -3.12"
if not defined PYCMD py -3.11 -c "" >nul 2>nul && set "PYCMD=py -3.11"
if not defined PYCMD set "PYCMD=python"
%PYCMD% "%~dp0frameatlas_launcher.py"
echo.
pause
