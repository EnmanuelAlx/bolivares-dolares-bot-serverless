import io
import json
import logging
import os
import unittest
from email.message import Message
from unittest.mock import AsyncMock, MagicMock, patch

from api.webhook import MAX_BODY_BYTES, handle_webhook_request, handler


def _invoke_handler(
    method: str,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
) -> tuple[int, dict[str, str], dict]:
    instance = object.__new__(handler)
    msg = Message()
    for key, value in (headers or {}).items():
        msg[key] = value
    instance.headers = msg
    instance.rfile = io.BytesIO(body)
    instance.wfile = io.BytesIO()

    captured_status = {"code": None}
    captured_headers: dict[str, str] = {}

    def fake_send_response(code, message=None):
        captured_status["code"] = code

    def fake_send_header(key, value):
        captured_headers[key.lower()] = value

    instance.send_response = fake_send_response
    instance.send_header = fake_send_header
    instance.end_headers = lambda: None

    if method == "GET":
        instance.do_GET()
    elif method == "POST":
        instance.do_POST()
    else:
        raise ValueError(f"Unsupported method {method}")

    parsed_body = json.loads(instance.wfile.getvalue().decode("utf-8"))
    return captured_status["code"], captured_headers, parsed_body


class WebhookLoggingTests(unittest.TestCase):
    def test_httpx_and_httpcore_loggers_suppress_info_token_urls(self):
        self.assertGreaterEqual(
            logging.getLogger("httpx").level, logging.WARNING
        )
        self.assertGreaterEqual(
            logging.getLogger("httpcore").level, logging.WARNING
        )


class WebhookRequestHelperTests(unittest.TestCase):
    def test_fails_closed_when_webhook_secret_env_is_missing(self):
        bot_factory = MagicMock()
        with patch.dict(os.environ, {}, clear=True):
            with self.assertLogs("api.webhook", level="ERROR"):
                status, payload = handle_webhook_request(
                    headers={"X-Telegram-Bot-Api-Secret-Token": "anything"},
                    raw_body=b'{"update_id": 1}',
                    bot_factory=bot_factory,
                )

        self.assertEqual(status, 500)
        self.assertEqual(payload, {"error": "Webhook secret not configured"})
        bot_factory.assert_not_called()

    def test_rejects_missing_secret_token_header_with_401(self):
        bot_factory = MagicMock()
        status, payload = handle_webhook_request(
            headers={},
            raw_body=b'{"update_id": 1}',
            webhook_secret="super-secret",
            bot_factory=bot_factory,
        )

        self.assertEqual(status, 401)
        self.assertEqual(payload, {"error": "Unauthorized"})
        bot_factory.assert_not_called()

    def test_rejects_wrong_secret_token_before_parsing_json(self):
        bot_factory = MagicMock()
        status, payload = handle_webhook_request(
            headers={"X-Telegram-Bot-Api-Secret-Token": "wrong-secret"},
            raw_body=b"{not valid json",
            webhook_secret="super-secret",
            bot_factory=bot_factory,
        )

        self.assertEqual(status, 401)
        self.assertEqual(payload, {"error": "Unauthorized"})
        bot_factory.assert_not_called()

    def test_rejects_non_ascii_secret_token_with_401_instead_of_type_error(self):
        bot_factory = MagicMock()
        status, payload = handle_webhook_request(
            headers={"X-Telegram-Bot-Api-Secret-Token": "contraseña-🔐"},
            raw_body=b'{"update_id": 1}',
            webhook_secret="super-secret",
            bot_factory=bot_factory,
        )

        self.assertEqual(status, 401)
        self.assertEqual(payload, {"error": "Unauthorized"})
        bot_factory.assert_not_called()

    def test_accepts_valid_secret_case_insensitively_and_invokes_bot(self):
        mock_bot = MagicMock()
        mock_bot.get_response = AsyncMock(return_value="ok")
        bot_factory = MagicMock(return_value=mock_bot)

        update_payload = {"update_id": 42}
        for header_name in (
            "X-Telegram-Bot-Api-Secret-Token",
            "x-telegram-bot-api-secret-token",
            "X-TELEGRAM-BOT-API-SECRET-TOKEN",
        ):
            mock_bot.get_response.reset_mock()
            status, payload = handle_webhook_request(
                headers={header_name: "super-secret"},
                raw_body=json.dumps(update_payload).encode("utf-8"),
                webhook_secret="super-secret",
                bot_factory=bot_factory,
            )
            self.assertEqual(status, 200)
            self.assertEqual(payload, {"ok": True})
            mock_bot.get_response.assert_awaited_once_with(update_payload)

    def test_rejects_oversized_body_with_413(self):
        bot_factory = MagicMock()
        oversized = b"x" * (MAX_BODY_BYTES + 1)
        status, payload = handle_webhook_request(
            headers={"X-Telegram-Bot-Api-Secret-Token": "super-secret"},
            raw_body=oversized,
            webhook_secret="super-secret",
            bot_factory=bot_factory,
        )

        self.assertEqual(status, 413)
        self.assertEqual(payload, {"error": "Payload too large"})
        bot_factory.assert_not_called()

    def test_rejects_invalid_utf8_malformed_json_and_non_dict_json(self):
        bot_factory = MagicMock()
        headers = {"X-Telegram-Bot-Api-Secret-Token": "super-secret"}

        for raw_body in (
            b"\xff\xfe",
            b"{invalid json",
            b"[1, 2, 3]",
            b'"just a string"',
            b"123",
            b"null",
        ):
            status, payload = handle_webhook_request(
                headers=headers,
                raw_body=raw_body,
                webhook_secret="super-secret",
                bot_factory=bot_factory,
            )
            self.assertEqual(status, 400)
            self.assertEqual(payload, {"error": "Invalid JSON payload"})

        bot_factory.assert_not_called()


