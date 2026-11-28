@echo off
cd /d "%~dp0"
title Reel Studio Flow
if exist ".venv\Scripts\python.exe" (".venv\Scripts\python.exe" studio.py) else (python studio.py)
pause
