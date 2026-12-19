import logging
import re
from decimal import Decimal

import telegram

from bot.commands import (
    PROMPT_COMMAND_MAP,
    AbstractCommand,
    DefaultCommand,
    command_list,
    format_bcv_bs_to_usd,
    format_bcv_usd_to_bs,
    format_decimal,
    format_manual_usd_to_bs,
)
from bot.constants import TELEGRAM_TOKEN, get_telegram_token
from scrapper import BCVScrapper
from scrapper.exceptions import CurrencyNotFoundException, NotValidAmount
from scrapper.models import PriceCalculator

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

log = logging.getLogger(__name__)

MAX_ARGS = 20
MAX_ARG_LENGTH = 32
_TOKEN_URL_RE = re.compile(r"/bot[^/\s]+/")


def _sanitize_log_message(message: str) -> str:
    return _TOKEN_URL_RE.sub("/bot<REDACTED>/", message)


def _validate_arg_limits(arguments: list[str]) -> None:
    if len(arguments) > MAX_ARGS:
        raise NotValidAmount("Too many arguments")
    for arg in arguments:
        if len(arg) > MAX_ARG_LENGTH:
            raise NotValidAmount("Argument too long")


def parse_command(text: str) -> tuple[str, list[str]]:
    tokens = text.strip().split()
    if tokens and tokens[0].startswith("@"):
        tokens = tokens[1:]
    if not tokens:
        return "", []
    command = tokens[0].split("@")[0].lower()
    arguments = tokens[1:]
    _validate_arg_limits(arguments)
    return command, arguments


def resolve_reply_command(message: telegram.Message) -> str | None:
    reply_to = message.reply_to_message
    if not reply_to or not reply_to.text:
        return None
    if not reply_to.from_user or not reply_to.from_user.is_bot:
        return None
    lines = reply_to.text.splitlines()
    if not lines:
        return None
    first_line = lines[0].strip()
    return PROMPT_COMMAND_MAP.get(first_line)


def parse_reply_arguments(text: str) -> list[str]:
    tokens = text.strip().split()
    if tokens and tokens[0].startswith("@"):
        tokens = tokens[1:]
    _validate_arg_limits(tokens)
    return tokens


def _format_user_error(exc: Exception) -> str:
    if isinstance(exc, NotValidAmount):
        return (
            "Error: Ingresa montos numéricos válidos mayores a cero "
            "(ej: 10 o 10,50)."
        )
    if isinstance(exc, CurrencyNotFoundException):
        return (
            "Error: No se pudo obtener la tasa del BCV en este momento. "
            "Intenta nuevamente más tarde."
        )
    return (
        "Error: Ocurrió un problema procesando tu solicitud. "
        "Intenta nuevamente más tarde."
    )


def _build_inline_article(
    article_id: str,
    title: str,
    description: str,
    message_text: str,
    parse_mode: str | None = telegram.constants.ParseMode.MARKDOWN,
) -> telegram.InlineQueryResultArticle:
    return telegram.InlineQueryResultArticle(
        id=article_id[:64],
        title=title,
        description=description,
        input_message_content=telegram.InputTextMessageContent(
            message_text=message_text,
            parse_mode=parse_mode,
        ),
    )


