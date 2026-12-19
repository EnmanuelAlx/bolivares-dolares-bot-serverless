import logging
import os
import ssl
import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import telegram

import bot as bot_module
from bot import MAX_ARG_LENGTH, MAX_ARGS, TelegramBot, parse_command
from bot.commands import (
    BCVCommand,
    BSCommand,
    CommandResponse,
    DefaultCommand,
    HelpCommand,
    ManualCommand,
    StartCommand,
)
from scrapper import (
    BCVScrapper,
    CACHE_TTL_SECONDS,
    MAX_RESPONSE_BYTES,
    REQUEST_TIMEOUT_SECONDS,
    Scrapper,
    _BCVSSLAdapter,
    _build_bcv_ssl_context,
    _get_http_session,
    clear_bcv_cache,
)
from scrapper.exceptions import CurrencyNotFoundException, NotValidAmount
from scrapper.models import MAX_AMOUNT_LENGTH, MAX_AMOUNTS, PriceCalculator


BCV_SAMPLE_HTML = b"""
<html>
  <body>
    <div id="dolar"><strong> 50,00000000 </strong></div>
  </body>
</html>
"""

BCV_UPDATED_HTML = b"""
<html>
  <body>
    <div id="dolar"><strong> 55,50000000 </strong></div>
  </body>
</html>
"""

BCV_MISSING_DOLAR_HTML = b"""
<html>
  <body>
    <div id="euro"><strong> 54,00000000 </strong></div>
  </body>
</html>
"""


def _make_message_update(
    text: str | None, chat_id: int = 12345, via_bot: bool = False
) -> dict:
    message = {
        "message_id": 1,
        "date": 1700000000,
        "chat": {"id": chat_id, "type": "private"},
        "from": {"id": chat_id, "is_bot": False, "first_name": "Test"},
    }
    if text is not None:
        message["text"] = text
    if via_bot:
        message["via_bot"] = {
            "id": 99999,
            "is_bot": True,
            "first_name": "BolivarDolarBot",
            "username": "BolivarDolarBot",
        }
    return {"update_id": 100, "message": message}


def _make_inline_query_update(query: str, query_id: str = "iq-1") -> dict:
    return {
        "update_id": 200,
        "inline_query": {
            "id": query_id,
            "from": {"id": 12345, "is_bot": False, "first_name": "Test"},
            "query": query,
            "offset": "",
        },
    }


def _mock_http_response(
    content: bytes, status_code: int = 200, chunks: list[bytes] | None = None
) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.content = content
    resp.iter_content.return_value = iter(
        chunks if chunks is not None else [content]
    )
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


class ParseCommandTests(unittest.TestCase):
    def test_parses_leading_bot_mention_from_switch_inline_query(self):
        command, args = parse_command("@BolivarDolarBot /bcv 10 20")
        self.assertEqual(command, "/bcv")
        self.assertEqual(args, ["10", "20"])

    def test_strips_bot_suffix_in_group_chats(self):
        command, args = parse_command("/BCV@BolivarDolarBot 10")
        self.assertEqual(command, "/bcv")
        self.assertEqual(args, ["10"])

    def test_handles_repeated_spaces_without_empty_tokens(self):
        command, args = parse_command("  /bcv   10    20   ")
        self.assertEqual(command, "/bcv")
        self.assertEqual(args, ["10", "20"])

    def test_handles_empty_or_mention_only_text(self):
        self.assertEqual(parse_command("   "), ("", []))
        self.assertEqual(parse_command("@BolivarDolarBot"), ("", []))

    def test_rejects_too_many_arguments(self):
        too_many = " ".join(["1"] * (MAX_ARGS + 1))
        with self.assertRaises(NotValidAmount):
            parse_command(f"/bcv {too_many}")

    def test_rejects_overly_long_argument(self):
        long_arg = "1" * (MAX_ARG_LENGTH + 1)
        with self.assertRaises(NotValidAmount):
            parse_command(f"/bcv {long_arg}")


