@echo off
chcp 65001 >nul
cd /d "%~dp0"
python local_sync.py >> local_sync.log 2>&1
