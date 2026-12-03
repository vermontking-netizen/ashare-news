@echo off
chcp 65001 >nul
cd /d "%~dp0"
python local_sync.py --report >> report_gen.log 2>&1
