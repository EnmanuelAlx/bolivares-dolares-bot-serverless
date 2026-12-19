import os

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")


def get_telegram_token() -> str | None:
    return os.environ.get("TELEGRAM_TOKEN")


def get_webhook_secret() -> str | None:
    return os.environ.get("TELEGRAM_WEBHOOK_SECRET")

