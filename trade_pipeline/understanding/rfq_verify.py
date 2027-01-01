"""Second pass over source cells, independent of the mapping executor and parser."""

from decimal import Decimal
from io import BytesIO
import re

from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string

from ..models.amounts import PricingError
from ..models.currencies import CURRENCIES
from .rfq_intent import check_headers
from .rfq_parts import check_parts, check_weight, group_evidence, require
from ..extractors.excel_extractor import MAX_ROWS


_UNITS = {
    "pcs": r"pcs?|pieces?|шт|件|个|片|支|只|unidades?",
    "kgs": r"kgs?|кг|公斤|千克",
    "tons": r"tons?|mt|吨",
    "pairs": r"pairs?|对|пар",
}
_BAD = r"pack(?:et|age|aging|ing|s)?|carton|\bbox(?:es)?\b|每包|price|amount|单耗|每套|单价|kg/1000|千只|weight|每盒|总价|金额|minimum|合计金额|gross|net weight|kg/mpcs|per box|box qty|box pcs|minimum|moq|цена|单价|金额|单重|包装|每箱|起订|箱数|千件|千对|箱入|千支"


def _value(ws, ref):
    if not isinstance(ref, str) or not re.fullmatch(r"[A-Z]{1,3}[1-9]\d{0,3}", ref):
        raise PricingError("非法证据坐标")
    if (
        int(re.search(r"[0-9]+", ref)[0]) > MAX_ROWS
        or column_index_from_string(ref.rstrip("0123456789")) > 256
    ):
        raise PricingError("证据超出工作表")
    cell = ws[ref]
    if (
        cell.data_type in ("f", "e", "b")
        or cell.value is None
        or ws.row_dimensions[cell.row].hidden
        or any(
            dim.hidden and dim.min <= cell.column <= dim.max
            for dim in ws.column_dimensions.values()
            if dim.min and dim.max
        )
        or ws.column_dimensions[cell.column_letter].hidden
    ):
        raise PricingError(f"{ref} 的证据缺失、隐藏或为公式")
    return str(cell.value).strip()


def _unit(text):
    found = [
        k
        for k, pat in _UNITS.items()
        if re.search(rf"(?<![a-zа-я])(?:{pat})(?![a-zа-я])", text, re.I)
    ]
    if len(found) > 1:
        raise PricingError("同一栏包含多个单位，须核对件、对和重量")
    return found[0] if found else None


