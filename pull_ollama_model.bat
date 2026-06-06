@echo off
set "OLLAMA_MODELS=%~dp0ollama-models"
"%~dp0ollama-bin\ollama.exe" pull qwen2.5:0.5b
