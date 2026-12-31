"""Invoice currencies supported here. Not an FX service or an exhaustive ISO list.

Minor units follow ISO 4217 List One (SIX maintenance agency), not cash rounding
or provider-specific payment APIs. Invoice policy: round each line half up.
"""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from types import MappingProxyType


class PricingError(ValueError):
    """Unrecognized or conflicting pricing data."""


@dataclass(frozen=True)
class Currency:
    code: str
    digits: int
    minor_names: tuple[str, str] | None = None

    @property
    def amount_format(self):
        return "#,##0" + ("." + "0" * self.digits if self.digits else "")

    @property
    def price_format(self):
        # Unit prices may have more precision than a posted line amount.
        places = max(2, self.digits)
        return "#,##0." + "0" * places + "#" * (10 - places)

    def money(self, value):
        try:
            number = Decimal(str(value))
            if number.is_finite():
                return number.quantize(Decimal(1).scaleb(-self.digits), rounding=ROUND_HALF_UP)
        except InvalidOperation:
            pass
        raise PricingError(f"{self.code} 金额不是有效数字或超出范围")

    def words(self, amount, spell):
        value = self.money(amount)
        scale = 10**self.digits
        whole, part = divmod(int(abs(value) * scale), scale)
        result = self.code + (" MINUS " if value < 0 else " ") + spell(whole)
        if part:
            if self.minor_names:
                result += " AND " + spell(part) + " " + self.minor_names[part != 1]
            else:
                result += f" AND {part:0{self.digits}d}/{scale}"
        return result + " ONLY"


# Keep the first three wizard choices stable. Where wording isn't defined use
# an exact fraction in the currency's own minor unit, never assume CENTS.
_NAMES = {
    **dict.fromkeys("USD EUR HKD CAD AUD NZD SGD ZAR".split(), ("CENT", "CENTS")),
    "CNY": ("FEN", "FEN"),
    "GBP": ("PENNY", "PENCE"),
    "RUB": ("KOPEK", "KOPEKS"),
    "AED": ("FILS", "FILS"),
    "BHD": ("FILS", "FILS"),
    "KWD": ("FILS", "FILS"),
    "OMR": ("BAISA", "BAISAS"),
}
_CODES = (
    "USD CNY EUR GBP JPY HKD RUB CAD AUD NZD CHF SGD KRW INR "
    "AED SAR THB VND IDR MYR MXN BRL TRY PLN SEK DKK NOK ZAR "
    "TWD PHP CZK HUF EGP KZT RON UAH BHD KWD OMR QAR"
).split()
_DIGITS = {"JPY": 0, "KRW": 0, "VND": 0, "BHD": 3, "KWD": 3, "OMR": 3}
CURRENCIES = MappingProxyType({c: Currency(c, _DIGITS.get(c, 2), _NAMES.get(c)) for c in _CODES})
CURRENCY_NAMES = {
    "美元": "USD",
    "欧元": "EUR",
    "人民币": "CNY",
    "英镑": "GBP",
    "日元": "JPY",
    "港币": "HKD",
    "卢布": "RUB",
    "迪拉姆": "AED",
    "科威特第纳尔": "KWD",
    "韩元": "KRW",
    "越南盾": "VND",
    "瑞士法郎": "CHF",
}


def currency_spec(code):
    key = code.strip().upper() if isinstance(code, str) else ""
    if key not in CURRENCIES:
        raise PricingError(f"未支持的币种 {code!r}，请核对币种代码及精度")
    return CURRENCIES[key]
