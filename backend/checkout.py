from decimal import Decimal

from pydantic import BaseModel, Field, StrictInt

CURRENCY_MINOR_UNITS = {"CNY": 100, "USD": 100, "JPY": 1}
CURRENCY_TOKEN = r"US\$|USD|美元|美金|CNY|RMB|人民币|JPY|日元|円|元|\$|¥"
CURRENCY_ALIASES = {"$": "USD", "us$": "USD", "usd": "USD", "美元": "USD", "美金": "USD",
                    "cny": "CNY", "rmb": "CNY", "人民币": "CNY", "元": "CNY",
                    "jpy": "JPY", "日元": "JPY", "円": "JPY"}


def parse_budget(amount: Decimal, markers: tuple[str | None, ...], currency: str, minor_unit: int) -> tuple[int | None, str | None]:
    if any(CURRENCY_ALIASES.get(marker.casefold(), currency) != currency or
           (marker == "¥" and currency == "USD") for marker in markers if marker):
        return None, "currency"
    numerator, denominator = amount.as_integer_ratio()
    minor, remainder = divmod(numerator * minor_unit, denominator)
    return (None, "budget") if remainder or minor <= 0 else (minor, None)


class CartItemIn(BaseModel):
    product_id: StrictInt = Field(gt=0)
    quantity: StrictInt = Field(ge=1, le=20)
