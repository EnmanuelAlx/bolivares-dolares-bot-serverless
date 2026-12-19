from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from telegram import ForceReply, InlineKeyboardButton, InlineKeyboardMarkup

from scrapper import BCVScrapper
from scrapper.models import PriceCalculator

BCV_PROMPT_HEADER = "💵 USD → Bs (BCV)"
BS_PROMPT_HEADER = "🇻🇪 Bs → USD (BCV)"
MANUAL_PROMPT_HEADER = "✏️ Tasa manual"
PROMPT_COMMAND_MAP = {
    BCV_PROMPT_HEADER: "/bcv",
    BS_PROMPT_HEADER: "/bs",
    MANUAL_PROMPT_HEADER: "/manual",
}


@dataclass
class CommandResponse:
    text: str
    reply_markup: Optional[InlineKeyboardMarkup | ForceReply] = None


def build_commands_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    text=BCV_PROMPT_HEADER,
                    switch_inline_query_current_chat="/bcv ",
                ),
                InlineKeyboardButton(
                    text=BS_PROMPT_HEADER,
                    switch_inline_query_current_chat="/bs ",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=MANUAL_PROMPT_HEADER,
                    switch_inline_query_current_chat="/manual ",
                ),
            ],
        ]
    )


def build_force_reply(placeholder: str) -> ForceReply:
    return ForceReply(
        selective=True,
        input_field_placeholder=placeholder[:64],
    )


def format_decimal(value: Decimal | str) -> str:
    if isinstance(value, Decimal):
        return f"{value:f}".replace(".", ",")
    return str(value).replace(".", ",")


def format_bcv_usd_to_bs(
    price: Decimal, arguments: list[str]
) -> tuple[Decimal, str]:
    calculator = PriceCalculator(currency_price=price)
    rate_change = calculator.from_usd_to_bs(arguments)
    message = ""
    if len(arguments) > 1:
        sum_amounts = calculator.sum_amounts(arguments)
        message = (
            f"La suma de tus montos es: `{format_decimal(sum_amounts)}` $ \n"
        )
    message += (
        f"El precio del dólar es: `{format_decimal(price)}` \n"
        f"Al cambio sería: Bs. `{format_decimal(rate_change)}`"
    )
    return rate_change, message


def format_bcv_bs_to_usd(
    price: Decimal, arguments: list[str]
) -> tuple[Decimal, str]:
    calculator = PriceCalculator(currency_price=price)
    rate_change = calculator.from_bs_to_usd(arguments)
    message = ""
    if len(arguments) > 1:
        sum_amounts = calculator.sum_amounts(arguments)
        message = (
            f"La suma de tus montos es: Bs. `{format_decimal(sum_amounts)}` \n"
        )
    message += (
        f"El precio del dólar es: `{format_decimal(price)}` \n"
        f"Al cambio sería: $ `{format_decimal(rate_change)}`"
    )
    return rate_change, message


def format_manual_usd_to_bs(
    rate: str, amounts: list[str]
) -> tuple[Decimal, str]:
    calculator = PriceCalculator(currency_price=rate)
    rate_change = calculator.from_usd_to_bs(amounts)
    message = ""
    if len(amounts) > 1:
        sum_amounts = calculator.sum_amounts(amounts)
        message = (
            f"La suma de tus montos es: `{format_decimal(sum_amounts)}` $ \n"
        )
    message += (
        f"Tu precio del dólar es: `{format_decimal(rate)}` \n"
        f"Al cambio sería: `{format_decimal(rate_change)}` Bs"
    )
    return rate_change, message


class AbstractCommand(ABC):

    @abstractmethod
    def command(self) -> str:
        raise NotImplementedError

    @abstractmethod
    def help_text(self) -> str:
        raise NotImplementedError

    @abstractmethod
    async def execute(self, arguments: list) -> CommandResponse:
        raise NotImplementedError


class DefaultCommand(AbstractCommand):

    def command(self) -> str:
        return ""

    def help_text(self) -> str:
        return "A command that is not found"

    async def execute(self, _) -> CommandResponse:
        return CommandResponse(text="Command not found")


