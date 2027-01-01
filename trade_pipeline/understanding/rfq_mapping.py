"""Execute a host agent's declarative workbook mapping. No model or code execution."""

import hashlib
import json
import math
import re
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string

from ..extractors.excel_extractor import MAX_ROWS, _check_file_size
from ..models.amounts import PricingError
from .rfq_parts import parts, kg_number, require


def snapshot(path):
    source = Path(path)
    _check_file_size(source)
    data = source.read_bytes()
    return data, hashlib.sha256(data).hexdigest()


def outline(path):
    """Bound output. The caller must inspect the rest before mapping."""
    data, digest = snapshot(path)
    book = load_workbook(BytesIO(data), read_only=True, data_only=False)
    try:
        sheets = []
        for ws in book.worksheets[:20]:
            rows = []
            for row in ws.iter_rows(
                max_row=min(ws.max_row or 12, 12), max_col=min(ws.max_column or 24, 24)
            ):
                rows.append({c.coordinate: str(c.value)[:96] for c in row if c.value is not None})
            sheets.append(
                dict(
                    sheet=ws.title,
                    state=ws.sheet_state,
                    rows=ws.max_row,
                    columns=ws.max_column,
                    sample=rows,
                )
            )
        return dict(
            sha256=digest,
            sheet_count=len(book.worksheets),
            sheets=sheets,
            plan_version=2,
            operations=["columns", "parts", "kg_total", "pause"],
            notice="仅展示前 20 表、12 行、24 列的截断样本。请查看完整原表。",
        )
    finally:
        book.close()


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise PricingError("映射键重复")
    return dict(pairs)


def _column(value):
    if not isinstance(value, str) or not re.fullmatch("[A-Z]{1,3}", value):
        raise PricingError("映射必须使用 Excel 列字母")
    return column_index_from_string(value)


def _rows(block, limit):
    if not isinstance(block, dict) or "rows" not in block:
        raise PricingError("缺少行区间")
    if not isinstance(block["rows"], list) or not block["rows"]:
        raise PricingError("行区间不能为空")
    for pair in block["rows"]:
        if not isinstance(pair, list) or len(pair) != 2 or any(type(i) is not int for i in pair):
            raise PricingError("行区间使用两个整数")
        start, end = pair
        if not 1 <= start <= end <= limit:
            raise PricingError("行区间超出工作表")
        yield from range(start, end + 1)


def _text(cell):
    if cell.data_type in {"f", "e", "b"} or cell.value is None or not str(cell.value).strip():
        raise PricingError(f"{cell.coordinate} 是公式、错误或缺失，请核对原值")
    return str(cell.value).strip()


def _extract(ws, block, n):
    description = _column(block["description"])
    quantity = _column(block["quantity"])
    if max(description, quantity) > 256:
        raise PricingError("缺少指定列")
    desc = _text(ws.cell(n, description))
    raw = _text(ws.cell(n, quantity))
    if block.get("op") == "kg_total":
        raw = str(kg_number(raw))
    elif block.get("op") == "piece_text":
        m = re.fullmatch(r"([1-9][0-9]{0,14})\s+(?:pieces?|pcs)", raw, re.I)
        require(m, f"第 {n} 行缺少单独的明确件数")
        raw = m[1]
    elif quantity == description:
        match = re.fullmatch(r"(.+?)\s+(\d+)\s*(?:pcs?|pieces?|шт\.?|件)", raw, re.I)
        if not match:
            raise PricingError(f"第 {n} 行没有明确的行末件数，请核实数量、千分位和件/对")
        desc, raw = match.groups()
    elif block["unit"] == "pcs":
        scaled = re.fullmatch(r"([1-9][0-9]*)\s*万\s*[个件片只支]", raw)
        if scaled:
            raw = scaled[1] + "0000"
    if not re.fullmatch(r"\d+(?:\.\d+)?", raw):
        raise PricingError(f"第 {n} 行数量格式有歧义")
    value = float(raw)
    if not math.isfinite(value) or value <= 0:
        raise PricingError(f"第 {n} 行数量无效")
    result = dict(
        source_row=n,
        description_raw=desc.strip(),
        quantity=value,
        unit=block["unit"],
        description_cell=block["description"] + str(n),
        quantity_cell=block["quantity"] + str(n),
    )
    if "context" in block:
        result["group"] = _text(ws[block["context"]])
    return result


def execute(path, plan_file, *, expected_unit=None, expected_header=None):
    """Only a verified preview can leave this function, never an OrderModel."""
    return verified_mapping(
        path, plan_file, expected_unit=expected_unit, expected_header=expected_header
    )["preview"]


