from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from scrapper import BCVScrapper
from scrapper.models import PriceCalculator


@dataclass
class CommandResponse:
    text: str
    reply_markup: Optional[InlineKeyboardMarkup] = None


def build_commands_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    text="💵 USD → Bs (BCV)",
                    switch_inline_query_current_chat="/bcv ",
                ),
                InlineKeyboardButton(
                    text="🇻🇪 Bs → USD (BCV)",
                    switch_inline_query_current_chat="/bs ",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="✏️ Tasa manual",
                    switch_inline_query_current_chat="/manual ",
                ),
            ],
        ]
    )


def build_single_command_keyboard(
    label: str, prefill: str
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    text=label,
                    switch_inline_query_current_chat=prefill,
                )
            ]
        ]
    )


def format_bcv_usd_to_bs(
    price: Decimal, arguments: list[str]
) -> tuple[Decimal, str]:
    calculator = PriceCalculator(currency_price=price)
    rate_change = calculator.from_usd_to_bs(arguments)
    message = ""
    if len(arguments) > 1:
        sum_amounts = calculator.sum_amounts(arguments)
        message = f"La suma de tus montos es: `{sum_amounts}` $ \n"
    message += f"El precio del dólar es: `{price}` \nAl cambio sería: Bs. `{rate_change}`"
    return rate_change, message


def format_bcv_bs_to_usd(
    price: Decimal, arguments: list[str]
) -> tuple[Decimal, str]:
    calculator = PriceCalculator(currency_price=price)
    rate_change = calculator.from_bs_to_usd(arguments)
    message = ""
    if len(arguments) > 1:
        sum_amounts = calculator.sum_amounts(arguments)
        message = f"La suma de tus montos es: Bs. `{sum_amounts}` \n"
    message += f"El precio del dólar es: `{price}` \nAl cambio sería: $ `{rate_change}`"
    return rate_change, message


def format_manual_usd_to_bs(
    rate: str, amounts: list[str]
) -> tuple[Decimal, str]:
    calculator = PriceCalculator(currency_price=rate)
    rate_change = calculator.from_usd_to_bs(amounts)
    message = ""
    if len(amounts) > 1:
        sum_amounts = calculator.sum_amounts(amounts)
        message = f"La suma de tus montos es: `{sum_amounts}` $ \n"
    message += f"Tu precio del dólar es: `{rate}` \nAl cambio sería: `{rate_change}` Bs"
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
                    "Indica uno o más montos en dólares para convertir a Bs. a tasa BCV.\n"
                    "Ej: `/bcv 10` o `/bcv 10 20`"
                ),
                reply_markup=build_single_command_keyboard(
                    "💵 Escribir monto en USD", "/bcv "
                ),
            )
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
                    "Indica uno o más montos en bolívares para convertir a dólares a tasa BCV.\n"
                    "Ej: `/bs 365` o `/bs 365 420`"
                ),
                reply_markup=build_single_command_keyboard(
                    "🇻🇪 Escribir monto en Bs", "/bs "
                ),
            )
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
                    "Indica la tasa y uno o más montos en dólares.\n"
                    "Ej: `/manual 50 10 15`"
                ),
                reply_markup=build_single_command_keyboard(
                    "✏️ Escribir tasa y monto", "/manual "
                ),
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
