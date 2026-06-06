from getpass import getpass
from pathlib import Path


ENV_PATH = Path(".env")


def read_existing_env() -> dict[str, str]:
    values: dict[str, str] = {}
    if not ENV_PATH.exists():
        return values

    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def ask(name: str, current: str = "", secret: bool = False) -> str:
    suffix = " оставить текущее" if current else " обязательно"
    prompt = f"{name} ({suffix}): "
    value = getpass(prompt) if secret else input(prompt)
    return value.strip() or current


def main():
    current = read_existing_env()

    values = {
        "TG_API_ID": ask("TG_API_ID", current.get("TG_API_ID", "")),
        "TG_API_HASH": ask("TG_API_HASH", current.get("TG_API_HASH", ""), secret=True),
        "TG_BOT_TOKEN": ask("TG_BOT_TOKEN", current.get("TG_BOT_TOKEN", ""), secret=True),
        "BOT_USERNAME": ask("BOT_USERNAME", current.get("BOT_USERNAME", "")),
        "AI_API_KEY": ask("AI_API_KEY", current.get("AI_API_KEY", ""), secret=True),
        "AI_MODEL": ask("AI_MODEL", current.get("AI_MODEL", "gpt-4o-mini")),
        "AI_BASE_URL": ask(
            "AI_BASE_URL",
            current.get("AI_BASE_URL", "https://api.openai.com/v1"),
        ),
    }

    missing = [key for key, value in values.items() if not value]
    if missing:
        print("Не заполнено: " + ", ".join(missing))
        raise SystemExit(1)

    ENV_PATH.write_text(
        "\n".join(
            [
                "# Telegram API: https://my.telegram.org",
                f"TG_API_ID={values['TG_API_ID']}",
                f"TG_API_HASH={values['TG_API_HASH']}",
                "",
                "# Telegram bot: @BotFather",
                f"TG_BOT_TOKEN={values['TG_BOT_TOKEN']}",
                f"BOT_USERNAME={values['BOT_USERNAME']}",
                "",
                "# AI API",
                f"AI_API_KEY={values['AI_API_KEY']}",
                f"AI_MODEL={values['AI_MODEL']}",
                f"AI_BASE_URL={values['AI_BASE_URL']}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    print(".env сохранён")


if __name__ == "__main__":
    main()