class StartCommand(AbstractCommand):

    def command(self) -> str:
        return "/start"

    def help_text(self) -> str:
        return f"""
{self.command()}: Comando de inicio del bot
Ejemplo: {self.command()}
"""

    async def execute(self, _) -> CommandResponse:
        text = (
            "Hola, soy un bot que te ayuda a calcular el precio del dólar en Bs.\n\n"
            "Toca uno de los botones de abajo para prellenar el comando en tu barra de texto, "
            "o usa /help para ver todos los comandos disponibles."
        )
        return CommandResponse(
            text=text,
            reply_markup=build_commands_keyboard(),
        )


class BCVCommand(AbstractCommand):

    def command(self) -> str:
        return "/bcv"

    def help_text(self) -> str:
        return f"""
{self.command()}: Comando para obtener el precio del dólar en bolívares a tasa del Banco Central de Venezuela .
Ejemplo: {self.command()} 10 20 30
"""

    async def execute(self, arguments: list) -> CommandResponse:
        if not arguments:
            return CommandResponse(
                text=(
                    f"{BCV_PROMPT_HEADER}\n"
                    "Responde con uno o más montos en dólares (ej: `10` o `10 20`)."
                ),
                reply_markup=build_force_reply("Ej: 10 o 10 20 30"),
            )
        PriceCalculator(currency_price=Decimal("1")).validate_amounts(arguments)
        scrapper = BCVScrapper()
        price = scrapper.get_dollar_price()
        _, message = format_bcv_usd_to_bs(price, arguments)
        return CommandResponse(text=message)


class BSCommand(AbstractCommand):

    def command(self) -> str:
        return "/bs"

    def help_text(self) -> str:
        return f"""
{self.command()}: Comando para transformar el precio de bolívares a dólares a tasa del Banco Central de Venezuela.
Ejemplo: {self.command()} 365 423 342
"""

    async def execute(self, arguments: list) -> CommandResponse:
        if not arguments:
            return CommandResponse(
                text=(
                    f"{BS_PROMPT_HEADER}\n"
                    "Responde con uno o más montos en bolívares (ej: `365` o `365 420`)."
                ),
                reply_markup=build_force_reply("Ej: 365 o 365 420"),
            )
        PriceCalculator(currency_price=Decimal("1")).validate_amounts(arguments)
        scrapper = BCVScrapper()
        price = scrapper.get_dollar_price()
        _, message = format_bcv_bs_to_usd(price, arguments)
        return CommandResponse(text=message)


class ManualCommand(AbstractCommand):

    def command(self) -> str:
        return "/manual"

    def help_text(self) -> str:
        return f"""
{self.command()}: Comando para calcular el precio del dólar en bolívares con una tasa elegida por el usuario.
Ejemplo: {self.command()} 40 10 15, donde el 40 es la tasa de cambio
"""

    async def execute(self, arguments: list) -> CommandResponse:
        if len(arguments) < 2:
            return CommandResponse(
                text=(
                    f"{MANUAL_PROMPT_HEADER}\n"
                    "Responde con la tasa y uno o más montos en dólares (ej: `50 10 15`)."
                ),
                reply_markup=build_force_reply("Ej: 50 10 15"),
            )
        rate, *amounts = arguments
        _, message = format_manual_usd_to_bs(rate, amounts)
        return CommandResponse(text=message)


class HelpCommand(AbstractCommand):

    def command(self) -> str:
        return "/help"

    def format_commands(self, commands: list[AbstractCommand]) -> str:
        formatted_commands = []
        for command in commands:
            # Remove the leading dash and space
            formatted_command = command.help_text().lstrip("- ").strip()
            formatted_commands.append(formatted_command)
        return "\n\n".join(formatted_commands)

    def help_text(self) -> str:
        return "Los comandos disponibles son:"

    async def execute(self, _) -> CommandResponse:
        commands = [BCVCommand(), BSCommand(), ManualCommand(), StartCommand()]
        text = f"""
{self.help_text()}

{self.format_commands(commands)}
"""
        return CommandResponse(
            text=text,
            reply_markup=build_commands_keyboard(),
        )


command_list = [
    StartCommand(),
    BCVCommand(),
    BSCommand(),
    HelpCommand(),
    ManualCommand(),
]
