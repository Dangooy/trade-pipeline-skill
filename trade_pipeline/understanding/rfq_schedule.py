"""Verify DIN size schedules with technical limits and explicitly blank quantities.

The map selects source rows. Reconstruct the set of populated sizes independently
and require exact column totals. Never treat blank quantities as zero.
"""

from decimal import Decimal
import re

from .rfq_parts import require


def _number(text, ref):
    require(re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,8})?", text), f"{ref} 数字含义待确认")
    n = Decimal(text)
    require(n > 0, f"{ref} 需正数")
    return n


def _technical(ws, row, read, start, fields):
    for cell in ws[row][start:]:
        if cell.value is None:
            continue
        text = read(ws, cell.coordinate)
        if text == "-":
            continue
        require(
            cell.column in fields and re.fullmatch(r"(?:\+/-|±)?\s*\d+(?:[.,]\d+)?", text),
            f"{cell.coordinate} 不是已标注的尺寸或公差",
        )


def _note(text):
    # Only material, salt-spray duration and package ratios. Keep the literal note.
    if not re.search(r"salt spray|bulk packing", text, re.I):
        return False
    rest = re.sub(r"\b\d+(?:\.\d+)? *(?:hours?\b|kg/ctn\b|ctn/plt\b)", "", text, flags=re.I)
    return re.fullmatch(
        r"(?:[ (),+]|carbon|steel|zinc|plated|washers?|salt|spray|test|with|no|red|rust|bulk|packing)+",
        rest,
        re.I,
    )


