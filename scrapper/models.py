import re
from dataclasses import dataclass
from decimal import (
    ROUND_HALF_EVEN,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
)
from typing import Optional

from scrapper.exceptions import NotValidAmount

AMOUNT_PATTERN = re.compile(r"^\d+(\.\d+)?\Z")
MAX_AMOUNT_LENGTH = 20
MAX_AMOUNTS = 20


@dataclass
class PriceCalculator:
    currency_price: Decimal | str

    def __post_init__(self):
        if isinstance(self.currency_price, str):
            self.currency_price = self.validate_amounts([self.currency_price])[
                0
            ]
        elif not isinstance(self.currency_price, Decimal):
            raise NotValidAmount("Invalid currency price")

        if not self.currency_price.is_finite() or self.currency_price <= 0:
            raise NotValidAmount("Currency price must be greater than zero")

    def validate_amounts(self, amounts: list[str]) -> list[Decimal]:
        if not amounts or len(amounts) > MAX_AMOUNTS:
            raise NotValidAmount("Invalid number of amounts")
        decimal_amounts: list[Decimal] = []
        for amount in amounts:
            if not isinstance(amount, str):
                raise NotValidAmount("Amount must be a string")
            normalized = amount.replace(",", ".")
            if (
                len(normalized) > MAX_AMOUNT_LENGTH
                or not AMOUNT_PATTERN.match(normalized)
            ):
                raise NotValidAmount(amount)
            try:
                value = Decimal(normalized)
            except InvalidOperation as exc:
                raise NotValidAmount(amount) from exc
            if not value.is_finite():
                raise NotValidAmount(amount)
            decimal_amounts.append(value)
        return decimal_amounts

    def sum_amounts(self, amounts: list[str]) -> Decimal:
        return sum(self.validate_amounts(amounts), Decimal("0"))

    def from_usd_to_bs(self, amounts: list[str]) -> Decimal:
        amounts_parsed = self.validate_amounts(amounts)
        try:
            return sum(amounts_parsed, Decimal("0")) * self.currency_price
        except (InvalidOperation, Overflow) as exc:
            raise NotValidAmount("Amount overflow") from exc

    def from_bs_to_usd(self, amounts: list[str]) -> Decimal:
        amounts_parsed = self.validate_amounts(amounts)
        try:
            return self.round(
                sum(amounts_parsed, Decimal("0")) / self.currency_price
            )
        except (DivisionByZero, InvalidOperation, Overflow) as exc:
            raise NotValidAmount("Invalid conversion") from exc

    def round(self, amount: Decimal, decimals: Optional[int] = None) -> Decimal:
        decimals = decimals or 3
        return amount.quantize(
            Decimal(f"1e-{decimals}"), rounding=ROUND_HALF_EVEN
        )