def verified_mapping(path, plan_file, *, expected_unit, expected_header):
    """Bind evidence to exactly the bytes checked, including the mapping and task."""
    from .rfq_verify import verify, check_requested_unit
    from .rfq_intent import pricing_headers

    data, digest = snapshot(path)
    if Path(plan_file).stat().st_size > 256000:
        raise PricingError("映射过大")
    raw = Path(plan_file).read_bytes()
    plan = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    if (
        not isinstance(plan, dict)
        or set(plan)
        not in ({"sha256", "sheet", "blocks"}, {"sha256", "sheet", "blocks", "version"})
        or ("version" in plan and (type(plan["version"]) is not int or plan["version"] != 2))
        or not isinstance(plan["sheet"], str)
        or plan["sha256"] != digest
    ):
        raise PricingError("映射与源文件不符，请重新生成")
    blocks = plan["blocks"]
    if (
        plan.get("version") == 2
        and isinstance(blocks, list)
        and len(blocks) == 1
        and isinstance(blocks[0], dict)
        and set(blocks[0]) == {"pause"}
    ):
        reasons = {
            "unit": "计量单位未确认",
            "missing": "缺采购数量",
            "pack": "只有包装或计价量",
            "conflict": "证据冲突或明细不全",
        }
        reason = blocks[0]["pause"]
        if isinstance(reason, str) and reason in reasons:
            raise PricingError("AI 请求复核，" + reasons[reason])
        raise PricingError("未知暂停原因")
    if not isinstance(blocks, list) or not 1 <= len(blocks) <= 500:
        raise PricingError("映射分组数量无效")
    book = load_workbook(BytesIO(data), data_only=False)
    try:
        require(plan["sheet"] in book.sheetnames, "指定的工作表不存在")
        ws = book[plan["sheet"]]
        if ws.sheet_state != "visible" or ws.max_row > MAX_ROWS or ws.max_column > 256:
            raise PricingError("请核对隐藏表或过大工作表")
        items = []
        last = 0
        failed_parts = []
        text_rows = 0
        limit = ws.max_row
        for b in blocks:
            require(isinstance(b, dict), "无效映射")
            if "op" in b:
                require(plan.get("version") == 2, "新操作必须声明 version 2")
                if b["op"] == "piece_text":
                    require(
                        len(blocks) == 1
                        and set(b) == {"op", "description", "quantity", "rows", "unit"}
                        and b["unit"] == "pcs"
                        and b["description"] != b["quantity"],
                        "无表头件数仅支持独立的品名与件数两列",
                    )
                    for n in _rows(b, limit):
                        require(n > last, "件数行重复或乱序")
                        items.append(_extract(ws, b, n))
                        last = n
                    continue
                if b["op"] == "parts":
                    require(
                        set(b) <= {"rows", "op", "column", "parts", "separator", "grouping"}
                        and type(b.get("parts")) is int
                        and 1 <= b["parts"] <= 32
                        and b.get("separator", "keep") in ("trim", "keep")
                        and b.get("grouping", "none") in ("none", "space"),
                        "片段映射参数错误",
                    )
                    col = _column(b.get("column"))
                    require(col <= ws.max_column, "片段列越界")
                    for n in _rows(b, limit):
                        require(n > last, "片段行次序或覆盖冲突")
                        text_rows += 1
                        try:
                            text = _text(ws.cell(n, col))
                            parsed = list(parts(text, n, b))
                        except PricingError as exc:
                            failed_parts.append((b["column"] + str(n), str(exc)))
                        else:
                            items.extend(parsed)
                        last = n
                    continue
                require(
                    b["op"] == "kg_total"
                    and set(b) == {"op", "quantity", "description", "unit", "header", "rows"}
                    and b["unit"] == "kgs"
                    and b["quantity"] != b["description"]
                    and isinstance(b["rows"], list)
                    and len(b["rows"]) == 1
                    and type(b["header"]) is int,
                    "公斤合计映射参数错误",
                )
                for n in _rows(b, limit):
                    require(n > last and 1 <= b["header"] < n and n < limit, "明细、表头或合计越界")
                    items.append(_extract(ws, b, n))
                    last = n
                continue
            required = {"rows", "description", "quantity", "unit"}
            if not isinstance(b, dict) or not required <= set(b) <= required | {
                "header",
                "context",
                "groups",
                "unit_column",
                "multiply",
                "schedule_total",
            }:
                raise PricingError("禁止额外字段、直接填值或可执行表达式")
            if b["unit"] not in ("pcs", "kgs", "tons", "pairs"):
                raise PricingError("未支持的数量单位")
            if "context" in b and (
                not isinstance(b["context"], str)
                or not re.fullmatch(r"[A-Z]{1,3}[1-9]\d{0,3}", b["context"])
            ):
                raise PricingError("分组来源必须是单个单元格")
            if "schedule_total" in b:
                require(
                    plan.get("version") == 2
                    and isinstance(b["schedule_total"], str)
                    and "context" in b
                    and type(b.get("header")) is int,
                    "规格表需 v2、分组及合计",
                )
            if "groups" in b:
                require(plan.get("version") == 2 and "header" in b, "分组必须指定 v2 和表头")
            if "unit_column" in b:
                require(_column(b["unit_column"]) <= ws.max_column, "单位列越界")
            if "multiply" in b:
                require(
                    isinstance(b["multiply"], list)
                    and len(b["multiply"]) == 2
                    and all(isinstance(v, str) for v in b["multiply"]),
                    "乘数映射无效",
                )
            for n in _rows(b, limit):
                if n <= last:
                    raise PricingError("明细重复或未按源表顺序排列")
                items.append(_extract(ws, b, n))
                last = n
        price_evidence = pricing_headers(ws,blocks)
    finally:
        book.close()
    if failed_parts:
        details = "，".join(f"{cell} {msg}" for cell, msg in failed_parts[:12])
        raise PricingError(
            f"单格文本 {text_rows} 行，{len(failed_parts)} 行待核对。{details}。未放行整单"
        )
    preview = check_requested_unit(
        verify(data, plan, items, expected_header=expected_header), expected_unit
    )
    return dict(
        source_sha256=digest,
        plan_sha256=hashlib.sha256(raw).hexdigest(),
        expected_unit=expected_unit,
        expected_header=expected_header,
        blocks=blocks,
        pricing_headers=price_evidence + preview.get("section_rates", []),
        preview=preview,
    )


