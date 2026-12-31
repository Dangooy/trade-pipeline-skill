"""Evidence-based quantity previews for layouts without verified commercial terms.

All results here are review-only. Never infer pricing from quantity or a template.
"""

import math
import re

from ..models.amounts import PricingError


def _label(value):
    return re.sub(r"\s*[,/]\s*", " ", " ".join(value.casefold().split())).rstrip(".")


def _value(value, number, unit):
    if not re.fullmatch(r"\d+(?:\.\d+|,\d{1,2})?", value):
        raise PricingError(f"第 {number} 行数量缺失或格式有歧义，请核对")
    qty = float(value.replace(",", "."))
    if not math.isfinite(qty) or qty <= 0 or (unit == "pcs" and not qty.is_integer()):
        raise PricingError(f"第 {number} 行数量无效，请核对计量单位")
    return qty


def _item(number, desc, value, unit, group=""):
    if not desc:
        raise PricingError(f"第 {number} 行缺少商品名称")
    match = re.search(r"\b(DIN|ISO)\s*(\d+)", group or desc, re.I)
    standard = f"{match[1].upper()} {match[2]}" if match else None
    return dict(
        source_row=number,
        description_raw=desc,
        description=desc,
        standard=standard,
        size=desc if group else None,
        din_group=group,
        quantity=_value(value, number, unit),
        unit=unit,
    )


def _column(labels, *names):
    found = [i for i, value in enumerate(labels) if value in names]
    if len(found) != 1:
        raise PricingError(f"缺少或重复列 {names[0]}，请核对原表")
    return found[0]


def _layout(labels):
    if "qtt pcs" in labels or "qtt kgs" in labels:
        return "parallel"
    if "item size" in labels and "total qty kgs" in labels:
        return "grouped"
    if "ordered quantity" in labels and "name" in labels:
        return "ordered"
    if "product" in labels and {"quantity kgs", "quantity pcs"} <= set(labels):
        return "split"
    if len(labels) == 2 and labels[1] in {"pcs", "pieces"}:
        return "two_columns"
    return None


def _records(layout, labels, body):
    def col(*names):
        return _column(labels, *names)

    if layout == "parallel":
        desc, pcs, kg = col("item", "номенклатура"), col("qtt pcs"), col("qtt kgs")
    elif layout == "split":
        desc, pcs, kg = col("product"), col("quantity pcs"), col("quantity kgs")
    elif layout == "grouped":
        desc, qty, uom = col("item size"), col("total qty kgs"), col("unit")
    elif layout == "ordered":
        desc, qty, uom = (
            col("name"),
            col("ordered quantity"),
            col("unit of measurement (first)", "unit of measurement", "uom", "unit"),
        )
    else:
        desc, qty = 0, 1

    items, group, total, skipped = [], "", None, []
    for n, row in body:
        if not any(row):
            continue
        name = row[desc]
        if layout in {"parallel", "split"}:
            if (
                not row[pcs]
                and not row[kg]
                and re.match(r"^(?:DIN\s*\d+|ISO\s*\d+|Form\s+\w+|Fine\b|Сталь\b)", name, re.I)
            ):
                continue
            if layout == "parallel":
                # Piece count plus its weight equivalent, never two line items.
                item = _item(n, name, row[pcs], "pcs")
                if row[kg]:
                    item["reported_kg"] = _value(row[kg], n, "kgs")
            else:
                if bool(row[pcs]) == bool(row[kg]):
                    raise PricingError(f"第 {n} 行请确认订购量按件还是按公斤")
                item = _item(n, name, row[pcs] or row[kg], "pcs" if row[pcs] else "kgs")
        elif layout == "grouped":
            if not any([name, row[qty], row[uom]]):
                continue  # tolerance detail outside the order columns
            if total is not None:
                raise PricingError("合计之后仍有明细，请核对")
            if name.casefold().rstrip(":") == "total":
                total = _value(row[qty], n, "kgs")
                continue
            if re.match(r"^DIN\s*\d", name, re.I) and not row[qty]:
                group = name
                continue
            if (
                not group
                or not re.match(r"^[MМ]\s*\d", name, re.I)
                or row[uom].lower() not in {"kg", "kgs", "кг"}
            ):
                raise PricingError(f"第 {n} 行分组、规格或公斤单位不明")
            if not row[qty]:
                skipped.append(n)
                continue  # catalogue option; accepted only with a reconciled total below
            item = _item(n, name, row[qty], "kgs", group)
        elif layout == "ordered":
            unit = {"kg": "kgs", "kgs": "kgs", "кг": "kgs", "pcs": "pcs", "шт": "pcs"}.get(
                row[uom].lower()
            )
            if not unit:
                raise PricingError(f"第 {n} 行订购单位不明")
            item = _item(n, name, row[qty], unit)
        else:
            item = _item(n, name, row[qty], "pcs")
        items.append(item)
    if layout == "grouped" and (
        total is None
        or not math.isclose(
            total, math.fsum(item["quantity"] for item in items), rel_tol=0, abs_tol=1e-7
        )
    ):
        raise PricingError("公斤合计缺失或不符，请核对空数量规格和总量")
    return items, skipped


