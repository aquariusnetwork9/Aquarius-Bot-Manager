@echo off
rem Double-click me. Everything else happens in your browser.
rem This file only (1) asks Windows for permission once (click Yes) and (2) hands off to bootstrap_win.ps1.
cd /d "%~dp0"

net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

title Aquarius Bot Manager - starting
echo Starting Aquarius Bot Manager. Your browser will open in a moment.
echo (First run downloads a few things, so it can take a minute. You can leave this window open.)
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0bootstrap_win.ps1"
if errorlevel 1 (
    echo.
    echo Something went wrong. The message above says what. Press any key to close.
    pause >nul
)
