@echo off
set "OLLAMA_MODELS=%~dp0ollama-models"
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 -Uri 'http://127.0.0.1:11434' | Out-Null } catch { if (Test-Path '%~dp0ollama-bin\ollama.exe') { Start-Process -FilePath '%~dp0ollama-bin\ollama.exe' -ArgumentList 'serve' -WindowStyle Hidden; Start-Sleep -Seconds 3 } }"
"%~dp0.venv\Scripts\python.exe" "%~dp0main.py"