class WebhookHTTPHandlerTests(unittest.TestCase):
    def test_get_health_check_returns_200_ok_with_no_store(self):
        status, headers, body = _invoke_handler("GET")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(body, {"status": "ok"})

    def test_post_rejects_missing_or_invalid_content_length(self):
        status, _, body = _invoke_handler("POST", headers={})
        self.assertEqual(status, 400)
        self.assertIn("error", body)

        status, _, body = _invoke_handler(
            "POST", headers={"Content-Length": "abc"}
        )
        self.assertEqual(status, 400)
        self.assertIn("error", body)

        status, _, body = _invoke_handler(
            "POST", headers={"Content-Length": "-5"}
        )
        self.assertEqual(status, 400)
        self.assertIn("error", body)

    def test_post_rejects_oversized_content_length_with_413(self):
        status, _, body = _invoke_handler(
            "POST", headers={"Content-Length": str(MAX_BODY_BYTES + 1)}
        )
        self.assertEqual(status, 413)
        self.assertEqual(body, {"error": "Payload too large"})

    @patch("api.webhook.TelegramBot")
    def test_post_end_to_end_via_http_handler(self, mock_bot_cls):
        mock_bot = MagicMock()
        mock_bot.get_response = AsyncMock(return_value="ok")
        mock_bot_cls.return_value = mock_bot

        raw = json.dumps({"update_id": 77}).encode("utf-8")
        with patch.dict(
            os.environ, {"TELEGRAM_WEBHOOK_SECRET": "test-secret"}, clear=False
        ):
            status, headers, body = _invoke_handler(
                "POST",
                headers={
                    "Content-Length": str(len(raw)),
                    "X-Telegram-Bot-Api-Secret-Token": "test-secret",
                },
                body=raw,
            )

        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(body, {"ok": True})
        mock_bot.get_response.assert_awaited_once_with({"update_id": 77})


if __name__ == "__main__":
    unittest.main()