def verify_schedule(ws, blocks, items, read):
    b = blocks[0]
    require(ws.max_column >= 5, "规格表表头不完整")
    h, unit = b["header"], b["unit"]
    weight = unit == "kgs"
    q = "C" if weight else "D"
    required = {"header", "unit", "description", "quantity", "rows", "context", "schedule_total"}
    if weight:
        required.add("unit_column")
    for block in blocks:
        require(
            set(block) == required
            and all(block[k] == b[k] for k in required - {"rows", "context"})
            and block["description"] == "A"
            and block["quantity"] == q
            and unit in ("kgs", "tons")
            and (not weight or block["unit_column"] == "B"),
            "规格表布局或各块依据不一致",
        )
    require(re.fullmatch(q + r"[1-9]\d{0,3}", b["schedule_total"]), "合计坐标无效")
    end = int(b["schedule_total"][1:])
    require(h < end <= ws.max_row, "合计行越界")
    require(
        not any(d.hidden for d in ws.row_dimensions.values())
        and not any(d.hidden for d in ws.column_dimensions.values()),
        "规格表含隐藏内容",
    )
    names = [str(c.value or "").casefold().strip() for c in ws[h]]
    require(
        names[0] in ("size", "item / size")
        and (names[1] == "unit" if weight else names[1:3] == ["cartons", "pallets"]),
        "规格、单位或包装表头不匹配",
    )
    require(
        all(not t for t in names[5:])
        and all(
            not name
            or re.fullmatch(r"(?:цена|итого) [a-z]{3}(?:/кг)?|fob price for 1ton in [a-z]{3}", name)
            for name in names[3 if weight else 4 : 5]
        ),
        "额外表头待核对",
    )
    require(
        all(c.data_type not in ("f", "e", "b") for row in ws for c in row if c.value is not None),
        "规格表公式、错误或布尔值须另行确认",
    )
    labels = {}
    filled = {}
    blanks = []
    notes = []
    totals = {q: Decimal(0)} if weight else {k: Decimal(0) for k in "BCD"}
    current = None
    dims = set()
    for n, cells in enumerate(ws.iter_rows(), 1):
        raw = [c for c in cells if c.value is not None]
        if not raw or n == h:
            continue
        require(n <= end, f"第 {n} 行在合计之后仍有内容")
        label = str(cells[0].value or "").strip()
        if n == end:
            if weight and names[4] == "итого cny" and ws[f"E{end}"].value is not None:
                require(
                    all(
                        ws[f"E{i}"].value is None
                        or (ws[f"E{i}"].data_type == "n" and ws[f"E{i}"].value == 0)
                        for i in range(h + 1, end + 1)
                    ),
                    "金额列含非零或非数值，须核对",
                )
                raw = [c for c in raw if c.column_letter != "E"]
                notes.append(dict(cell=f"E{end}", text="zero amount marker"))
            require(
                (
                    re.fullmatch(r"TOTAL:?|合计", label, re.I)
                    or (not weight and cells[0].value is None)
                )
                and all(c.column_letter in {"A", *totals} for c in raw),
                "合计行存在额外数据",
            )
            for col, value in totals.items():
                ref = col + str(n)
                require(_number(read(ws, ref), ref) == value, f"{ref} 合计与已填明细不符")
            continue
        if n < h:
            require(len(raw) == 1 and _note(label), f"第 {n} 行表前信息待核对")
            notes.append(dict(cell=raw[0].coordinate, text=label))
            continue
        if not weight:
            for c in cells[5:]:
                if c.value is not None:
                    note = read(ws, c.coordinate)
                    require(_note(note), f"{c.coordinate} 额外备注待核对")
                    notes.append(dict(cell=c.coordinate, text=note))
        group = re.fullmatch(r"DIN\s*(\d{3,6})([AB]?)\s*(?:ZP|ZINC PLATED)?", label, re.I)
        if group:
            require(all(c.value is None for c in cells[1:5]), f"第 {n} 行分组含数值")
            current = "A" + str(n)
            labels[current] = dict(cell=current, label=label, standard="DIN " + group[1])
            dims = set()
            if weight:
                for c in cells[5:]:
                    if c.value is not None:
                        text = read(ws, c.coordinate)
                        require(
                            re.fullmatch(r"d[12]|b|h|s", text, re.I) or text == "DIN " + group[1],
                            f"{c.coordinate} 尺寸表头待核对",
                        )
            continue
        if weight and not label:
            require(all(c.value is None for c in cells[:5]), f"第 {n} 行缺规格")
            if current == "A" + str(n - 1):
                for c in raw:
                    require(
                        read(ws, c.coordinate).lower() in ("min", "max", "size", "size tolerance"),
                        f"{c.coordinate} 尺寸界限待核对",
                    )
                    dims.add(c.column)
            else:
                require(all(c.value == "-" for c in raw), f"第 {n} 行有未解释数据")
            continue
        require(
            current and re.fullmatch(r"[MМ]\s*\d+(?:[.,]\d+)?", label, re.I), f"A{n} 规格或分组缺失"
        )
        if weight:
            require(read(ws, "B" + str(n)).lower() in ("kg", "kgs", "кг"), f"B{n} 单位不符")
            require(
                cells[3].value is None and cells[4].value in (None, 0), f"第 {n} 行已有计价数据"
            )
            _technical(ws, n, read, 5, dims)
        else:
            require(cells[4].value is None, f"E{n} 已有计价数据")
        ref = q + str(n)
        if ws[ref].value is None:
            require(weight or all(c.value is None for c in cells[1:3]), f"{ref} 缺量但有包装")
            blanks.append(
                dict(
                    source_row=n,
                    quantity_cell=ref,
                    description_raw=label,
                    group=labels[current]["label"],
                )
            )
            continue
        for col in totals:
            addr = col + str(n)
            value = _number(read(ws, addr), addr)
            require(col == q or value == int(value), f"{addr} 包装量不是整数")
            totals[col] += value
        filled[n] = current
        labels[current].setdefault("first_detail", n)
    require(
        ws[b["schedule_total"]].value is not None
        and list(filled) == [i["source_row"] for i in items],
        "已填规格与映射不一致或合计缺失",
    )
    require(all("first_detail" in v for v in labels.values()), "存在整组缺量")
    for block in blocks:
        for a, z in block["rows"]:
            require(
                all(filled[n] == block["context"] for n in range(a, z + 1)),
                "规格跨组或分组坐标不符",
            )
    for i in items:
        i.update(size=i["description_raw"], standard=labels[filled[i["source_row"]]]["standard"])
    return dict(
        blank_quantities=blanks,
        schedule_notes=notes,
        group_evidence=list(labels.values()),
        verified_weight_totals=[end],
        filled_total=str(totals[q]),
        schedule_total=b["schedule_total"],
    )
