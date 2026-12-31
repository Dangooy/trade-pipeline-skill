"""Read-only DIN Excel extraction. A plan selects evidence, never supplies line values."""

import argparse
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import re
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string

from .shipment_review import _unique, review


def _clean(text):
    return str(text or "").upper().strip().translate(str.maketrans("МХ×,", "MXX."))


def _number(value):
    return format(Decimal(value).normalize(), "f")


def _identity(text, standard, form):
    codes = re.findall(r"\bDIN\s*(\d+[A-Z]?)\b", text)
    forms = re.findall(r"\b(?:FORM|FROM)\s*([RV])\b", text)
    if (
        len(codes) > 1
        or len(forms) > 1
        or (codes and standard and codes[0] != standard)
        or (forms and form and forms[0] != form)
    ):
        raise ValueError("规格和分组冲突")
    code = codes[0] if codes else standard
    variant = forms[0] if forms else form
    if not code or (code == "440") != bool(variant):
        raise ValueError("缺少标准号或型式不明确")
    dims = re.findall(r"\bM\s*(\d+(?:\.\d+)?)(?:\s*X\s*(\d+(?:\.\d+)?))?", text)
    if len(dims) > 1:
        raise ValueError("多个公称尺寸")
    if code == "440":
        holes = re.findall(r"\bD\s*(\d+(?:\.\d+)?)", text)
        if len(holes) != 1 or (variant == "V" and not dims):
            raise ValueError("孔径或公称尺寸不明确")
        dimension = "D" + _number(holes[0])
        if dims:
            dimension += "(M" + _number(dims[0][0]) + ")"
    else:
        if not dims:
            raise ValueError("缺少公称尺寸")
        size, pitch = dims[0]
        dimension = "M" + _number(size) + ("X" + _number(pitch) if pitch else "")
    return code + variant + " " + dimension