class PriceCalculatorValidationTests(unittest.TestCase):
    def test_rejects_zero_and_negative_currency_price(self):
        for bad_rate in ("0", "0.00", Decimal("0"), Decimal("-10")):
            with self.assertRaises(NotValidAmount):
                PriceCalculator(currency_price=bad_rate)

    def test_rejects_trailing_newline_in_amount(self):
        calc = PriceCalculator(currency_price=Decimal("50"))
        with self.assertRaises(NotValidAmount):
            calc.validate_amounts(["10\n"])

    def test_rejects_overly_long_digits(self):
        calc = PriceCalculator(currency_price=Decimal("50"))
        with self.assertRaises(NotValidAmount):
            calc.validate_amounts(["9" * (MAX_AMOUNT_LENGTH + 1)])

    def test_rejects_too_many_amounts(self):
        calc = PriceCalculator(currency_price=Decimal("50"))
        with self.assertRaises(NotValidAmount):
            calc.validate_amounts(["1"] * (MAX_AMOUNTS + 1))


class CommandsKeyboardAndBehaviorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        clear_bcv_cache()

    async def test_start_command_returns_inline_keyboard(self):
        response = await StartCommand().execute([])
        self.assertIsInstance(response, CommandResponse)
        self.assertIn("/help", response.text)
        self.assertIsNotNone(response.reply_markup)
        keyboard = response.reply_markup.inline_keyboard
        self.assertEqual(len(keyboard), 2)
        self.assertEqual(keyboard[0][0].text, "💵 USD → Bs (BCV)")
        self.assertEqual(keyboard[0][0].switch_inline_query_current_chat, "/bcv ")
        self.assertEqual(keyboard[0][1].text, "🇻🇪 Bs → USD (BCV)")
        self.assertEqual(keyboard[0][1].switch_inline_query_current_chat, "/bs ")
        self.assertEqual(keyboard[1][0].text, "✏️ Tasa manual")
        self.assertEqual(
            keyboard[1][0].switch_inline_query_current_chat, "/manual "
        )

    async def test_help_command_returns_help_text_and_inline_keyboard(self):
        response = await HelpCommand().execute([])
        self.assertIsInstance(response, CommandResponse)
        self.assertIn("Los comandos disponibles son:", response.text)
        self.assertIn("/bcv", response.text)
        self.assertIn("/bs", response.text)
        self.assertIn("/manual", response.text)
        self.assertIsNotNone(response.reply_markup)
        self.assertEqual(len(response.reply_markup.inline_keyboard), 2)

    async def test_default_command_returns_command_response(self):
        response = await DefaultCommand().execute([])
        self.assertEqual(response, CommandResponse(text="Command not found"))

    @patch("bot.commands.BCVScrapper")
    async def test_empty_bcv_does_not_scrape_and_returns_button(
        self, mock_scrapper
    ):
        response = await BCVCommand().execute([])
        mock_scrapper.assert_not_called()
        self.assertIn("/bcv 10", response.text)
        self.assertIsNotNone(response.reply_markup)
        btn = response.reply_markup.inline_keyboard[0][0]
        self.assertEqual(btn.text, "💵 Escribir monto en USD")
        self.assertEqual(btn.switch_inline_query_current_chat, "/bcv ")

    @patch("bot.commands.BCVScrapper")
    async def test_empty_bs_does_not_scrape_and_returns_button(
        self, mock_scrapper
    ):
        response = await BSCommand().execute([])
        mock_scrapper.assert_not_called()
        self.assertIn("/bs 365", response.text)
        self.assertIsNotNone(response.reply_markup)
        btn = response.reply_markup.inline_keyboard[0][0]
        self.assertEqual(btn.text, "🇻🇪 Escribir monto en Bs")
        self.assertEqual(btn.switch_inline_query_current_chat, "/bs ")

    async def test_manual_without_enough_args_returns_button_without_value_error(
        self,
    ):
        for args in ([], ["50"]):
            response = await ManualCommand().execute(args)
            self.assertIn("/manual 50 10 15", response.text)
            self.assertIsNotNone(response.reply_markup)
            btn = response.reply_markup.inline_keyboard[0][0]
            self.assertEqual(btn.text, "✏️ Escribir tasa y monto")
            self.assertEqual(btn.switch_inline_query_current_chat, "/manual ")

    @patch("bot.commands.BCVScrapper")
    async def test_bcv_with_arguments_preserves_conversion_format(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.return_value = Decimal(
            "50.000"
        )
        response = await BCVCommand().execute(["10", "20"])
        self.assertIsNone(response.reply_markup)
        self.assertEqual(
            response.text,
            "La suma de tus montos es: `30` $ \n"
            "El precio del dólar es: `50.000` \n"
            "Al cambio sería: Bs. `1500.000`",
        )

    @patch("bot.commands.BCVScrapper")
    async def test_bs_with_arguments_preserves_conversion_format(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.return_value = Decimal(
            "50.000"
        )
        response = await BSCommand().execute(["100"])
        self.assertIsNone(response.reply_markup)
        self.assertEqual(
            response.text,
            "El precio del dólar es: `50.000` \nAl cambio sería: $ `2.000`",
        )

    async def test_manual_with_arguments_preserves_conversion_format(self):
        response = await ManualCommand().execute(["50", "10", "15"])
        self.assertIsNone(response.reply_markup)
        self.assertEqual(
            response.text,
            "La suma de tus montos es: `25` $ \n"
            "Tu precio del dólar es: `50` \n"
            "Al cambio sería: `1250` Bs",
        )


class TelegramBotFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        clear_bcv_cache()
        self.token_patch = patch.object(bot_module, "TELEGRAM_TOKEN", "123:test")
        self.send_patch = patch.object(
            telegram.Bot, "send_message", new_callable=AsyncMock
        )
        self.inline_patch = patch.object(
            telegram.Bot, "answer_inline_query", new_callable=AsyncMock
        )
        self.token_patch.start()
        self.mock_send_message = self.send_patch.start()
        self.mock_answer_inline_query = self.inline_patch.start()
        self.tg_bot = TelegramBot()

    def tearDown(self):
        self.inline_patch.stop()
        self.send_patch.stop()
        self.token_patch.stop()
        clear_bcv_cache()

    def test_missing_telegram_token_raises_runtime_error(self):
        with patch.object(bot_module, "TELEGRAM_TOKEN", None), patch.dict(
            os.environ, {}, clear=True
        ):
            with self.assertRaises(RuntimeError):
                TelegramBot()

    def test_httpx_and_httpcore_loggers_are_quieted(self):
        self.assertGreaterEqual(
            logging.getLogger("httpx").level, logging.WARNING
        )
        self.assertGreaterEqual(
            logging.getLogger("httpcore").level, logging.WARNING
        )

    @patch("bot.commands.BCVScrapper")
    async def test_get_response_handles_leading_mention_and_multiple_spaces(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.return_value = Decimal(
            "50.000"
        )
        payload = _make_message_update("@BolivarDolarBot   /bcv   10   20")
        result = await self.tg_bot.get_response(payload)

        self.assertIn("Bs. `1500.000`", result)
        self.mock_send_message.assert_awaited_once()
        kwargs = self.mock_send_message.await_args.kwargs
        self.assertEqual(kwargs["chat_id"], 12345)
        self.assertEqual(
            kwargs["parse_mode"], telegram.constants.ParseMode.MARKDOWN
        )
        self.assertIsNone(kwargs["reply_markup"])

    @patch("bot.commands.BCVScrapper")
    async def test_get_response_handles_group_bot_suffix(self, mock_scrapper):
        mock_scrapper.return_value.get_dollar_price.return_value = Decimal(
            "50.000"
        )
        payload = _make_message_update("/bcv@BolivarDolarBot 10")
        result = await self.tg_bot.get_response(payload)

        self.assertIn("Bs. `500.000`", result)
        self.mock_send_message.assert_awaited_once()

    async def test_get_response_forwards_reply_markup_on_start(self):
        payload = _make_message_update("/start")
        await self.tg_bot.get_response(payload)

        self.mock_send_message.assert_awaited_once()
        kwargs = self.mock_send_message.await_args.kwargs
        self.assertIsInstance(
            kwargs["reply_markup"], telegram.InlineKeyboardMarkup
        )

    async def test_get_response_ignores_non_text_messages_cleanly(self):
        payload = _make_message_update(text=None)
        result = await self.tg_bot.get_response(payload)

        self.assertEqual(result, "No message found")
        self.mock_send_message.assert_not_awaited()

    async def test_inline_query_empty_returns_three_hints(self):
        payload = _make_inline_query_update("")
        await self.tg_bot.get_response(payload)

        self.mock_answer_inline_query.assert_awaited_once()
        kwargs = self.mock_answer_inline_query.await_args.kwargs
        self.assertEqual(kwargs["inline_query_id"], "iq-1")
        self.assertEqual(kwargs["cache_time"], 10)
        self.assertFalse(kwargs["is_personal"])
        results = kwargs["results"]
        self.assertEqual(len(results), 3)
        for article in results:
            self.assertLessEqual(len(article.id), 64)
            self.assertEqual(
                article.input_message_content.parse_mode,
                telegram.constants.ParseMode.MARKDOWN,
            )

    @patch("bot.BCVScrapper")
    async def test_inline_query_bcv_without_args_returns_hint_without_scraping(
        self, mock_scrapper
    ):
        payload = _make_inline_query_update("/bcv")
        await self.tg_bot.get_response(payload)

        mock_scrapper.assert_not_called()
        results = self.mock_answer_inline_query.await_args.kwargs["results"]
        self.assertEqual(len(results), 1)
        self.assertIn("escribe un monto", results[0].title)

    @patch("bot.BCVScrapper")
    async def test_inline_query_bcv_with_amount_converts_usd_to_bs(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.return_value = Decimal(
            "50.000"
        )
        payload = _make_inline_query_update("/bcv 10")
        await self.tg_bot.get_response(payload)

        kwargs = self.mock_answer_inline_query.await_args.kwargs
        self.assertEqual(kwargs["cache_time"], 10)
        results = kwargs["results"]
        self.assertEqual(len(results), 1)
        self.assertIn("500.000", results[0].title)
        self.assertIn("50.000", results[0].title)
        self.assertIn(
            "Bs. `500.000`", results[0].input_message_content.message_text
        )

    @patch("bot.BCVScrapper")
    async def test_inline_query_bs_with_amount_converts_bs_to_usd(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.return_value = Decimal(
            "50.000"
        )
        payload = _make_inline_query_update("/bs 100")
        await self.tg_bot.get_response(payload)

        results = self.mock_answer_inline_query.await_args.kwargs["results"]
        self.assertEqual(len(results), 1)
        self.assertIn("2.000", results[0].title)
        self.assertIn(
            "$ `2.000`", results[0].input_message_content.message_text
        )

    async def test_inline_query_manual_with_rate_and_amount(self):
        payload = _make_inline_query_update("/manual 50 10")
        await self.tg_bot.get_response(payload)

        results = self.mock_answer_inline_query.await_args.kwargs["results"]
        self.assertEqual(len(results), 1)
        self.assertIn("500", results[0].title)
        self.assertIn("50", results[0].title)
        self.assertIn(
            "`500` Bs", results[0].input_message_content.message_text
        )

    async def test_inline_query_manual_with_only_rate_shows_contextual_hint(
        self,
    ):
        payload = _make_inline_query_update("/manual 50")
        await self.tg_bot.get_response(payload)

        results = self.mock_answer_inline_query.await_args.kwargs["results"]
        self.assertEqual(len(results), 1)
        self.assertIn("50", results[0].title)
        self.assertIn("monto", results[0].title.lower())

    @patch("bot.BCVScrapper")
    async def test_inline_query_bare_number_returns_two_articles_and_fetches_once(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.return_value = Decimal(
            "50.000"
        )
        payload = _make_inline_query_update("10")
        await self.tg_bot.get_response(payload)

        mock_scrapper.return_value.get_dollar_price.assert_called_once()
        results = self.mock_answer_inline_query.await_args.kwargs["results"]
        self.assertEqual(len(results), 2)
        self.assertIn("500.000", results[0].title)
        self.assertIn("0.200", results[1].title)

    @patch("bot.BCVScrapper")
    async def test_inline_query_invalid_amount_returns_hint_without_crashing(
        self, mock_scrapper
    ):
        payload = _make_inline_query_update("10.")
        await self.tg_bot.get_response(payload)

        mock_scrapper.assert_not_called()
        kwargs = self.mock_answer_inline_query.await_args.kwargs
        self.assertEqual(kwargs["cache_time"], 0)
        self.assertTrue(kwargs["is_personal"])
        results = kwargs["results"]
        self.assertEqual(len(results), 1)
        self.assertIn("inválido", results[0].title.lower())

    @patch("bot.BCVScrapper")
    async def test_inline_query_supports_slashless_commands_and_empty_hints(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.return_value = Decimal(
            "50.000"
        )

        await self.tg_bot.get_response(_make_inline_query_update("bcv 10"))
        results = self.mock_answer_inline_query.await_args.kwargs["results"]
        self.assertIn("500.000", results[0].title)

        await self.tg_bot.get_response(_make_inline_query_update("bs"))
        results = self.mock_answer_inline_query.await_args.kwargs["results"]
        self.assertIn("escribe un monto", results[0].title)

        await self.tg_bot.get_response(_make_inline_query_update("manual"))
        results = self.mock_answer_inline_query.await_args.kwargs["results"]
        self.assertIn("escribe tasa y monto", results[0].title)

        await self.tg_bot.get_response(_make_inline_query_update("manual 50 2"))
        results = self.mock_answer_inline_query.await_args.kwargs["results"]
        self.assertIn("100", results[0].title)

    @patch("bot.BCVScrapper")
    async def test_inline_query_error_does_not_leak_internal_details_and_not_cached(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.side_effect = RuntimeError(
            "internal secret traceback https://api.telegram.org/bot999:SECRET/getMe"
        )
        with self.assertLogs("bot", level="ERROR") as logs:
            await self.tg_bot.get_response(_make_inline_query_update("/bcv 10"))

        self.mock_answer_inline_query.assert_awaited_once()
        kwargs = self.mock_answer_inline_query.await_args.kwargs
        self.assertEqual(kwargs["cache_time"], 0)
        self.assertTrue(kwargs["is_personal"])
        results = kwargs["results"]
        self.assertEqual(len(results), 1)
        content = results[0].input_message_content
        self.assertIsNone(content.parse_mode)
        self.assertNotIn("internal secret", content.message_text)
        self.assertNotIn("999:SECRET", content.message_text)
        self.assertIn("Error:", content.message_text)
        self.assertFalse(any("999:SECRET" in entry for entry in logs.output))

    async def test_get_response_ignores_via_bot_messages(self):
        payload = _make_message_update(
            "El precio del dólar es: `50.000` \nAl cambio sería: Bs. `500.000`",
            via_bot=True,
        )
        result = await self.tg_bot.get_response(payload)

        self.assertEqual(result, "No message found")
        self.mock_send_message.assert_not_awaited()

    @patch("bot.commands.BCVScrapper")
    async def test_get_response_error_does_not_echo_input_or_use_markdown(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.return_value = Decimal(
            "50.000"
        )
        payload = _make_message_update("/bcv foo`bar*bold*[link](http://evil)")
        with self.assertLogs("bot", level="ERROR"):
            result = await self.tg_bot.get_response(payload)

        self.mock_send_message.assert_awaited_once()
        kwargs = self.mock_send_message.await_args.kwargs
        self.assertEqual(result, kwargs["text"])
        self.assertIsNone(kwargs["parse_mode"])
        self.assertNotIn("foo`bar", kwargs["text"])
        self.assertNotIn("http://evil", kwargs["text"])
        self.assertIn("montos numéricos válidos", kwargs["text"])

    @patch("bot.commands.BCVScrapper")
    async def test_get_response_currency_not_found_returns_safe_spanish_error(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.side_effect = (
            CurrencyNotFoundException("dolar")
        )
        payload = _make_message_update("/bcv 10")
        with self.assertLogs("bot", level="ERROR"):
            result = await self.tg_bot.get_response(payload)

        kwargs = self.mock_send_message.await_args.kwargs
        self.assertIsNone(kwargs["parse_mode"])
        self.assertIn("tasa del BCV", result)
        self.assertNotIn("Currency not found", result)

    @patch("bot.commands.BCVScrapper")
    async def test_get_response_survives_when_fallback_send_message_fails(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.side_effect = RuntimeError(
            "boom"
        )
        self.mock_send_message.side_effect = RuntimeError("Forbidden: blocked")
        payload = _make_message_update("/bcv 10")

        with self.assertLogs("bot", level="ERROR"):
            result = await self.tg_bot.get_response(payload)

        self.assertIn("Error:", result)
        self.mock_send_message.assert_awaited_once()


class BCVScrapperCacheAndSecurityTests(unittest.TestCase):
    def setUp(self):
        clear_bcv_cache()

    def tearDown(self):
        clear_bcv_cache()

    def test_ssl_context_enforces_hostname_and_cert_verification(self):
        ctx = _build_bcv_ssl_context()
        self.assertIsInstance(ctx, ssl.SSLContext)
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)

    def test_http_session_disables_trust_env(self):
        session = _get_http_session()
        self.assertFalse(session.trust_env)

    def test_ssl_adapter_rejects_verify_false_and_enforces_cert_required(self):
        adapter = _BCVSSLAdapter(_build_bcv_ssl_context())
        conn = MagicMock()

        with self.assertRaises(ValueError):
            adapter.cert_verify(conn, "https://www.bcv.org.ve", False, None)

        adapter.cert_verify(conn, "https://www.bcv.org.ve", True, None)
        self.assertEqual(conn.cert_reqs, "CERT_REQUIRED")
        self.assertIsNone(conn.ca_certs)
        self.assertIsNone(conn.ca_cert_dir)

    @patch("scrapper._get_http_session")
    def test_init_does_not_fetch_eagerly_and_cache_hit_avoids_http(
        self, mock_get_session
    ):
        mock_session = MagicMock()
        mock_session.get.return_value = _mock_http_response(BCV_SAMPLE_HTML)
        mock_get_session.return_value = mock_session

        scrapper = BCVScrapper()
        mock_session.get.assert_not_called()

        with patch("scrapper.time.monotonic", side_effect=[100.0, 150.0]):
            first_price = scrapper.get_dollar_price()
            second_price = BCVScrapper().get_dollar_price()

        self.assertEqual(first_price, Decimal("50.000"))
        self.assertEqual(second_price, Decimal("50.000"))
        mock_session.get.assert_called_once_with(
            "https://www.bcv.org.ve",
            verify=True,
            timeout=REQUEST_TIMEOUT_SECONDS,
            allow_redirects=False,
            stream=True,
        )

    @patch("scrapper._get_http_session")
    def test_expired_ttl_refetches_rate(self, mock_get_session):
        mock_session = MagicMock()
        mock_session.get.side_effect = [
            _mock_http_response(BCV_SAMPLE_HTML),
            _mock_http_response(BCV_UPDATED_HTML),
        ]
        mock_get_session.return_value = mock_session

        with patch(
            "scrapper.time.monotonic",
            side_effect=[100.0, 100.0 + CACHE_TTL_SECONDS + 1],
        ):
            first_price = BCVScrapper().get_dollar_price()
            second_price = BCVScrapper().get_dollar_price()

        self.assertEqual(first_price, Decimal("50.000"))
        self.assertEqual(second_price, Decimal("55.500"))
        self.assertEqual(mock_session.get.call_count, 2)

    @patch("scrapper._get_http_session")
    def test_clear_bcv_cache_and_use_cache_false_force_refetch(
        self, mock_get_session
    ):
        mock_session = MagicMock()
        mock_session.get.side_effect = [
            _mock_http_response(BCV_SAMPLE_HTML),
            _mock_http_response(BCV_UPDATED_HTML),
            _mock_http_response(BCV_SAMPLE_HTML),
        ]
        mock_get_session.return_value = mock_session

        with patch("scrapper.time.monotonic", return_value=100.0):
            self.assertEqual(BCVScrapper().get_dollar_price(), Decimal("50.000"))
            clear_bcv_cache()
            self.assertEqual(BCVScrapper().get_dollar_price(), Decimal("55.500"))
            self.assertEqual(
                BCVScrapper().get_dollar_price(use_cache=False),
                Decimal("50.000"),
            )

        self.assertEqual(mock_session.get.call_count, 3)

    @patch("scrapper._get_http_session")
    def test_failed_scrape_does_not_poison_cached_price(self, mock_get_session):
        mock_session = MagicMock()
        mock_session.get.side_effect = [
            _mock_http_response(BCV_SAMPLE_HTML),
            _mock_http_response(b"", status_code=503),
        ]
        mock_get_session.return_value = mock_session

        with patch("scrapper.time.monotonic", return_value=100.0):
            self.assertEqual(BCVScrapper().get_dollar_price(), Decimal("50.000"))
            with self.assertRaises(RuntimeError):
                BCVScrapper().get_dollar_price(use_cache=False)
            self.assertEqual(BCVScrapper().get_dollar_price(), Decimal("50.000"))

    @patch("scrapper._get_http_session")
    def test_currency_not_found_exception_preserves_currency_id(
        self, mock_get_session
    ):
        mock_session = MagicMock()
        mock_session.get.return_value = _mock_http_response(
            BCV_MISSING_DOLAR_HTML
        )
        mock_get_session.return_value = mock_session

        with self.assertRaises(CurrencyNotFoundException) as ctx:
            BCVScrapper().get_dollar_price()

        self.assertIn("dolar", str(ctx.exception))
        self.assertNotIn("None", str(ctx.exception))

    @patch("scrapper._get_http_session")
    def test_scrapper_rejects_oversized_response_body(self, mock_get_session):
        mock_session = MagicMock()
        oversized_chunk = b"a" * (MAX_RESPONSE_BYTES + 1)
        mock_session.get.return_value = _mock_http_response(
            b"", chunks=[oversized_chunk]
        )
        mock_get_session.return_value = mock_session

        with self.assertRaises(ValueError):
            Scrapper(url="https://example.com")

    @patch("scrapper._get_http_session")
    def test_base_scrapper_enforces_tls_timeout_and_no_redirects(
        self, mock_get_session
    ):
        mock_session = MagicMock()
        mock_session.get.return_value = _mock_http_response(BCV_SAMPLE_HTML)
        mock_get_session.return_value = mock_session

        scrapper = Scrapper(url="https://example.com")
        self.assertIsNotNone(scrapper.soup)
        mock_session.get.assert_called_once_with(
            "https://example.com",
            verify=True,
            timeout=REQUEST_TIMEOUT_SECONDS,
            allow_redirects=False,
            stream=True,
        )


if __name__ == "__main__":
    unittest.main()