def window(path, selection):
    """Return one bounded source window, never calculate formulas or follow links."""
    from openpyxl.utils import range_boundaries, get_column_letter

    match = re.fullmatch(
        r"([1-9][0-9]{0,3})!([A-Z]{1,3}[1-9][0-9]{0,3}:[A-Z]{1,3}[1-9][0-9]{0,3})", selection
    )
    require(match, "范围须为工作表序号和矩形，例如 1!A13:X52")
    index = int(match[1])
    left, top, right, bottom = range_boundaries(match[2])
    require(
        left <= right <= 256
        and top <= bottom <= MAX_ROWS
        and (bottom - top + 1) * (right - left + 1) <= 1000,
        "窗口超出行列边界或超过 1000 个单元格",
    )
    data, digest = snapshot(path)
    book = load_workbook(BytesIO(data), data_only=False, keep_links=False)
    try:
        require(index <= len(book.worksheets), "工作表序号不存在")
        ws = book.worksheets[index - 1]
        require(top <= ws.max_row and left <= ws.max_column, "所选区域在工作表之外")
        right, bottom = min(right, ws.max_column), min(bottom, ws.max_row)
        hidden_columns = set()
        for dim in ws.column_dimensions.values():
            if dim.hidden:
                dim.reindex()
                hidden_columns.update(
                    get_column_letter(k) for k in range(max(left, dim.min), min(right, dim.max) + 1)
                )
        hidden_rows = [k for k, d in ws.row_dimensions.items() if d.hidden and top <= k <= bottom]
        cells = {}
        formulas = []
        truncated = []
        for row in ws.iter_rows(min_col=left, max_col=right, min_row=top, max_row=bottom):
            for cell in row:
                if cell.value is None:
                    continue
                if cell.data_type == "f":
                    formulas.append(cell.coordinate)
                text = str(cell.value)
                cells[cell.coordinate] = text[:240]
                if len(text) > 240:
                    truncated.append(cell.coordinate)
        return dict(
            sha256=digest,
            sheet=ws.title,
            state=ws.sheet_state,
            rows=ws.max_row,
            columns=ws.max_column,
            window=f"{get_column_letter(left)}{top}:{get_column_letter(right)}{bottom}",
            hidden_rows=sorted(hidden_rows),
            hidden_columns=sorted(hidden_columns),
            merges=sorted(
                str(m)
                for m in ws.merged_cells.ranges
                if m.min_col <= right
                and m.max_col >= left
                and m.min_row <= bottom
                and m.max_row >= top
            ),
            cells=cells,
            formulas=formulas,
            truncated=truncated,
            notice="仅用于查看原表。公式未计算，截断文本须回看原件。",
        )
    finally:
        book.close()
