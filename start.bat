@echo off
cd /d "%~dp0"
py --version || (echo Python not found. Install it from python.org & pause & exit /b)
py -m pip install playwright openpyxl
py -m playwright install chromium
start "" pyw vk_moder.py
exit
