@echo off
set "OLLAMA_MODELS=%~dp0ollama-models"
"%~dp0ollama-bin\ollama.exe" serve