def _check(ws, b, n, item, headers):
    q = b["quantity"] + str(n)
    d = b["description"] + str(n)
    raw = _value(ws, q)
    desc = _value(ws, d)
    unit = b["unit"]
    if (
        item["source_row"] != n
        or item["quantity_cell"] != q
        or item["description_cell"] != d
        or item["unit"] != unit
    ):
        raise PricingError("输出位置或单位与映射不一致")
    if "context" in b and _value(ws, b["context"]) != item.get("group"):
        raise PricingError("分组信息不一致")
    if not re.search(r"[^\d\s.,+-]", desc):
        raise PricingError(f"{d} 缺少可辨认的商品描述")
    if b.get("op") == "piece_text":
        tokens = raw.lower().split()
        require(
            len(tokens) == 2
            and tokens[0].isascii()
            and tokens[0].isdigit()
            and tokens[1] in {"pcs", "piece", "pieces"}
            and unit == "pcs"
            and not re.search(
                _BAD
                + r"|\b(?:per|kit|sample|stock|previous|pairs?)\b|库存|样品|每|上次|历史|[0-9]\s*(?:pcs|件|pieces|kg)",
                desc,
                re.I,
            ),
            f"{q} 不能确认是本次独立件数",
        )
        raw = tokens[0]
    elif q == d:
        m = re.search(r"\s+([0-9]+)\s*(pcs?|pieces?|шт\.?|件)$", raw, re.I)
        if (
            not m
            or _unit(m[2]) != unit
            or _unit(raw[: m.start()])
            or re.search(r"\d[.,]\d{3}$", raw[: m.start()])
        ):
            raise PricingError(f"{q} 不是单一明确的行末件数")
        if re.search(r"(?:\d,\d+|(?<!\w)\d{1,3}\s+\d{3})\s*(?:pcs?|pieces?|шт\.?|件)$", raw, re.I):
            raise PricingError(f"{q} 数字分隔不清")
        desc, raw = raw[: m.start()].strip(), m[1]
    else:
        h = b.get("header")
        if type(h) is not int or not 1 <= h < n:
            raise PricingError("数量列必须引用上方表头")
        if h not in headers:
            headers[h] = tuple(ws[h])
        title = " ".join(_value(ws, b["quantity"] + str(h)).lower().split())
        if (
            re.search(_BAD, title)
            or re.search(
                r"(?:^|\s)(?:cartons?|boxes|pallets?|packing|pack|box|minimum)(?:\s|$)", title
            )
            or not re.search(
                r"qty|qtt|quantity|quantities|кол-во|数量|需求量|采购量|用量|总量|件数|总数|年需求|年用量|total|quantidade|pieces|pcs|количество|bedarf|menge",
                title,
            )
        ):
            raise PricingError(f"{q} 数量列依据不足")
        evidence = _unit(title)
        unit_headers = [
            c.column_letter
            for c in headers[h]
            if str(c.value).strip().casefold()
            in {
                "unit",
                "uom",
                "单位",
                "计量单位",
                "数量单位",
                "unit of measurement",
                "unidade",
                "ед. изм.",
            }
        ]
        if unit_headers and unit_headers != [b.get("unit_column")]:
            raise PricingError("必须映射唯一的计量单位列")
        if "unit_column" in b:
            if not re.fullmatch(r"[A-Z]{1,3}", b["unit_column"]):
                raise PricingError("单位列无效")
            if b["unit_column"] in (b["quantity"], b["description"]):
                raise PricingError("单位列不能复用商品或数量列")
            line_unit = _unit(_value(ws, b["unit_column"] + str(n)))
            if line_unit != unit:
                raise PricingError(f"{q} 行单位冲突")
            evidence = evidence or line_unit
        if evidence != unit:
            if (
                evidence
                or unit != "pcs"
                or "multiply" not in b
                or h < 2
                or not any(str(c.value).strip().casefold() == "kits" for c in ws[h - 1])
            ):
                raise PricingError(f"{q} 未找到一致的单位依据")
            item["unit_inferred"] = True
        siblings = [" ".join(str(c.value or "").lower().split()) for c in headers[h]]
        if siblings.count(title) > 1:
            raise PricingError("数量栏同名，须核对本次有效列")
        if {"box pcs", "box qty"} <= set(siblings):
            if b.get("multiply") != [
                ws.cell(h, siblings.index(s) + 1).column_letter for s in ("box pcs", "box qty")
            ]:
                raise PricingError("须用每箱件数和箱数交叉核对")
    if "万" in raw:
        coefficient, _, suffix = raw.partition("万")
        if (
            q == d
            or unit != "pcs"
            or suffix.strip() not in {"个", "件", "片", "只", "支"}
            or not re.fullmatch(r"[1-9][0-9]*", coefficient.strip())
        ):
            raise PricingError(f"{q} 万件换算依据不足")
        raw = str(int(coefficient) * 10000)
        item["source_quantity"] = _value(ws, q)
        item["quantity_scale"] = 10000
    if not desc or item["description_raw"] != desc or not re.fullmatch(r"\d+(?:\.\d+)?", raw):
        raise PricingError(f"{q} 商品或数量与原表不符")
    value = Decimal(raw)
    if (
        value <= 0
        or value != Decimal(str(item["quantity"]))
        or (
            unit in {"pcs", "pairs"}
            and (value != value.to_integral_value() or re.fullmatch(r"\d+\.\d{3}", raw))
        )
    ):
        raise PricingError(f"{q} 数量精度或分隔符待确认")
    if "multiply" in b:
        refs = b["multiply"]
        if not isinstance(refs, list) or len(refs) != 2:
            raise PricingError("乘积核对应有两个因子")
        coords = [r + str(n) if re.fullmatch(r"[A-Z]{1,3}", r) else r for r in refs]
        if len({q, *coords}) != 3:
            raise PricingError("乘积必须有独立来源")
        factors = [_value(ws, r) for r in coords]
        if (
            not all(re.fullmatch(r"[1-9]\d*", f) for f in factors)
            or Decimal(factors[0]) * Decimal(factors[1]) != value
        ):
            raise PricingError(f"{q} 与乘积不符")
        item["verified_factors"] = coords