class TelegramBot:
    def __init__(self) -> None:
        token = TELEGRAM_TOKEN or get_telegram_token()
        if not token:
            raise RuntimeError(
                "The TELEGRAM_TOKEN environment variable must be set"
            )
        self.bot = telegram.Bot(token)
        self.command = None
        self.arguments = []
        self.commands = self.__set_commands()

    def __set_commands(self) -> dict[str, AbstractCommand]:
        return {command.command(): command for command in command_list}

    def _get_commands(self, command: str) -> AbstractCommand:
        return self.commands.get(command, DefaultCommand())

    def _build_inline_results(
        self, raw_query: str
    ) -> list[telegram.InlineQueryResultArticle]:
        tokens = raw_query.strip().split()
        if not tokens:
            return [
                _build_inline_article(
                    article_id="hint-bcv",
                    title="💵 USD → Bs (BCV)",
                    description="Escribe: /bcv 10 o /bcv 10 20",
                    message_text="Usa `/bcv 10` o `/bcv 10 20` para convertir USD a Bs. a tasa BCV.",
                ),
                _build_inline_article(
                    article_id="hint-bs",
                    title="🇻🇪 Bs → USD (BCV)",
                    description="Escribe: /bs 365 o /bs 365 420",
                    message_text="Usa `/bs 365` o `/bs 365 420` para convertir Bs. a USD a tasa BCV.",
                ),
                _build_inline_article(
                    article_id="hint-manual",
                    title="✏️ Tasa manual",
                    description="Escribe: /manual 50 10 15",
                    message_text="Usa `/manual 50 10 15` para convertir USD a Bs. con tu propia tasa.",
                ),
            ]

        first = tokens[0].split("@")[0].lower()
        args = tokens[1:]
        validator = PriceCalculator(currency_price=Decimal("1"))

        if first in ("/bcv", "bcv"):
            if not args:
                return [
                    _build_inline_article(
                        article_id="hint-bcv-args",
                        title="💵 USD → Bs (BCV) — escribe un monto",
                        description="Ej: /bcv 10 o /bcv 10 20",
                        message_text="Indica uno o más montos en dólares.\nEj: `/bcv 10` o `/bcv 10 20`",
                    )
                ]
            _validate_arg_limits(args)
            validator.validate_amounts(args)
            price = BCVScrapper().get_dollar_price()
            rate_change, message = format_bcv_usd_to_bs(price, args)
            return [
                _build_inline_article(
                    article_id="bcv-usd-to-bs",
                    title=f"💵 Bs. {format_decimal(rate_change)} (Tasa BCV: {format_decimal(price)})",
                    description=f"USD → Bs para: {' + '.join(format_decimal(arg) for arg in args)} $",
                    message_text=message,
                )
            ]

        if first in ("/bs", "bs"):
            if not args:
                return [
                    _build_inline_article(
                        article_id="hint-bs-args",
                        title="🇻🇪 Bs → USD (BCV) — escribe un monto",
                        description="Ej: /bs 365 o /bs 365 420",
                        message_text="Indica uno o más montos en bolívares.\nEj: `/bs 365` o `/bs 365 420`",
                    )
                ]
            _validate_arg_limits(args)
            validator.validate_amounts(args)
            price = BCVScrapper().get_dollar_price()
            rate_change, message = format_bcv_bs_to_usd(price, args)
            return [
                _build_inline_article(
                    article_id="bcv-bs-to-usd",
                    title=f"🇻🇪 $ {format_decimal(rate_change)} (Tasa BCV: {format_decimal(price)})",
                    description=f"Bs → USD para: {' + '.join(format_decimal(arg) for arg in args)} Bs.",
                    message_text=message,
                )
            ]

        if first in ("/manual", "manual"):
            if len(args) == 0:
                return [
                    _build_inline_article(
                        article_id="hint-manual-args",
                        title="✏️ Tasa manual — escribe tasa y monto",
                        description="Ej: /manual 50 10 15",
                        message_text="Indica la tasa y uno o más montos en dólares.\nEj: `/manual 50 10 15`",
                    )
                ]
            _validate_arg_limits(args)
            if len(args) == 1:
                PriceCalculator(currency_price=args[0])
                formatted_rate = format_decimal(args[0])
                return [
                    _build_inline_article(
                        article_id="hint-manual-amount",
                        title=f"✏️ Tasa {formatted_rate} — ahora escribe el monto en USD",
                        description=f"Ej: /manual {formatted_rate} 10 o /manual {formatted_rate} 10 15",
                        message_text=(
                            f"Tasa elegida: `{formatted_rate}`. Agrega uno o más montos en dólares.\n"
                            f"Ej: `/manual {formatted_rate} 10`"
                        ),
                    )
                ]
            rate, *amounts = args
            rate_change, message = format_manual_usd_to_bs(rate, amounts)
            return [
                _build_inline_article(
                    article_id="manual-usd-to-bs",
                    title=f"✏️ {format_decimal(rate_change)} Bs (Tasa manual: {format_decimal(rate)})",
                    description=f"USD → Bs para: {' + '.join(format_decimal(amount) for amount in amounts)} $",
                    message_text=message,
                )
            ]

        _validate_arg_limits(tokens)
        validator.validate_amounts(tokens)
        price = BCVScrapper().get_dollar_price()
        usd_to_bs, usd_message = format_bcv_usd_to_bs(price, tokens)
        bs_to_usd, bs_message = format_bcv_bs_to_usd(price, tokens)
        amounts_label = " + ".join(format_decimal(token) for token in tokens)
        return [
            _build_inline_article(
                article_id="bare-usd-to-bs",
                title=f"💵 USD → Bs: Bs. {format_decimal(usd_to_bs)} (Tasa BCV: {format_decimal(price)})",
                description=f"{amounts_label} $ a Bolívares",
                message_text=usd_message,
            ),
            _build_inline_article(
                article_id="bare-bs-to-usd",
                title=f"🇻🇪 Bs → USD: $ {format_decimal(bs_to_usd)} (Tasa BCV: {format_decimal(price)})",
                description=f"{amounts_label} Bs. a Dólares",
                message_text=bs_message,
            ),
        ]

    async def handle_inline_query(
        self, inline_query: telegram.InlineQuery
    ) -> str:
        cache_time = 10
        is_personal = False
        try:
            results = self._build_inline_results(inline_query.query or "")
        except NotValidAmount:
            cache_time = 0
            is_personal = True
            results = [
                _build_inline_article(
                    article_id="hint-invalid-amount",
                    title="⚠️ Monto inválido — sigue escribiendo un número",
                    description="Usa números válidos (ej: 10, 10,50 o 10.50)",
                    message_text="Por favor ingresa montos numéricos válidos.\nEj: `/bcv 10`, `/bs 365` o `/manual 50 10`",
                )
            ]
        except Exception as exc:
            log.error(
                "Error processing inline query (%s): %s",
                type(exc).__name__,
                _sanitize_log_message(str(exc)),
            )
            cache_time = 0
            is_personal = True
            results = [
                _build_inline_article(
                    article_id="inline-error",
                    title="⚠️ Error obteniendo la tasa",
                    description="Intenta de nuevo o usa /manual <tasa> <monto>",
                    message_text=_format_user_error(exc),
                    parse_mode=None,
                )
            ]

        await self.bot.answer_inline_query(
            inline_query_id=inline_query.id,
            results=results,
            cache_time=cache_time,
            is_personal=is_personal,
        )
        return f"Inline query answered with {len(results)} result(s)"

    async def get_response(self, json) -> str:
        chat_id = None
        try:
            update = telegram.Update.de_json(json, self.bot)
            if not update:
                return "No message found"

            if update.inline_query:
                return await self.handle_inline_query(update.inline_query)

            if (
                not update.message
                or not update.message.text
                or update.message.via_bot
            ):
                return "No message found"

            chat_id = update.message.chat.id
            command, arguments = parse_command(update.message.text)
            if not command.startswith("/"):
                replied_command = resolve_reply_command(update.message)
                if replied_command:
                    command = replied_command
                    arguments = parse_reply_arguments(update.message.text)

            cmd_response = await self._get_commands(command).execute(arguments)
            response = cmd_response.text
            send_kwargs = {
                "chat_id": chat_id,
                "text": response,
                "parse_mode": telegram.constants.ParseMode.MARKDOWN,
                "reply_markup": cmd_response.reply_markup,
            }
            if (
                isinstance(cmd_response.reply_markup, telegram.ForceReply)
                and update.message.message_id
            ):
                send_kwargs["reply_parameters"] = telegram.ReplyParameters(
                    message_id=update.message.message_id,
                    allow_sending_without_reply=True,
                )
            await self.bot.send_message(**send_kwargs)
        except Exception as exc:
            log.error(
                "Error processing update (%s): %s",
                type(exc).__name__,
                _sanitize_log_message(str(exc)),
            )
            response = _format_user_error(exc)
            if chat_id:
                try:
                    await self.bot.send_message(
                        chat_id=chat_id,
                        text=response,
                        parse_mode=None,
                    )
                except Exception as send_exc:
                    log.error(
                        "Failed to send error reply (%s): %s",
                        type(send_exc).__name__,
                        _sanitize_log_message(str(send_exc)),
                    )
        return response
