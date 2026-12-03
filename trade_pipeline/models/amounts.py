"""Single pricing contract for quote review, invoice values and workbook formulas."""
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import Enum
from unicodedata import normalize


class PricingError(ValueError):
    """Unrecognized or conflicting pricing data."""


class PricingMode(Enum):
    PER_MILLE = "per_mille"
    PER_TON = "per_ton"
    PER_KG = "per_kg"
    FLAT = "flat"  # Per piece, never a fallback for an unknown unit.

    @property
    def by_weight(self):
        return self in (self.PER_TON, self.PER_KG)

    @property
    def divisor(self):
        return 1000 if self in (self.PER_TON, self.PER_MILLE) else 1

    @property
    def label(self):
        return {
            self.PER_MILLE: "MPCS", self.PER_TON: "TON",
            self.PER_KG: "KG", self.FLAT: "PC",
        }[self]

    @classmethod
    def from_price_unit(cls, price_unit: str | None) -> "PricingMode":
        return parse_price_unit(price_unit).mode


@dataclass(frozen=True)
class PriceBasis:
    currency: str
    mode: PricingMode

    @property
    def label(self):
        return f"{self.currency}/{self.mode.label}"


_ALIASES = {
    PricingMode.FLAT: ("PC", "PCS", "PIECE", "PIECES", "EA", "EACH", "件"),
    PricingMode.PER_MILLE: (
        "MPCS", "1,000 PC", "1,000 PCS", "1,000 PIECES", "1000 PC", "1000 PCS",
        "1000 PIECES", "1,000 PIECE", "1000 PIECE", "千件",
    ),
    PricingMode.PER_KG: ("KG", "KGS", "KILOGRAM", "KILOGRAMS", "公斤", "千克"),
    PricingMode.PER_TON: (
        "T", "MT", "TON", "TONS", "TONNE", "TONNES", "METRIC TON", "METRIC TONS",
        "METRIC TONNE", "METRIC TONNES", "吨", "公吨",
    ),
}
_MODES = {alias.replace(" ", ""): mode for mode, aliases in _ALIASES.items()
          for alias in aliases}


def parse_price_unit(price_unit: str | None, *, currency: str | None = None) -> PriceBasis:
    """Accept an explicit currency plus a known basis, optionally in separate fields."""
    raw = " ".join(normalize("NFKC", price_unit or "").upper().split())
    expected = (currency or "").strip().upper()
    match = re.fullmatch(r"([A-Z]{3})(?:\s*/\s*|\s+PER\s+)(.+)", raw)
    if match:
        ccy, unit = match.groups()
    else:
        ccy, unit = expected, raw
    mode = _MODES.get(unit.replace(" ", ""))
    if mode is None or not re.fullmatch(r"[A-Z]{3}", ccy):
        raise PricingError(f"币种或计价单位缺失／无法识别：{price_unit!r}")
    if expected and ccy != expected:
        raise PricingError(f"计价币种 {ccy} 与单据币种 {expected} 不一致")
    return PriceBasis(ccy, mode)


def _decimal(value, field):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise PricingError(f"{field}缺失或不是有效数字") from None
    if not number.is_finite() or number < 0:
        raise PricingError(f"{field}须为有效的非负数")
    return number


def line_amount(basis: PriceBasis, quantity, weight_kg, unit_price, *, unit=None) -> Decimal:
    """Round each line to 2 decimals (the invoice template's precision), then sum."""
    weight = basis.mode.by_weight
    number = _decimal(weight_kg if weight else quantity, "计价重量 (kg)" if weight else "数量")
    if weight:
        quantity_mode = _MODES.get(normalize("NFKC", unit or "").upper().strip().replace(" ", ""))
        if quantity_mode in (PricingMode.PER_KG, PricingMode.PER_TON):
            quantity_kg = _decimal(quantity, "数量") * quantity_mode.divisor
            if quantity_kg != number:
                raise PricingError(f"商品数量折合 {quantity_kg} kg，与计价净重 {number} kg 不一致")
    if number == 0:
        raise PricingError("计价重量须大于零" if weight else "计价数量须大于零")
    if not weight and number != number.to_integral_value():
        raise PricingError("按件计价时件数须为整数")
    price = _decimal(unit_price, "单价")
    try:
        return (number * price / basis.mode.divisor).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    except InvalidOperation:
        raise PricingError("金额超出可计算范围") from None


def compute_amount(price_unit, quantity, weight_kg, unit_price, *, unit=None) -> float:
    """Numeric total for explicitly priced lines; an unpriced row is a draft row."""
    if unit_price is None:
        return 0.0
    return float(line_amount(parse_price_unit(price_unit), quantity, weight_kg, unit_price, unit=unit))


