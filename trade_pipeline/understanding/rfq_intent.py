"""Keep the task's selected quantity header independent of the proposed mapping."""

import re
import unicodedata

from ..models.amounts import PricingError
from ..models.currencies import CURRENCIES

_RATE_CODES = "|".join(CURRENCIES).lower() + "|rmb"

_ROLE = re.compile(
    r"\b(?:prev(?:ious)?|last|prior|historical|stock|inventory|shipped|delivered|"
    r"balance|remaining|forecast|sample|annual|yearly|monthly|batch|sales|sold)\b"
    r"|上次|上期|上年|历史|库存|已发|已交|剩余|预测|样品|年度|年需求|首批|第一批|销量|月需求"
    r"|остаток|прошл|отгруж|продаж",
    re.I,
)
_CANDIDATE = re.compile(
    r"\b(?:qty|qtt|quantit(?:y|ies)|ordered|pieces?|pcs?|pairs?|kgs?|tons?)\b"
    r"|кол-во|количество|数量|订货数|订购量|件数|需求量|采购量|公斤数|总量",
    re.I,
)
_AUX = re.compile(
    rf"\b(?:{_RATE_CODES})\s*(?:/\s*)?1000\b|千支价|[/]\s*(?:1000|mpcs)|\b(?:box|boxes|pack\w*|cartons?|moq|minimum|price|cost|"
    r"per|amount|weight)\b|单重|每箱|每包|箱数|千只|单价|金额|最低起订|包装|千件|起订量|цена",
    re.I,
)


def normalized(value):
    return " ".join(unicodedata.normalize("NFKC", str(value)).casefold().split())


def secondary(label):
    return bool(_ROLE.search(normalized(label).replace("_", " ")))


def _unit_label(ws, block, cell, read):
    # A heading like PCS may denote quantities. Require exact literal units in every row.
    unit = block["unit"]
    if block.get("unit_column") != cell.column_letter or unit not in ("pcs", "kgs"):
        return False
    labels = {"pcs": {"pcs", "pc"}, "kgs": {"kg", "kgs"}}[unit]
    return normalized(cell.value) in labels and all(
        normalized(read(ws, cell.column_letter + str(n))) in labels
        for first, last in block["rows"]
        for n in range(first, last + 1)
    )


def check_headers(ws, blocks, expected_header, read, unit_of):
    """Look at sibling columns even when the proposed unit is correct."""
    if expected_header is not None and (
        not isinstance(expected_header, str) or not normalized(expected_header)
    ):
        raise PricingError("任务表头不能为空")
    checked = set()
    evidence = []
    for index, b in enumerate(blocks):
        h = b.get("header")
        if b.get("op") in ("parts", "piece_text") or b.get("quantity") == b.get("description"):
            if expected_header is not None:
                raise PricingError("单格明细无法核对独立指定的数量表头")
            continue
        if type(h) is not int or not 1 <= h <= ws.max_row:
            raise PricingError("需提供有效的数量表头行")
        k = h, b["quantity"], b["unit"], index if "unit_column" in b else None
        if k in checked:
            continue
        checked.add(k)
        coord = b["quantity"] + str(h)
        title = normalized(read(ws, coord))
        others = []
        for c in ws[h]:
            if c.value is None or c.coordinate == coord:
                continue
            text = normalized(c.value)
            if text == title:
                raise PricingError("数量栏同名，须核对本次有效列")
            if _unit_label(ws, b, c, read) or re.fullmatch(
                rf"(?:{_RATE_CODES})\s*/\s*(?:kgs?|pcs?)", text
            ):
                continue
            if _AUX.search(text) or not (_CANDIDATE.search(text) or secondary(text)):
                continue
            if unit_of(text) in (None, b["unit"]):
                others.append(c.coordinate)
        if expected_header is not None:
            if title != normalized(expected_header):
                raise PricingError(f"{coord} 与任务指定的数量表头不符")
        elif others or secondary(title):
            raise PricingError(f"请独立指定本次数量表头，复核 {', '.join([coord, *others])}")
        evidence.append(
            dict(
                cell=coord,
                header=title,
                alternatives=others,
                task_header_checked=expected_header is not None,
            )
        )
    return evidence


def pricing_headers(ws, blocks):
    """Collect explicit pricing constraints. Never obtain a price from an RFQ."""
    result = []
    headers = {b.get("header") for b in blocks if type(b.get("header")) is int}
    for n in sorted(headers):
        if not 1 <= n <= ws.max_row:
            continue
        for cell in ws[n]:
            if cell.data_type != "s" or not cell.value:
                continue
            name = normalized(cell.value).upper()
            monetary = re.search(r"\b(?:PRICE|AMOUNT|CURRENCY|ЦЕНА|ИТОГО)\b|单价|报价|币种", name)
            # Require a unit rate or an explicit monetary heading. Qty/Kgs is
            # not a price and a currency code may also be a common word.
            rate = re.search(
                r"\b([A-Z]{3})\s*(?:/| PER |\s)\s*(1,?000\s*PCS?|MPCS|PCS?|KGS?|КГ|TONS?|MT)\b",
                name,
            )
            if rate and (
                rate[1] in ("QTY", "QTT", "MOQ", "BOX", "PER", "NET")
                or (rate[1] not in CURRENCIES and rate[1] != "RMB" and "/" not in rate[0])
            ):
                rate = None
            if not rate and not monetary:
                continue
            codes = set(re.findall(rf"\b(?:{_RATE_CODES.upper()})\b", name))
            if rate:
                codes.add(rate[1])
            if not codes:
                continue
            units = set()
            for raw in re.findall(
                r"(?<![A-Z0-9])(?:1,?000\s*PCS?|MPCS|PCS?|KGS?|КГ|1?TONS?|MT)\b", name
            ):
                token = raw.replace(",", "").replace(" ", "")
                units.add(
                    "MPCS"
                    if token.startswith(("1000", "MPCS"))
                    else "KG"
                    if token in ("KG", "KGS", "КГ")
                    else "TON"
                    if token in ("1TON", "1TONS", "TON", "TONS", "MT")
                    else "PC"
                )
            result.append(
                dict(
                    cell=cell.coordinate,
                    header=str(cell.value),
                    currencies=sorted({"CNY" if c == "RMB" else c for c in codes}),
                    modes=sorted(units),
                )
            )
    return result
