#!/usr/bin/env python3
"""Register or inspect the Telegram webhook for the Vercel deployment.

Reads TELEGRAM_TOKEN and TELEGRAM_WEBHOOK_SECRET from environment variables
or from the repo-root `.env.json` file without ever printing secret values.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_WEBHOOK_URL = "https://bolivares-dolares-bot.vercel.app/api/webhook"
REPO_ROOT = Path(__file__).resolve().parent.parent
ENV_JSON_PATH = REPO_ROOT / ".env.json"
TOKEN_URL_RE = re.compile(r"/bot[^/\s]+/")


def _scrub(text: str) -> str:
    return TOKEN_URL_RE.sub("/bot<REDACTED>/", text)


def _load_config() -> tuple[str, str]:
    file_cfg: dict[str, str] = {}
    if ENV_JSON_PATH.is_file():
        with ENV_JSON_PATH.open("r", encoding="utf-8") as fh:
            loaded = json.load(fh)
            if isinstance(loaded, dict):
                file_cfg = loaded

    token = (os.environ.get("TELEGRAM_TOKEN") or file_cfg.get("TELEGRAM_TOKEN") or "").strip()
    secret = (
        os.environ.get("TELEGRAM_WEBHOOK_SECRET")
        or file_cfg.get("TELEGRAM_WEBHOOK_SECRET")
        or ""
    ).strip()
    return token, secret


def _call_telegram(token: str, method: str, payload: dict | None = None) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"Telegram API HTTP {exc.code}: {_scrub(body)}") from None
    except urllib.error.URLError as exc:
        raise SystemExit(f"Network error calling Telegram API: {_scrub(str(exc.reason))}") from None


def main() -> int:
    parser = argparse.ArgumentParser(description="Configure or inspect the Telegram bot webhook.")
    parser.add_argument(
        "--url",
        default=DEFAULT_WEBHOOK_URL,
        help=f"Webhook URL to register (default: {DEFAULT_WEBHOOK_URL})",
    )
    parser.add_argument(
        "--info",
        action="store_true",
        help="Only inspect current Telegram webhook configuration (getWebhookInfo).",
    )
    parser.add_argument(
        "--drop-pending",
        action="store_true",
        help="Drop pending Telegram updates when setting the webhook.",
    )
    args = parser.parse_args()

    token, secret = _load_config()
    if not token:
        raise SystemExit("Error: TELEGRAM_TOKEN not found in environment or .env.json")

    if args.info:
        result = _call_telegram(token, "getWebhookInfo")
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    if not secret:
        raise SystemExit("Error: TELEGRAM_WEBHOOK_SECRET not found in environment or .env.json")

    payload = {
        "url": args.url,
        "secret_token": secret,
        "allowed_updates": ["message", "inline_query"],
        "drop_pending_updates": args.drop_pending,
    }
    result = _call_telegram(token, "setWebhook", payload)
    print(json.dumps(result, indent=2, ensure_ascii=False))

    info = _call_telegram(token, "getWebhookInfo")
    print("\nCurrent webhook info:")
    print(json.dumps(info, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