def _read(root, role, plan, meta):
    rfq = role == "rfq"
    file = (root / plan["file"]).resolve()
    if not file.is_relative_to(root.resolve()):
        raise ValueError("源文件越出核对目录")
    raw = file.read_bytes()
    digest = sha256(raw).hexdigest()
    if plan["sha256"] != digest:
        raise ValueError("源文件版本不一致")
    first, last = plan["first"], plan["last"]
    cols = {k: v.upper() for k, v in plan["cols"].items()}
    required = {"desc", "qty", "kg"}
    if role in ("pi", "ci"):
        required.update(("price", "amount"))
    if set(cols) != required or any(not re.fullmatch("[A-Z]{1,3}", c) for c in cols.values()):
        raise ValueError("列映射不完整")
    if len(set(cols.values())) != len(cols) - int(meta["unit"] == "kg") or (
        cols["kg"] == cols["qty"]
    ) != (meta["unit"] == "kg"):
        raise ValueError("列重复或计重数量列冲突")
    wb = load_workbook(BytesIO(raw), data_only=False, keep_links=False)
    data = load_workbook(BytesIO(raw), data_only=True, keep_links=False)
    try:
        ws = wb[plan["sheet"]]
        values = data[ws.title]
        if any(column_index_from_string(c) > ws.max_column for c in cols.values()):
            raise ValueError("映射列越出工作表")
        if ws.sheet_state != "visible" or not 1 <= first <= last <= ws.max_row:
            raise ValueError("范围错误或工作表隐藏")
        for dim in ws.column_dimensions.values():
            if dim.hidden and any(
                dim.min <= column_index_from_string(c) <= dim.max for c in cols.values()
            ):
                raise ValueError("映射列被隐藏")
        lines = []
        pending = []
        cached = []
        notes = []
        standard = form = heading = ""

        def read(key, r):
            addr = f"{cols[key]}{r}"
            src = ws[addr]
            val = values[addr].value
            if src.data_type == "f":
                if val is None:
                    raise ValueError(f"{addr} 缺公式缓存")
                cached.append(addr)
            if values[addr].data_type == "e":
                raise ValueError(f"{addr} 单元格错误")
            if key != "desc" and val is not None:
                if type(val) not in (float, int) or not math.isfinite(val):
                    raise ValueError(f"{addr} 不是有效数字")
                if key == "amount" and abs(val - round(val, 7)) <= 2 * math.ulp(val):
                    return round(val, 7)
                if key in ("price", "amount"):
                    return val
                rounded = round(val, 6)
                if not math.isclose(rounded, val, rel_tol=1e-14, abs_tol=1e-12):
                    raise ValueError(f"{addr} 精度超出支持范围")
                val = rounded
            return val

        for r in range(first, last + 1):
            if ws.row_dimensions[r].hidden:
                raise ValueError(f"{role} 隐藏行 {r}")
            if not rfq and r == last:
                if not any(_clean(c.value).rstrip(":") == "TOTAL" for c in values[r]):
                    raise ValueError("末行不是合计")
                break
            row = {k: read(k, r) for k in cols}
            ref = f"{file.name}#{digest[:12]}!{ws.title}!{cols['desc']}{r}"
            desc = row.pop("desc")
            text = _clean(desc)
            if not text and all(v is None for v in row.values()):
                continue
            if not any(row.values()) and text:
                code = re.findall(r"\bDIN\s*(\d+[A-Z]?)\b", text)
                variant = re.fullmatch(r"(FORM|FROM)\s*([RV])", text)
                if len(code) == 1 and not re.search(r"\b[MD]\s*\d", text):
                    standard, form, heading = code[0], "", text
                    continue
                if variant and standard == "440":
                    form = variant[2]
                    if variant[1] == "FROM":
                        notes.append(f"{ref} FROM 按 FORM 候选解读，需确认")
                    continue
                if text == "FINE" and standard:
                    continue
            try:
                key = _identity(text, standard, form)
            except ValueError as e:
                raise ValueError(f"{ref} {e}") from e
            item = dict(ref=ref, sku=key, description=desc, group=heading, **row)
            if rfq and row["qty"] is None and row["kg"] is None:
                pending.append(item)
                continue
            if any(v is None or v <= 0 for v in row.values()) or (
                meta["unit"] == "pcs" and not float(row["qty"]).is_integer()
            ):
                raise ValueError(f"{ref} 数量、净重或金额缺失或无效")
            if role in ("pi", "ci"):
                item["basis"] = plan["basis"]
            lines.append(item)
        if not lines or (role != "pl" and len({x["sku"] for x in lines}) != len(lines)):
            raise ValueError(f"{role} 无明细或规格键重复，检查材质、硬度和订单行号")
        doc = dict(
            **meta, lines=lines, pending=pending, notes=notes, formula_cache=cached, sha256=digest
        )
        if not rfq:
            for name in ("qty", "kg"):
                doc[name] = read(name, last)
                if name == "qty" and doc[name] is None and plan.get("derive_qty") is True:
                    doc[name] = sum(v[name] for v in lines)
                    notes.append("数量合计由明细派生")
            if role != "pl":
                doc["total"] = read("amount", last)
        return doc
    finally:
        wb.close()
        data.close()


def run_plan(root, plan):
    meta = {k: plan[k] for k in ("order", "unit", "currency")}
    if meta["unit"] not in ("kg", "pcs"):
        raise ValueError("只支持 kg 或 pcs")
    roles = set(plan) - set(meta)
    if roles == {"rfq"}:
        return dict(review_only=True, rfq=_read(root, "rfq", plan["rfq"], meta))
    if roles != {"pi", "ci", "pl"}:
        raise ValueError("询价预览与三单复核必须分开执行")
    records = {k: _read(root, k, plan[k], meta) for k in ("pi", "ci", "pl")}
    if len({d["sha256"] for d in records.values()}) != 3:
        raise ValueError("请分别提供三个来源文件")
    return dict(**review(dict(**meta, **records)), records=records)


def main():
    parser = argparse.ArgumentParser(description="只读提取 DIN 询价或核对历史三单")
    parser.add_argument("plan", type=Path)
    args = parser.parse_args()
    try:
        result = run_plan(
            args.plan.parent,
            json.loads(args.plan.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique),
        )
    except (ValueError, TypeError, OSError, KeyError, AttributeError, BadZipFile) as e:
        parser.error(str(e))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(bool(result.get("issues") or result.get("rfq", {}).get("pending")))


if __name__ == "__main__":
    raise SystemExit(main())