def _packing_summary(ws, blocks, seen):
    """Only a labelled final row with independently summable packing and order columns."""
    b = blocks[0]
    h = b.get("header")
    if not h or any(
        "op" in x
        or any(x.get(k) != b.get(k) for k in ("header", "description", "quantity", "unit"))
        for x in blocks
    ):
        return set()
    last = ws.max_row
    if max(seen) + 1 != last or len(seen) < 2:
        return set()
    d, q = b["description"], b["quantity"]
    if not re.fullmatch(r"(?:total|合计|总计)[:：]?", str(ws[d + str(last)].value).strip(), re.I):
        return set()
    _value(ws, d + str(last))
    cols = {c.column_letter for c in ws[last] if c.value is not None} - {d}
    if q not in cols or len(cols) < 2:
        return set()
    for col in cols:
        if col != q and _value(ws, col + str(h)).casefold() not in {
            "cartons",
            "pallets",
            "箱数",
            "托数",
        }:
            return set()
        values = []
        for n in [*sorted(seen), last]:
            text = _value(ws, col + str(n))
            if not re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,8})?", text):
                return set()
            values.append(Decimal(text))
        require(sum(values[:-1]) == values[-1], f"{col}{last} 与明细和不符")
    return {last}


def _reserved_tail(ws, blocks, seen):
    """Recognize only an empty formula tail closed by an exact same-column SUM.

    No formula result is trusted. The detail evidence must be contiguous and literal.
    All skipped rows remain visible to the reviewer.
    """
    if len(blocks) != 1 or len(blocks[0]["rows"]) != 1:
        return set()
    b = blocks[0]
    if b["description"] == b["quantity"]:
        return set()
    first, last = b["rows"][0]
    q, d = b["quantity"], b["description"]
    if len(seen) != last - first + 1:
        return set()
    for n, row in enumerate(ws.iter_rows(min_row=last + 1), start=last + 1):
        if ws.row_dimensions[n].hidden:
            return set()
        expected = f"=SUM({q}{first}:{q}{n - 1})"
        if ws[q + str(n)].value == expected and any(
            str(c.value).strip().casefold() in {"total", "合计", "总计"} for c in row
        ):
            # No literal quantities in other columns of the summary.
            if any(
                c.value is not None
                and c.data_type != "f"
                and (c.data_type != "s" or re.search(r"\d", str(c.value)))
                for c in row
            ):
                return set()
            for c in row:
                if c.data_type == "f" and not re.fullmatch(
                    rf"=SUM(?:PRODUCT)?\([A-Z]{{1,3}}{first}:[A-Z]{{1,3}}{n - 1}(?:,[A-Z]{{1,3}}{first}:[A-Z]{{1,3}}{n - 1})*\)",
                    str(c.value),
                ):
                    return set()
            return set(range(last + 1, n + 1))
        if ws[q + str(n)].value is not None or ws[d + str(n)].value is not None:
            return set()
        for cell in row:
            if cell.value is None or str(cell.value).strip().upper() in CURRENCIES:
                continue
            if cell.data_type != "f" or not re.fullmatch(
                r"=[A-Z0-9(),*/.+<> =$-]+", str(cell.value)
            ):
                return set()
            refs = re.findall(r"[A-Z]{1,3}(\d+)", cell.value)
            if not refs or any(ref != str(n) for ref in refs):
                return set()
    return set()


