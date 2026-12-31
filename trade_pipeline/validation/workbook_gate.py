"""Read the actual staged workbooks against a pre-render order snapshot."""

import math
from pathlib import Path

from openpyxl import load_workbook

from ..models.amounts import document_basis, invoice_quantity_unit, item_amount
from ..models.order_model import effective_weight_kg
from ..writers.pl_writer_lite import compute_packing_summary


def _expect(ws, col, row, expected):
    cell = ws[f"{col}{row}"]
    value = cell.value
    if ws.row_dimensions[row].hidden:
        raise ValueError(f"{ws.title}!{row} 隐藏行")
    if isinstance(expected, (int, float)):
        ok = type(value) in (int, float) and math.isclose(
            value, expected, abs_tol=1e-10, rel_tol=2e-15
        )
    else:
        ok = value == expected and (cell.data_type == "f") == str(expected).startswith("=")
    if not ok:
        raise ValueError(f"{ws.title}!{col}{row} 预期 {expected!r}，实读 {value!r}")


def _find(ws, col, value):
    hits = [c.row for c in ws[col] if c.value == value]
    if len(hits) != 1:
        raise ValueError(f"{ws.title} 找不到唯一标识 {value!r}")
    _expect(ws, col, hits[0], value)
    return hits[0]


def _check_sheet(ws, role, model, basis, lines, summary):
    unit = invoice_quantity_unit(model.items)
    order = model.order
    if any(d.hidden for d in ws.column_dimensions.values()):
        raise ValueError(f"{role} 含隐藏列")
    if role == "pl":
        desc, cols = "B", "CDEFG"
        header = _find(ws, "E", f"Qty ({unit})")
        _expect(ws, "G", _find(ws, "F", "PI No.:"), order.pi_number)
        _expect(ws, "D", header, "AVG KGS/CTN")
    elif role == "pi":
        desc, cols = "A", "LMNO"
        header = _find(ws, "A", f"Order No.: {order.order_no}")
        _find(ws, "O", order.pi_number)
        _expect(ws, "L", header - 1, f"Qty ({unit})")
        _expect(ws, "M", header - 1, "Weight\n(kgs)")
        _expect(ws, "N", header - 1, f"Unit Price\n({basis.label})")
        _expect(ws, "O", header - 1, f"Total Amount\n({basis.currency})")
        _expect(ws, "O", header, basis.currency)
    else:
        desc, cols = "C", "NOPQ"
        _find(ws, "Q", order.ci_number)
        _find(ws, "Q", order.pi_number)
        header = _find(ws, "C", f"Order No.:{order.pi_number}")
        for col, label in zip(cols, [unit, "kgs", basis.label, f"{basis.currency}/ FOB PRICE"]):
            _expect(ws, col, header, label)
        nw = sum(effective_weight_kg(it) for it in model.items)
        gw = summary["total_gross_weight"]
        _find(ws, "A", f"N.W.:{nw:,.2f}KGS  G.W.:{gw:,.2f}KGS")
    first = row = header + 1
    previous = None
    for idx, (it, line) in enumerate(zip(model.items, lines, strict=True), 1):
        group = it.group_key or it.standard or ""
        if group and group != previous:
            _expect(ws, desc, row, group)
            for col in cols:
                _expect(ws, col, row, None)
            previous = group
            row += 1
        _expect(ws, desc, row, it.description)
        kg = effective_weight_kg(it)
        if role == "pl":
            _expect(ws, "A", row, idx)
            values = [line.cartons, kg / line.cartons, it.quantity, kg, None]
        else:
            source = cols[int(basis.mode.by_weight)]
            divisor = f"/{basis.mode.divisor}" if basis.mode.divisor != 1 else ""
            formula = f"=ROUND({source}{row}{divisor}*{cols[2]}{row},{basis.spec.digits})"
            if ws[f"{cols[3]}{row}"].number_format != basis.spec.amount_format:
                raise ValueError(f"{role} 金额小数位与币种不符")
            values = [it.quantity, kg, it.unit_price, formula]
        for col, value in zip(cols, values, strict=True):
            _expect(ws, col, row, value)
        row += 1
    end = row - 1
    if role == "ci":
        for col in desc + cols:
            _expect(ws, col, row, None)
        row += 1
    _expect(ws, desc, row, "TOTAL:")
    if role == "pl":
        values = [
            summary["total_cartons"],
            None,
            sum(i.quantity for i in model.items),
            round(sum(effective_weight_kg(i) for i in model.items), 2),
            summary["total_gross_weight"],
        ]
    else:
        values = [f"=SUM({c}{first}:{c}{end})" for c in cols]
        if ws[f"{cols[3]}{row}"].number_format != basis.spec.amount_format:
            raise ValueError(f"{role} 合计精度与币种不符")
        values[2] = basis.currency
        if role == "pi":
            values[0] = None
    for col, value in zip(cols, values, strict=True):
        _expect(ws, col, row, value)
    if role == "ci":
        from ..writers.ci_writer import amount_to_words
        total = sum(item_amount(basis,it,effective_weight_kg(it)) for it in model.items)
        pending = not total and any(i.unit_price is None for i in model.items)
        words = "(PRICES TO BE CONFIRMED)" if pending else amount_to_words(total, basis.currency) + "."
        _expect(ws, "A", row+1, "SAY: " + words)
    for r in range(row + 1, ws.max_row + 1):
        if any(
            ws[f"{c}{r}"].data_type in {"n", "f"} and ws[f"{c}{r}"].value is not None for c in cols
        ):
            raise ValueError(f"{role} 合计后有额外数值行 {r}")