def amount_formula(price_unit, *, qty_cell: str, weight_cell: str, price_cell: str) -> str:
    """Use the same basis, divisor and line rounding as Python."""
    mode = price_unit.mode if isinstance(price_unit, PriceBasis) else parse_price_unit(price_unit).mode
    source = weight_cell if mode.by_weight else qty_cell
    divisor = f"/{mode.divisor}" if mode.divisor != 1 else ""
    return f"=ROUND({source}{divisor}*{price_cell},2)"


def document_basis(price_unit, currency, items) -> PriceBasis:
    """Allow template defaults only for unpriced legacy drafts."""
    if not any(item.unit_price is not None for item in items):
        price_unit = price_unit or f"{currency or 'CNY'}/MPCS"
    return parse_price_unit(price_unit, currency=currency)


def invoice_quantity_unit(items, requested=None):
    """PI and CI have a single quantity header, so every line must fit that header."""
    labels = [item.unit for item in items]
    if requested:
        labels.append(requested)
    units = {_MODES.get(label.strip().upper()) or label.strip().casefold() for label in labels}
    if len(units) != 1:
        raise PricingError("正式发票仅支持统一的商品数量单位，混合单位请使用工作稿")
    return requested or items[0].unit


def item_amount(basis, item, weight_kg):
    if item.unit_price is None:
        return Decimal("0.00")
    try:
        if not basis.mode.by_weight and (item.unit or "").strip().lower() not in {
            "pc", "pcs", "piece", "pieces", "ea", "each", "件",
        }:
            raise PricingError("按件计价需要件数，不能将重量当作件数")
        return line_amount(basis, item.quantity, weight_kg, item.unit_price, unit=item.unit)
    except PricingError as exc:
        raise PricingError(f"第 {item.no} 项：{exc}") from exc


def pricing_weight_header(header):
    """Recognize total pricing weight in kilograms, separate from per-item weight."""
    label = normalize("NFKC", str(header or "")).casefold()
    label = " ".join(re.sub(r"[()_]", " ", label).split())
    return bool(re.fullmatch(
        r"(?:weight|net(?: weight)?|total net weight|pricing weight|quoted net weight|"
        r"净重|总净重|报价净重|计价重量|计价净重)\s*(?:kg|kgs|kilograms?|千克|公斤)",
        label,
    ))


_CURRENCY_NAMES = {
    "美元": "USD", "欧元": "EUR", "人民币": "CNY", "英镑": "GBP",
    "日元": "JPY", "港币": "HKD", "卢布": "RUB",
}
# Disambiguate common lowercase currency codes from words such as "due".
_CURRENCY_CODES = set("USD EUR CNY GBP JPY HKD RUB CAD AUD NZD CHF SGD KRW INR "
                      "AED SAR THB VND IDR MYR MXN BRL TRY PLN SEK DKK NOK ZAR "
                      "TWD PHP CZK HUF EGP KZT RON UAH BHD KWD OMR QAR".split())
_CURRENCY = r"[A-Za-z]{3}\b|" + "|".join(_CURRENCY_NAMES)
_CURRENCY_CLAUSE = re.compile(
    r"(?i:\b(?:(?:quoted|priced|invoiced|billed|payable|paid|settled|denominated|"
    r"T/T|L/C|payment|settlement|quotation|quote|invoice)\s+in\s+|"
    r"(?:payment|settlement|quotation|quote|invoice)\s+currency\s*(?:is\b\s*|[:=]\s*|\s+)|"
    r"currency of (?:payment|settlement|quotation|invoice)\s*(?:is\b\s*|[:=]\s*|\s+)))"
    r"|(?:付款|支付|报价|开票|结算)(?:币种\s*(?:为|[:：])?\s*|以\s*|用\s*|采用\s*)"
)


def check_terms_currency(terms, basis):
    """Do not emit terms explicitly naming a different quotation/settlement currency."""
    text = " ".join(str(terms.get(key) or "") for key in ("delivery", "payment"))
    text = normalize("NFKC", text)
    # ASCII boundaries also recognize codes next to Chinese text, e.g. 以USD结算.
    named = _CURRENCY_CODES.intersection(re.findall(r"(?a:\b[A-Z]{3}\b)", text))
    if re.search(r"(?ai:\bUS\$)", text):
        named.add("USD")
    named.update(code for name, code in _CURRENCY_NAMES.items() if name in text)
    # Explicit currency labels also allow lower-case codes (e.g. settlement currency is usd).
    for clause in _CURRENCY_CLAUSE.finditer(text):
        tail = clause.string[clause.end():]
        values = re.match(rf"(?:{_CURRENCY})(?:\s*(?:(?i:or|and)\s+|/|或)\s*(?:{_CURRENCY}))*", tail)
        if not values:
            continue
        for value in re.findall(_CURRENCY, values[0]):
            code = _CURRENCY_NAMES.get(value, value.upper())
            if code in _CURRENCY_CODES:
                named.add(code)
    conflicting = sorted(named - {basis.currency})
    if conflicting:
        raise PricingError(
            f"付款／交货条款币种 {'、'.join(conflicting)} 与计价币种 {basis.currency} 不一致"
        )
