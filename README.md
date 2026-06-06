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
AI_MODEL=gpt-4o-mini
AI_BASE_URL=https://api.openai.com/v1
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
