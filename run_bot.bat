@echo off
setlocal EnableDelayedExpansion

cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

echo [Bot Analyzer] Preparing local run...

if not exist ".env" (
    echo.
    echo ERROR: .env file was not found.
    echo Create .env from .env.example and fill in your Telegram and OpenRouter keys.
    echo.
    pause
    exit /b 1
)

set "PYTHON_CMD="
py -3 --version >nul 2>nul
if not errorlevel 1 set "PYTHON_CMD=py -3"

if not defined PYTHON_CMD (
    python --version >nul 2>nul
    if not errorlevel 1 set "PYTHON_CMD=python"
)

if not defined PYTHON_CMD (
    echo.
    echo ERROR: Python was not found.
    echo Install Python 3.11+ from https://www.python.org/downloads/
    echo During install, enable "Add python.exe to PATH".
    echo.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment...
    %PYTHON_CMD% -m venv .venv
    if errorlevel 1 goto setup_failed
)

set "VENV_PY=.venv\Scripts\python.exe"
set "REQ_HASH_FILE=.venv\requirements.sha256"

for /f "skip=1 tokens=1" %%H in ('certutil -hashfile requirements.txt SHA256 2^>nul') do (
    if not "%%H"=="CertUtil:" (
        set "REQ_HASH=%%H"
        goto got_hash
    )
)

:got_hash
set "INSTALL_DEPS=1"
if exist "%REQ_HASH_FILE%" (
    set /p OLD_REQ_HASH=<"%REQ_HASH_FILE%"
    if "!OLD_REQ_HASH!"=="!REQ_HASH!" set "INSTALL_DEPS=0"
)

if "!INSTALL_DEPS!"=="1" (
    echo Installing dependencies...
    "%VENV_PY%" -m pip install --upgrade pip
    if errorlevel 1 goto setup_failed

    "%VENV_PY%" -m pip install -r requirements.txt
    if errorlevel 1 goto setup_failed

    >"%REQ_HASH_FILE%" echo %REQ_HASH%
) else (
    echo Dependencies are already installed.
)

if not exist "sessions" mkdir sessions

echo.
echo Starting Bot Analyzer...
echo If this is the first launch, Telethon may ask for phone, code, and 2FA password.
echo.

"%VENV_PY%" main.py
set "EXIT_CODE=%ERRORLEVEL%"

echo.
echo Bot stopped with exit code %EXIT_CODE%.
pause
exit /b %EXIT_CODE%

:setup_failed
echo.
echo ERROR: Setup failed. Check the messages above.
pause
exit /b 1