def verify_generated(model, config, stage, review=None, *, draft=False):
    items = model.items
    ids = {it.item_uuid for it in items}
    if not items or len(ids) != len(items) or any(not str(i or "").strip() for i in ids):
        raise ValueError("缺少商品或明细标识不唯一")
    basis = document_basis(model.order.price_unit, model.order.currency, items)
    for it in items:
        kg = effective_weight_kg(it)
        if not it.description.strip() or any(
            (v or "").lstrip().startswith("=") for v in (it.description, it.group_key, it.standard)
        ):
            raise ValueError(f"规格文本无效 #{it.no}")
        if (
            not kg
            or not math.isfinite(kg)
            or kg <= 0
            or not math.isfinite(it.quantity)
            or it.quantity <= 0
        ):
            raise ValueError(f"数量或净重无效 #{it.no}")
        if it.unit.lower() in {"pcs", "pc", "pairs", "件"} and not float(it.quantity).is_integer():
            raise ValueError(f"件数无效 #{it.no}")
        multiplier = {"kg": 1, "kgs": 1, "t": 1000, "ton": 1000, "tons": 1000}.get(it.unit.lower())
        if multiplier and not math.isclose(
            it.quantity * multiplier, kg, rel_tol=1e-14, abs_tol=1e-10
        ):
            raise ValueError(f"计重数量与净重冲突 #{it.no}")
        if draft:
            if it.unit_price is not None:
                raise ValueError("无价草稿混入单价")
        elif not it.unit_price or it.unit_price <= 0 or item_amount(basis, it, kg) <= 0:
            raise ValueError(f"单价或金额无效 #{it.no}")
    lines, summary = compute_packing_summary(items, config, review=review, preserve_net=True)
    for role in ("pi", "ci", "pl"):
        path = Path(stage) / f"{model.order.order_no}_{role}.xlsx"
        if path.is_symlink():
            raise ValueError("暂存单据路径异常")
        wb = load_workbook(path, data_only=False)
        try:
            if len(wb.sheetnames) != 1 or wb.active.sheet_state != "visible":
                raise ValueError(f"{role} 工作表结构异常")
            _check_sheet(wb.active, role, model, basis, lines, summary)
        finally:
            wb.close()