def _compact(rows):
    """Only accept complete lines with explicit piece suffixes or strict alternating rows."""
    lines = [
        (i, [v.strip() for v in row if v.strip()])
        for i, row in enumerate(rows, 1)
        if any(v.strip() for v in row)
    ]
    if not lines:
        return None
    if all(len(cells) == 1 for _, cells in lines):
        values = [cells[0] for _, cells in lines]
        if any(re.search(r"\d+[.,]\d{3}\s*(?:pcs|pairs)\b", v, re.I) for v in values):
            raise PricingError("请确认千分位与小数点的含义，并核对订购单位是件还是对")
        if any(re.search(r"\bMOQ\b|起订量", v, re.I) for v in values):
            raise PricingError("起订量不是本次采购量，请补充各规格数量和单位")
    suffix = re.compile(r"(\d+)\s*(?:pieces?|pcs?|шт\.?|件)", re.I)
    if len(lines[0][1]) == 2 and suffix.fullmatch(lines[0][1][1]):
        items = []
        for n, cells in lines:
            if len(cells) != 2 or not (match := suffix.fullmatch(cells[1])):
                raise PricingError(f"第 {n} 行不是单一商品和件数，请核对")
            items.append(_item(n, cells[0], match[1], "pcs"))
        return items
    # A count heading alone cannot confirm pieces versus packs or pairs.
    if len(lines[0][1]) == 2 and _label(lines[0][1][1]) in {"кол-во", "quantity", "qty"}:
        if len(lines) < 2 or len(lines[1][1]) != 1 or not lines[1][1][0].isdigit():
            return None
        items = []
        for i in range(0, len(lines), 2):
            n, cells = lines[i]
            if i == len(lines) - 1 and re.fullmatch(r"оцинкованные|zinc plated", cells[0], re.I):
                break
            if i + 1 >= len(lines) or len(cells) != (1 if i else 2) or len(lines[i + 1][1]) != 1:
                raise PricingError(f"第 {n} 行商品和下一行数量无法配对")
            if not re.search(r"[MМ]\s*\d|DIN\s*\d|ГОСТ\s*\d", cells[0], re.I):
                raise PricingError(f"第 {n} 行缺少可辨认的商品规格")
            item = _item(n, cells[0], lines[i + 1][1][0], "pcs")
            item["unit_inferred"] = True
            item["quantity_row"] = lines[i + 1][0]
            items.append(item)
        return items
    return None


def preview(rows, doc):
    header = None
    for i, row in enumerate(rows[:20]):
        labels = [_label(v) for v in row]
        layout = _layout(labels)
        if layout:
            if header:
                raise PricingError("多个询价表头，请分表核对")
            header = i, labels, layout
    skipped = []
    if header:
        i, labels, layout = header
        body = ((n, [v.strip() for v in r]) for n, r in enumerate(rows[i + 1 :], i + 2))
        items, skipped = _records(layout, labels, body)
    else:
        items = _compact(rows)
        if items is None:
            return None
    if not items:
        raise PricingError("无可确认商品行，请核对原表")
    return dict(
        format="review",
        skipped_rows=skipped,
        source_file=doc.source_path,
        items=items,
        currency=None,
        price_unit=None,
        review_only=True,
        review_reason="仅提取商品与订购数量，请核对单位、原表和计价依据后转为标准询价表",
    )
