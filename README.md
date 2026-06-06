# bot_analyzer

Telegram-бот для анализа сообщений из чата через AI.

## Быстрый старт

1. Заполните `.env`.
2. Подключите сервисный Telegram-аккаунт для Telethon:

```powershell
.\auth_user.bat
```

3. Запустите бота:

```powershell
.\run.bat
```

## Что нужно в `.env`

```text
TG_API_ID=
TG_API_HASH=
TG_BOT_TOKEN=
BOT_USERNAME=
AI_API_KEY=
AI_PROVIDER=ollama
AI_MODEL=gpt-4o-mini
AI_BASE_URL=https://api.openai.com/v1
OLLAMA_BASE_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen2.5:0.5b
```

Для локальной модели установите Ollama и скачайте модель:

```powershell
ollama pull qwen2.5:0.5b
ollama run qwen2.5:0.5b
```

В локальной Windows-настройке этого проекта можно использовать bundled Ollama:

```powershell
.\start_ollama.bat
.\pull_ollama_model.bat
```

## Совместная работа в master

Перед началом работы:

```powershell
git pull
```

После изменений:

```powershell
git add .
git commit -m "Описание изменений"
git push
```
