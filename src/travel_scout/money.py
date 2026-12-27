"""An amount of cash in a stated currency."""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Money:
    amount: Decimal
    currency: str  # ISO 4217 code, e.g. "USD" or "EUR"