def _weight_conflicts(ws, block, rows):
    """Cross-check only explicit kg per piece and ordered kg in the same block."""
    header = block.get("header")
    if not header or block.get("unit") != "pcs":
        return []
    unit, total = [], []
    for cell in ws[header]:
        title = re.sub(r"[\s,.()]+", "", str(cell.value).casefold())
        if re.fullmatch(r"(?:unit)?(?:weight)?kg/pcs?", title):
            unit.append(cell.column_letter)
        if re.fullmatch(r"(?:order)?(?:qty|qtt|quantity)kgs?", title):
            total.append(cell.column_letter)
    if not unit or not total:
        return []
    require(len(unit) == len(total) == 1, "单重或总重列不唯一")
    conflicts = []
    for item in rows:
        row = str(item["source_row"])
        a, b = unit[0] + row, total[0] + row
        if ws[a].value is None and ws[b].value is None:
            continue
        require(
            all(ws[c].data_type == "n" and ws[c].value is not None for c in (a, b)),
            f"{a}/{b} 单重和总重须为明确数值",
        )
        per, kg = (Decimal(_value(ws, c)) for c in (a, b))
        calculated = Decimal(str(item["quantity"])) * per
        if per <= 0 or kg <= 0 or kg != calculated:
            conflicts.append(
                dict(
                    quantity_cell=item["quantity_cell"],
                    per_cell=a,
                    total_cell=b,
                    calculated_kg=str(calculated),
                    listed_kg=str(kg),
                )
            )
    return conflicts


