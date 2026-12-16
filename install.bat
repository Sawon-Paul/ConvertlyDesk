@echo off
setlocal
cd /d "%~dp0"
title Universal Converter - setup

echo === Universal Converter setup ===
echo.
python --version >nul 2>&1
if errorlevel 1 (
    echo Python was not found. Install it from https://www.python.org/downloads/
    echo ^(tick "Add python.exe to PATH"^), then run this file again.
    pause
    exit /b 1
)

echo [1/3] Installing Python libraries...
python -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
    echo.
    echo Installing libraries failed - see the messages above.
    pause
    exit /b 1
)

echo.
echo [2/3] Checking FFmpeg (needed for audio and video)...
python -c "from uniconv.core import Tools; import sys; sys.exit(0 if Tools.ffmpeg() else 1)"
if errorlevel 1 (
    echo FFmpeg not found - installing it with winget...
    winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
)

echo.
echo [3/3] Creating Desktop and Start menu shortcuts...
python -m uniconv --make-shortcuts

echo.
python -m uniconv --tools
echo.
echo Done. Open "Universal Converter" from your Desktop or Start menu.
pause
