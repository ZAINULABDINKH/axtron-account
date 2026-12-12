@echo off
rem Starts the Axtron bill scanner. Keep this window open while scanning.
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set PYTHONUNBUFFERED=1
python -m axtron_scanner
pause
