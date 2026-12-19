#!/usr/bin/env python3
"""Register or inspect the Telegram bot Menu commands (setMyCommands / getMyCommands).

Reads TELEGRAM_TOKEN from environment variables or from the repo-root `.env.json`
file without ever printing secret values.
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

REPO_ROOT = Path(__file__).resolve().parent.parent
ENV_JSON_PATH = REPO_ROOT / ".env.json"
TOKEN_URL_RE = re.compile(r"/bot[^/\s]+/")

BOT_COMMANDS: list[dict[str, str]] = [
    {
        "command": "bcv",
        "description": "Convertir USD a bolívares (tasa BCV)",
    },
    {
        "command": "bs",
        "description": "Convertir bolívares a USD (tasa BCV)",
    },
]


def _scrub(text: str) -> str:
    return TOKEN_URL_RE.sub("/bot<REDACTED>/", text)


def _load_token() -> str:
    file_cfg: dict[str, str] = {}
    if ENV_JSON_PATH.is_file():
        with ENV_JSON_PATH.open("r", encoding="utf-8") as fh:
            loaded = json.load(fh)
            if isinstance(loaded, dict):
                file_cfg = loaded

    return (os.environ.get("TELEGRAM_TOKEN") or file_cfg.get("TELEGRAM_TOKEN") or "").strip()


def _call_telegram(token: str, method: str, payload: dict | None = None) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(
        url, data=data, headers=headers, method="POST" if data else "GET"
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"Telegram API HTTP {exc.code}: {_scrub(body)}") from None
    except urllib.error.URLError as exc:
        raise SystemExit(
            f"Network error calling Telegram API: {_scrub(str(exc.reason))}"
        ) from None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Configure or inspect the Telegram bot Menu commands."
    )
    parser.add_argument(
        "--info",
        action="store_true",
        help="Only inspect current Telegram Menu commands (getMyCommands).",
    )
    args = parser.parse_args()

    token = _load_token()
    if not token:
        raise SystemExit("Error: TELEGRAM_TOKEN not found in environment or .env.json")

    if args.info:
        for label, payload in [
            ("default", None),
            ("default (es)", {"language_code": "es"}),
            ("all_private_chats", {"scope": {"type": "all_private_chats"}}),
            (
                "all_private_chats (es)",
                {"scope": {"type": "all_private_chats"}, "language_code": "es"},
            ),
        ]:
            result = _call_telegram(token, "getMyCommands", payload)
            print(f"=== {label} ===")
            print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    result = _call_telegram(token, "setMyCommands", {"commands": BOT_COMMANDS})
    print("setMyCommands (default):")
    print(json.dumps(result, indent=2, ensure_ascii=False))

    # Remove any stale Spanish-specific override so Spanish clients inherit `default`.
    deleted_es = _call_telegram(token, "deleteMyCommands", {"language_code": "es"})
    print("\ndeleteMyCommands (es):")
    print(json.dumps(deleted_es, indent=2, ensure_ascii=False))

    current = _call_telegram(token, "getMyCommands")
    print("\nCurrent bot commands (default):")
    print(json.dumps(current, indent=2, ensure_ascii=False))

    current_es = _call_telegram(token, "getMyCommands", {"language_code": "es"})
    print("\nCurrent bot commands (es override):")
    print(json.dumps(current_es, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
