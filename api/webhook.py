import asyncio
import hmac
import json
import logging
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler

from bot import TelegramBot
from bot.constants import get_webhook_secret

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

log = logging.getLogger(__name__)

MAX_BODY_BYTES = 1_048_576  # 1 MiB
SECRET_HEADER_NAME = "x-telegram-bot-api-secret-token"


def _get_header_case_insensitive(
    headers: Mapping[str, str], target_name: str
) -> str | None:
    target_lower = target_name.lower()
    for key, value in headers.items():
        if key.lower() == target_lower:
            return value
    return None


def handle_webhook_request(
    headers: Mapping[str, str],
    raw_body: bytes,
    webhook_secret: str | None = None,
    bot_factory: Callable[[], TelegramBot] | None = None,
) -> tuple[int, dict]:
    if len(raw_body) > MAX_BODY_BYTES:
        return 413, {"error": "Payload too large"}

    expected_secret = (
        get_webhook_secret() if webhook_secret is None else webhook_secret
    )
    if not expected_secret:
        log.error("TELEGRAM_WEBHOOK_SECRET is not configured")
        return 500, {"error": "Webhook secret not configured"}

    provided_token = _get_header_case_insensitive(headers, SECRET_HEADER_NAME)
    if not provided_token or not hmac.compare_digest(
        provided_token.encode("utf-8"), expected_secret.encode("utf-8")
    ):
        return 401, {"error": "Unauthorized"}

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return 400, {"error": "Invalid JSON payload"}

    if not isinstance(payload, dict):
        return 400, {"error": "Invalid JSON payload"}

    factory = TelegramBot if bot_factory is None else bot_factory
    try:
        tg_bot = factory()
        asyncio.run(tg_bot.get_response(payload))
    except Exception as exc:
        log.error("Unhandled webhook error (%s)", type(exc).__name__)
        return 500, {"error": "Internal server error"}

    return 200, {"ok": True}


class handler(BaseHTTPRequestHandler):
    def _send_json(self, status_code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._send_json(200, {"status": "ok"})

    def do_POST(self) -> None:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self._send_json(400, {"error": "Missing Content-Length header"})
            return
        try:
            content_length = int(raw_length)
        except ValueError:
            self._send_json(400, {"error": "Invalid Content-Length header"})
            return
        if content_length < 0:
            self._send_json(400, {"error": "Invalid Content-Length header"})
            return
        if content_length > MAX_BODY_BYTES:
            self._send_json(413, {"error": "Payload too large"})
            return

        raw_body = self.rfile.read(content_length)
        status_code, response_payload = handle_webhook_request(
            self.headers, raw_body
        )
        self._send_json(status_code, response_payload)

    def log_message(self, format: str, *args) -> None:
        return
