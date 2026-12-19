import logging
import os
import ssl
import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import telegram

import bot as bot_module
from bot import (
    MAX_ARG_LENGTH,
    MAX_ARGS,
    TelegramBot,
    parse_command,
    parse_reply_arguments,
    resolve_reply_command,
)
from bot.commands import (
    BCV_PROMPT_HEADER,
    BS_PROMPT_HEADER,
    MANUAL_PROMPT_HEADER,
    BCVCommand,
    BSCommand,
    CommandResponse,
    DefaultCommand,
    HelpCommand,
    ManualCommand,
    StartCommand,
    format_bcv_bs_to_usd,
    format_bcv_usd_to_bs,
    format_decimal,
    format_manual_usd_to_bs,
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
    text: str | None,
    chat_id: int = 12345,
    via_bot: bool = False,
    message_id: int = 1,
    reply_to_message: dict | None = None,
) -> dict:
    message = {
        "message_id": message_id,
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
    if reply_to_message is not None:
        message["reply_to_message"] = reply_to_message
    return {"update_id": 100, "message": message}


def _make_reply_message(
    text: str,
    is_bot: bool = True,
    message_id: int = 10,
    chat_id: int = 12345,
) -> dict:
    sender = (
        {
            "id": 99999,
            "is_bot": True,
            "first_name": "BolivarDolarBot",
            "username": "BolivarDolarBot",
        }
        if is_bot
        else {
            "id": 54321,
            "is_bot": False,
            "first_name": "Human",
        }
    )
    return {
        "message_id": message_id,
        "date": 1700000000,
        "chat": {"id": chat_id, "type": "private"},
        "from": sender,
        "text": text,
    }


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

    def test_parse_reply_arguments_strips_mention_and_validates_all_tokens(self):
        self.assertEqual(
            parse_reply_arguments("@BolivarDolarBot 10 20"), ["10", "20"]
        )
        self.assertEqual(parse_reply_arguments("   "), [])
        self.assertEqual(parse_reply_arguments("@BolivarDolarBot"), [])
        with self.assertRaises(NotValidAmount):
            parse_reply_arguments("1" * (MAX_ARG_LENGTH + 1))
        with self.assertRaises(NotValidAmount):
            parse_reply_arguments(" ".join(["1"] * (MAX_ARGS + 1)))

    def test_resolve_reply_command_handles_empty_and_newline_only_reply_text(
        self,
    ):
        bot = telegram.Bot("123:test")
        for reply_text in ("", "\n", "   \n  "):
            update = telegram.Update.de_json(
                _make_message_update(
                    "10", reply_to_message=_make_reply_message(reply_text)
                ),
                bot,
            )
            self.assertIsNone(resolve_reply_command(update.message))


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


class DecimalFormattingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        clear_bcv_cache()

    def test_format_decimal_handles_decimal_and_str_without_scientific_notation(
        self,
    ):
        self.assertEqual(format_decimal(Decimal("50")), "50")
        self.assertEqual(format_decimal(Decimal("50.000")), "50,000")
        self.assertEqual(format_decimal(Decimal("1234567.89")), "1234567,89")
        self.assertEqual(format_decimal(Decimal("1E+6")), "1000000")
        self.assertEqual(format_decimal(Decimal("1E-7")), "0,0000001")
        self.assertEqual(format_decimal("50.5"), "50,5")
        self.assertEqual(format_decimal("50,5"), "50,5")
        self.assertEqual(format_decimal("50"), "50")

    def test_format_helpers_return_raw_decimal_and_comma_formatted_text(self):
        rate_change, usd_msg = format_bcv_usd_to_bs(
            Decimal("50.123"), ["1000.5", "200,25"]
        )
        self.assertEqual(rate_change, Decimal("60185.19225"))
        self.assertEqual(
            usd_msg,
            "La suma de tus montos es: `1200,75` $ \n"
            "El precio del dólar es: `50,123` \n"
            "Al cambio sería: Bs. `60185,19225`",
        )

        bs_change, bs_msg = format_bcv_bs_to_usd(
            Decimal("50.123"), ["1000,5", "200.25"]
        )
        self.assertEqual(bs_change, Decimal("23.956"))
        self.assertEqual(
            bs_msg,
            "La suma de tus montos es: Bs. `1200,75` \n"
            "El precio del dólar es: `50,123` \n"
            "Al cambio sería: $ `23,956`",
        )

        manual_change_dot, manual_msg_dot = format_manual_usd_to_bs(
            "50.5", ["10.5", "2,5"]
        )
        self.assertEqual(manual_change_dot, Decimal("656.50"))
        self.assertEqual(
            manual_msg_dot,
            "La suma de tus montos es: `13,0` $ \n"
            "Tu precio del dólar es: `50,5` \n"
            "Al cambio sería: `656,50` Bs",
        )

        manual_change_comma, manual_msg_comma = format_manual_usd_to_bs(
            "50,5", ["10"]
        )
        self.assertEqual(manual_change_comma, Decimal("505.0"))
        self.assertEqual(
            manual_msg_comma,
            "Tu precio del dólar es: `50,5` \nAl cambio sería: `505,0` Bs",
        )

    @patch("bot.commands.BCVScrapper")
    async def test_copy_paste_round_trip_between_bcv_bs_and_calculator(
        self, mock_scrapper
    ):
        rate = Decimal("50.123")
        mock_scrapper.return_value.get_dollar_price.return_value = rate

        bcv_response = await BCVCommand().execute(["10"])
        self.assertIn("Bs. `501,230`", bcv_response.text)
        formatted_bs = bcv_response.text.split("Bs. `")[1].split("`")[0]
        self.assertEqual(formatted_bs, "501,230")

        bs_response = await BSCommand().execute([formatted_bs])
        self.assertIn("$ `10,000`", bs_response.text)
        formatted_usd = bs_response.text.split("$ `")[1].split("`")[0]
        self.assertEqual(formatted_usd, "10,000")

        bcv_again = await BCVCommand().execute([formatted_usd])
        self.assertIn("Bs. `501,230000`", bcv_again.text)

        calc = PriceCalculator(currency_price=rate)
        self.assertEqual(calc.from_bs_to_usd([formatted_bs]), Decimal("10.000"))
        self.assertEqual(
            calc.from_usd_to_bs([formatted_usd]), Decimal("501.230000")
        )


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
    async def test_empty_bcv_does_not_scrape_and_returns_force_reply(
        self, mock_scrapper
    ):
        response = await BCVCommand().execute([])
        mock_scrapper.assert_not_called()
        self.assertEqual(response.text.splitlines()[0], BCV_PROMPT_HEADER)
        self.assertIsInstance(response.reply_markup, telegram.ForceReply)
        self.assertTrue(response.reply_markup.selective)
        self.assertEqual(
            response.reply_markup.input_field_placeholder,
            "Ej: 10 o 10 20 30",
        )

    @patch("bot.commands.BCVScrapper")
    async def test_empty_bs_does_not_scrape_and_returns_force_reply(
        self, mock_scrapper
    ):
        response = await BSCommand().execute([])
        mock_scrapper.assert_not_called()
        self.assertEqual(response.text.splitlines()[0], BS_PROMPT_HEADER)
        self.assertIsInstance(response.reply_markup, telegram.ForceReply)
        self.assertTrue(response.reply_markup.selective)
        self.assertEqual(
            response.reply_markup.input_field_placeholder,
            "Ej: 365 o 365 420",
        )

    async def test_manual_without_enough_args_returns_force_reply_without_value_error(
        self,
    ):
        for args in ([], ["50"]):
            response = await ManualCommand().execute(args)
            self.assertEqual(
                response.text.splitlines()[0], MANUAL_PROMPT_HEADER
            )
            self.assertIsInstance(response.reply_markup, telegram.ForceReply)
            self.assertTrue(response.reply_markup.selective)
            self.assertEqual(
                response.reply_markup.input_field_placeholder,
                "Ej: 50 10 15",
            )

    @patch("bot.commands.BCVScrapper")
    async def test_bcv_and_bs_validate_arguments_before_scraping(
        self, mock_scrapper
    ):
        with self.assertRaises(NotValidAmount):
            await BCVCommand().execute(["hola"])
        with self.assertRaises(NotValidAmount):
            await BSCommand().execute(["hola"])
        mock_scrapper.assert_not_called()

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
            "El precio del dólar es: `50,000` \n"
            "Al cambio sería: Bs. `1500,000`",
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
            "El precio del dólar es: `50,000` \nAl cambio sería: $ `2,000`",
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

        self.assertIn("Bs. `1500,000`", result)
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

        self.assertIn("Bs. `500,000`", result)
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
        self.assertIn("500,000", results[0].title)
        self.assertIn("50,000", results[0].title)
        self.assertIn(
            "Bs. `500,000`", results[0].input_message_content.message_text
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
        self.assertIn("2,000", results[0].title)
        self.assertIn("50,000", results[0].title)
        self.assertIn(
            "$ `2,000`", results[0].input_message_content.message_text
        )

    async def test_inline_query_manual_with_rate_and_amount(self):
        payload = _make_inline_query_update("/manual 50.5 1000")
        await self.tg_bot.get_response(payload)

        results = self.mock_answer_inline_query.await_args.kwargs["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(
            results[0].title, "✏️ 50500,0 Bs (Tasa manual: 50,5)"
        )
        self.assertIn(
            "Tu precio del dólar es: `50,5`",
            results[0].input_message_content.message_text,
        )
        self.assertIn(
            "`50500,0` Bs", results[0].input_message_content.message_text
        )

    async def test_inline_query_manual_with_only_rate_shows_contextual_hint(
        self,
    ):
        payload = _make_inline_query_update("/manual 50.5")
        await self.tg_bot.get_response(payload)

        results = self.mock_answer_inline_query.await_args.kwargs["results"]
        self.assertEqual(len(results), 1)
        self.assertIn("50,5", results[0].title)
        self.assertNotIn("50.5", results[0].title)
        self.assertIn("50,5", results[0].description)
        self.assertIn(
            "`50,5`", results[0].input_message_content.message_text
        )
        self.assertIn("monto", results[0].title.lower())

    @patch("bot.BCVScrapper")
    async def test_inline_query_bare_number_returns_two_articles_and_fetches_once(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.return_value = Decimal(
            "50.123"
        )
        payload = _make_inline_query_update("1000")
        await self.tg_bot.get_response(payload)

        mock_scrapper.return_value.get_dollar_price.assert_called_once()
        results = self.mock_answer_inline_query.await_args.kwargs["results"]
        self.assertEqual(len(results), 2)
        self.assertEqual(
            results[0].title,
            "💵 USD → Bs: Bs. 50123,000 (Tasa BCV: 50,123)",
        )
        self.assertEqual(
            results[1].title,
            "🇻🇪 Bs → USD: $ 19,951 (Tasa BCV: 50,123)",
        )
        self.assertIn(
            "Bs. `50123,000`", results[0].input_message_content.message_text
        )
        self.assertIn(
            "$ `19,951`", results[1].input_message_content.message_text
        )

    @patch("bot.BCVScrapper")
    async def test_inline_query_descriptions_format_dot_decimal_inputs_with_comma(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.return_value = Decimal(
            "50.000"
        )

        await self.tg_bot.get_response(
            _make_inline_query_update("/bcv 10.5 20.25")
        )
        bcv_results = self.mock_answer_inline_query.await_args.kwargs["results"]
        self.assertEqual(
            bcv_results[0].description, "USD → Bs para: 10,5 + 20,25 $"
        )

        await self.tg_bot.get_response(
            _make_inline_query_update("/bs 100.5 200.25")
        )
        bs_results = self.mock_answer_inline_query.await_args.kwargs["results"]
        self.assertEqual(
            bs_results[0].description, "Bs → USD para: 100,5 + 200,25 Bs."
        )

        await self.tg_bot.get_response(
            _make_inline_query_update("/manual 50.5 10.5 20.25")
        )
        manual_results = self.mock_answer_inline_query.await_args.kwargs[
            "results"
        ]
        self.assertEqual(
            manual_results[0].description, "USD → Bs para: 10,5 + 20,25 $"
        )

        await self.tg_bot.get_response(_make_inline_query_update("10.5 20.25"))
        bare_results = self.mock_answer_inline_query.await_args.kwargs[
            "results"
        ]
        self.assertEqual(
            bare_results[0].description, "10,5 + 20,25 $ a Bolívares"
        )
        self.assertEqual(
            bare_results[1].description, "10,5 + 20,25 Bs. a Dólares"
        )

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
        self.assertEqual(
            results[0].description,
            "Usa números válidos (ej: 10, 10,50 o 10.50)",
        )

    @patch("bot.BCVScrapper")
    async def test_inline_query_supports_slashless_commands_and_empty_hints(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.return_value = Decimal(
            "50.000"
        )

        await self.tg_bot.get_response(_make_inline_query_update("bcv 10"))
        results = self.mock_answer_inline_query.await_args.kwargs["results"]
        self.assertIn("500,000", results[0].title)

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
            "El precio del dólar es: `50,000` \nAl cambio sería: Bs. `500,000`",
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
        self.assertIn("(ej: 10 o 10,50)", kwargs["text"])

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

    @patch("bot.commands.BCVScrapper")
    async def test_empty_bcv_sends_force_reply_with_reply_parameters(
        self, mock_scrapper
    ):
        payload = _make_message_update("/bcv", message_id=42)
        await self.tg_bot.get_response(payload)

        mock_scrapper.assert_not_called()
        self.mock_send_message.assert_awaited_once()
        kwargs = self.mock_send_message.await_args.kwargs
        self.assertIsInstance(kwargs["reply_markup"], telegram.ForceReply)
        self.assertTrue(kwargs["reply_markup"].selective)
        self.assertNotIn("reply_to_message_id", kwargs)
        self.assertEqual(
            kwargs["reply_parameters"],
            telegram.ReplyParameters(
                message_id=42, allow_sending_without_reply=True
            ),
        )

    @patch("bot.commands.BCVScrapper")
    async def test_force_reply_to_bcv_prompt_converts_single_and_multiple_amounts(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.return_value = Decimal(
            "50.000"
        )
        prompt_msg = _make_reply_message(
            f"{BCV_PROMPT_HEADER}\nResponde con uno o más montos en dólares (ej: 10 o 10 20)."
        )

        result_single = await self.tg_bot.get_response(
            _make_message_update("10", reply_to_message=prompt_msg)
        )
        self.assertIn("Bs. `500,000`", result_single)
        self.assertNotIn(
            "reply_parameters", self.mock_send_message.await_args.kwargs
        )

        result_multi = await self.tg_bot.get_response(
            _make_message_update("10 20", reply_to_message=prompt_msg)
        )
        self.assertIn("La suma de tus montos es: `30` $", result_multi)
        self.assertIn("Bs. `1500,000`", result_multi)

    @patch("bot.commands.BCVScrapper")
    async def test_force_reply_to_bs_prompt_converts_amount(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.return_value = Decimal(
            "50.000"
        )
        prompt_msg = _make_reply_message(
            f"{BS_PROMPT_HEADER}\nResponde con uno o más montos en bolívares (ej: 365 o 365 420)."
        )

        result = await self.tg_bot.get_response(
            _make_message_update("500", reply_to_message=prompt_msg)
        )
        self.assertIn("$ `10,000`", result)

    async def test_force_reply_to_manual_prompt_converts_and_reprompts_on_single_token(
        self,
    ):
        prompt_msg = _make_reply_message(
            f"{MANUAL_PROMPT_HEADER}\nResponde con la tasa y uno o más montos en dólares (ej: 50 10 15)."
        )

        result = await self.tg_bot.get_response(
            _make_message_update("50 10 15", reply_to_message=prompt_msg)
        )
        self.assertIn("`1250` Bs", result)
        self.assertIsNone(self.mock_send_message.await_args.kwargs["reply_markup"])

        reprompt_result = await self.tg_bot.get_response(
            _make_message_update(
                "50", message_id=77, reply_to_message=prompt_msg
            )
        )
        self.assertEqual(
            reprompt_result.splitlines()[0], MANUAL_PROMPT_HEADER
        )
        kwargs = self.mock_send_message.await_args.kwargs
        self.assertIsInstance(kwargs["reply_markup"], telegram.ForceReply)
        self.assertEqual(
            kwargs["reply_parameters"],
            telegram.ReplyParameters(
                message_id=77, allow_sending_without_reply=True
            ),
        )

    @patch("bot.commands.BCVScrapper")
    async def test_force_reply_invalid_text_fails_fast_without_scraping_bcv(
        self, mock_scrapper
    ):
        prompt_msg = _make_reply_message(
            f"{BCV_PROMPT_HEADER}\nResponde con uno o más montos en dólares."
        )
        payload = _make_message_update("hola", reply_to_message=prompt_msg)

        with self.assertLogs("bot", level="ERROR"):
            result = await self.tg_bot.get_response(payload)

        mock_scrapper.assert_not_called()
        kwargs = self.mock_send_message.await_args.kwargs
        self.assertEqual(result, kwargs["text"])
        self.assertIsNone(kwargs["parse_mode"])
        self.assertIn("montos numéricos válidos", result)

    @patch("bot.commands.BCVScrapper")
    async def test_force_reply_rejects_oversized_arg_and_too_many_tokens_without_scraping(
        self, mock_scrapper
    ):
        prompt_msg = _make_reply_message(
            f"{BCV_PROMPT_HEADER}\nResponde con uno o más montos en dólares."
        )

        oversized_payload = _make_message_update(
            "1" * 40, reply_to_message=prompt_msg
        )
        with self.assertLogs("bot", level="ERROR"):
            res_long = await self.tg_bot.get_response(oversized_payload)
        self.assertIn("montos numéricos válidos", res_long)
        self.assertIsNone(self.mock_send_message.await_args.kwargs["parse_mode"])

        too_many_payload = _make_message_update(
            " ".join(["1"] * (MAX_ARGS + 1)), reply_to_message=prompt_msg
        )
        with self.assertLogs("bot", level="ERROR"):
            res_many = await self.tg_bot.get_response(too_many_payload)
        self.assertIn("montos numéricos válidos", res_many)
        self.assertIsNone(self.mock_send_message.await_args.kwargs["parse_mode"])

        mock_scrapper.assert_not_called()

    @patch("bot.commands.BCVScrapper")
    async def test_force_reply_with_slash_command_dispatches_new_command(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.return_value = Decimal(
            "50.000"
        )
        prompt_msg = _make_reply_message(
            f"{BCV_PROMPT_HEADER}\nResponde con uno o más montos en dólares."
        )

        help_result = await self.tg_bot.get_response(
            _make_message_update("/help", reply_to_message=prompt_msg)
        )
        self.assertIn("Los comandos disponibles son:", help_result)
        self.assertIsInstance(
            self.mock_send_message.await_args.kwargs["reply_markup"],
            telegram.InlineKeyboardMarkup,
        )
        mock_scrapper.assert_not_called()

        bs_result = await self.tg_bot.get_response(
            _make_message_update("/bs 500", reply_to_message=prompt_msg)
        )
        self.assertIn("$ `10,000`", bs_result)

    @patch("bot.commands.BCVScrapper")
    async def test_reply_to_human_message_with_prompt_header_is_not_hijacked(
        self, mock_scrapper
    ):
        human_msg = _make_reply_message(
            f"{BCV_PROMPT_HEADER}\nHola, mira esto", is_bot=False
        )
        result = await self.tg_bot.get_response(
            _make_message_update("10", reply_to_message=human_msg)
        )

        mock_scrapper.assert_not_called()
        self.assertEqual(result, "Command not found")

    @patch("bot.commands.BCVScrapper")
    async def test_force_reply_strips_leading_mention_in_reply_text(
        self, mock_scrapper
    ):
        mock_scrapper.return_value.get_dollar_price.return_value = Decimal(
            "50.000"
        )
        prompt_msg = _make_reply_message(
            f"{BCV_PROMPT_HEADER}\nResponde con uno o más montos en dólares."
        )
        result = await self.tg_bot.get_response(
            _make_message_update(
                "@BolivarDolarBot 10 20", reply_to_message=prompt_msg
            )
        )
        self.assertIn("Bs. `1500,000`", result)

    @patch("bot.commands.BCVScrapper")
    async def test_force_reply_whitespace_or_mention_only_reprompts_without_scraping(
        self, mock_scrapper
    ):
        prompt_msg = _make_reply_message(
            f"{BCV_PROMPT_HEADER}\nResponde con uno o más montos en dólares."
        )
        for reply_text, msg_id in (("   ", 81), ("@BolivarDolarBot", 82)):
            result = await self.tg_bot.get_response(
                _make_message_update(
                    reply_text, message_id=msg_id, reply_to_message=prompt_msg
                )
            )
            self.assertEqual(result.splitlines()[0], BCV_PROMPT_HEADER)
            kwargs = self.mock_send_message.await_args.kwargs
            self.assertIsInstance(kwargs["reply_markup"], telegram.ForceReply)
            self.assertEqual(
                kwargs["reply_parameters"],
                telegram.ReplyParameters(
                    message_id=msg_id, allow_sending_without_reply=True
                ),
            )
        mock_scrapper.assert_not_called()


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