def verify(data, plan, items, *, expected_header=None):
    book = load_workbook(BytesIO(data), data_only=False)
    try:
        ws = book[plan["sheet"]]
        evidence = check_headers(ws, plan["blocks"], expected_header, _value, _unit)
        if plan["blocks"][0].get("op") == "piece_text":
            b = plan["blocks"][0]
            rows = {i["source_row"] for i in items}
            require(
                all(
                    c.row in rows and c.column_letter in {b["description"], b["quantity"]}
                    for row in ws.iter_rows()
                    for c in row
                    if c.value is not None
                ),
                "无表头件数模式不允许表头、其他列或未覆盖内容",
            )
        seen = set()
        headers = {}
        cursor = 0
        totals = set()
        conflicts = []
        from .rfq_sections import sections

        compound, notes, rates = sections(ws, plan["blocks"], _value)
        groups = {}
        for b in plan["blocks"]:
            begin = cursor
            for start, end in b["rows"]:
                for n in range(start, end + 1):
                    require(
                        n not in seen and n not in totals and cursor < len(items), "重复或缺失明细"
                    )
                    if b.get("op") == "parts":
                        count = b["parts"]
                        require(
                            all(
                                c.value is None
                                or c.column_letter == b["column"]
                                or not str(c.value).strip()
                                for c in ws[n]
                            ),
                            f"第 {n} 行还有其他列，单格模式无法确认完整性",
                        )
                        check_parts(
                            _value(ws, b["column"] + str(n)), n, b, items[cursor : cursor + count]
                        )
                        cursor += count
                    else:
                        if b.get("op") != "kg_total":
                            _check(ws, b, n, items[cursor], headers)
                        cursor += 1
                    seen.add(n)
            conflicts.extend(_weight_conflicts(ws, b, items[begin:cursor]))
            marked = (
                {j: compound[j] for j in b["groups"]} if compound else group_evidence(ws, b, _value)
            )
            require(groups.keys().isdisjoint(marked), "分组重复")
            groups.update(marked)
            if b.get("op") == "kg_total":
                totals.add(check_weight(ws, b, items[begin:cursor], _value))
        require(groups.keys().isdisjoint(seen | totals), "分组与数据冲突")
        require(seen and cursor == len(items), "输出条数不一致")
        if any("schedule_total" in b for b in plan["blocks"]):
            from .rfq_schedule import verify_schedule

            audit = verify_schedule(ws, plan["blocks"], items, _value)
            return dict(
                sheet=ws.title,
                other_sheets=[s for s in book.sheetnames if s != ws.title],
                review_only=True,
                status="仅预览，未生成单证",
                review="逐项核对空量规格、技术要求和合计，未填写数量不代表零",
                skipped_rows=[
                    n
                    for n, row in enumerate(ws.values, 1)
                    if n not in seen and any(v is not None for v in row)
                ],
                reserved_and_total_rows=[],
                quantity_headers=evidence,
                items=items,
                **audit,
            )
        reserved = (
            set()
            if any("op" in b for b in plan["blocks"])
            else _reserved_tail(ws, plan["blocks"], seen)
        )
        reserved.update(notes)
        packing_totals = _packing_summary(ws, plan["blocks"], seen)
        part_columns = {b["column"] for b in plan["blocks"] if b.get("op") == "parts"}
        ignored = []
        preamble = []
        first_header = min((b.get("header", 1) for b in plan["blocks"]), default=1)
        for row in ws.iter_rows():
            n = row[0].row
            if n in seen:
                continue
            cells = [c for c in row if c.value is not None and str(c.value).strip()]
            if not cells:
                continue
            ignored.append(n)
            if n < first_header and len(cells) == 1 and cells[0].data_type == "s":
                try:
                    label = _value(ws, cells[0].coordinate)
                except PricingError:
                    label = ""  # Hidden titles stay unexplained and cannot enter a quote.
                if re.fullmatch(
                    r"\[?(?:report|title|quotation|request for quotation|inquiry|rfq|询价单|报价单)\]?",
                    label,
                    re.I,
                ):
                    preamble.append(dict(row=n, cell=cells[0].coordinate, text=label))
            if n in reserved or n in groups or n in packing_totals:
                continue
            for c in cells:
                if c.column_letter in part_columns and re.search(
                    r"\d\s*(?:pcs?|pieces?|шт|件|kg|对)", str(c.value), re.I
                ):
                    raise PricingError(f"未映射的可能片段 {c.coordinate}")
                if n in totals and any(
                    b.get("op") == "kg_total"
                    and b["rows"][0][1] + 1 == n
                    and b["quantity"] == c.column_letter
                    for b in plan["blocks"]
                ):
                    continue
                # Only a verified header may contain a bare currency/MPCS rate.
                rate = re.fullmatch(r"([A-Z]{3})\s*/\s*1000\s*PCS", str(c.value).strip().upper())
                if (
                    rate
                    and rate[1] in CURRENCIES
                    and any(b.get("header") == n for b in plan["blocks"])
                ):
                    _value(ws, c.coordinate)
                    continue
                if re.fullmatch(
                    r"(?:FOB\s+)?(?:unit\s+)?price\s*/\s*1000\s*pcs", str(c.value).strip(), re.I
                ):
                    continue
                if (
                    c.data_type in {"n", "f"}
                    or re.fullmatch(r"\s*[\d,. ]+\s*", str(c.value))
                    or re.search(
                        r"\d\s*(?:万\s*)?(?:pcs?|pieces?|шт|件|个|片|只|支|对|公斤|kg)\s*$",
                        str(c.value),
                        re.I,
                    )
                ):
                    if not any(
                        b.get("header") == n and c.coordinate in b.get("multiply", [])
                        for b in plan["blocks"]
                    ):
                        raise PricingError(f"未映射的可能数量 {c.coordinate}，请核对漏行")
        for item in items:
            if re.fullmatch(r"[MМ]\s*\d+(?:[.,]\d+)?", item["description_raw"], re.I):
                match = re.fullmatch(r"DIN\s*(\d{3,6})(?:\s+ZP)?", item.get("group", ""), re.I)
                if match:
                    item.update(size=item["description_raw"], standard="DIN " + match[1])
        return dict(
            sheet=ws.title,
            other_sheets=[s for s in book.sheetnames if s != ws.title],
            status="仅预览，未生成单证",
            review_only=True,
            review="请核对未映射行、其他表、单位与商品语义",
            skipped_rows=ignored,
            **({"verified_preamble": preamble} if preamble else {}),
            reserved_and_total_rows=sorted(reserved | packing_totals),
            group_evidence=[groups[n] for n in sorted(groups)],
            quantity_headers=evidence,
            verified_weight_totals=sorted(totals),
            weight_conflicts=conflicts,
            **({"section_rates": rates} if rates else {}),
            items=items,
        )
    finally:
        book.close()


def check_requested_unit(preview, expected_unit):
    """Caller context is independent of the model's choice of column and unit."""
    if expected_unit is None:
        return preview
    require(expected_unit in ("pcs", "kgs", "pairs", "tons"), "未支持的任务单位")
    require(
        preview.get("items")
        and all(
            i.get("unit") == expected_unit and not i.get("unit_inferred") for i in preview["items"]
        ),
        f"与任务要求的 {expected_unit} 不一致或仍有推断单位，请核对",
    )
    return preview
