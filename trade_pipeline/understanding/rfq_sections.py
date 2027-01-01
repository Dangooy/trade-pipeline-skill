"""Validate compound headers against the entire section, without trusting model labels."""

import re
from decimal import Decimal, InvalidOperation
from .rfq_parts import require
from ..models.amounts import PricingError


def normalized(value):
    return " ".join(value.upper().split())


def _rows(b):
    return [i for a, z in b["rows"] for i in range(a, z + 1)]


def _standard(value, expected, cell):
    require(
        re.findall(r"\bDIN\s*(\d+)(?![\w-])", value) == [expected], f"{cell} 标准号与父标题冲突"
    )


def sections(ws, blocks, read):
    """Return verified row metadata, ignored notes and price evidence, or defer."""
    if not blocks or any("op" in b or "schedule_total" in b for b in blocks):
        return {}, set(), []
    b0 = blocks[0]
    h = b0.get("header")
    d = b0["description"]
    q = b0["quantity"]
    if type(h) is not int or not 1 <= h <= ws.max_row or b0.get("unit") != "pcs":
        return {}, set(), []

    def val(ref):
        return normalized(read(ws, ref))

    def cells(n):
        return {c.column_letter: val(c.coordinate) for c in ws[n] if c.value is not None}

    first = _rows(b0)[0] - 1
    if first <= h:
        return {}, set(), []
    label = normalized(str(ws[f"{d}{first}"].value))
    diameter = r"D\s*(\d+(?:[.,]\d+)?)\s*[XХ×]"
    pins = bool(re.fullmatch(diameter, label))
    mixed = any(
        re.fullmatch(r"FOB PRICE\s*/\s*1000 PCS", normalized(str(c.value))) for c in ws[first]
    )
    if not pins and not mixed:
        return {}, set(), []
    require(pins != mixed, "分组类型冲突")
    require(
        all(
            b.get("header") == h
            and b.get("unit") == "pcs"
            and b["quantity"] == q
            and b["description"] == d
            for b in blocks
        ),
        "分组列不一致",
    )
    titles = cells(h)
    require(
        titles.get(d) == "ITEM"
        and re.fullmatch(r"(?:QTY|QTT|QUANTITY),? PCS\.?", titles.get(q, "")),
        "父表头待核对",
    )
    markers = {}
    notes = set()
    rates = []
    covered = set()
    parent = standard = None
    standards, kinds = [], set()
    if mixed:

        def col(title):
            found = [k for k, v in titles.items() if v == title]
            require(len(found) == 1, f"缺失或重复表头 {title}")
            return found[0]

        weight, total, kind = map(col, ("WEIGHT, KGS", "QTT, KGS", "KIND OF NUT"))
    for b in blocks:
        rows = _rows(b)
        g = rows[0] - 1
        labels = b.get("groups")
        require(
            b.get("context") == f"{d}{g}" and rows == list(range(g + 1, rows[-1] + 1)),
            "分组上下文或明细不连续",
        )
        title = val(f"{d}{g}")
        if pins:
            m = re.fullmatch(diameter, title)
            require(m and cells(g) == {d: title}, "直径标题含其他数据")
            size = Decimal(m[1].replace(",", "."))
            require(size > 0, "直径异常")
            if g - 1 > h and (parent is None or g - 1 not in covered):
                parent = g - 1
                head = val(f"{d}{parent}")
                match = re.fullmatch(r"DIN (\d{2,6}) ШПЛИНТЫ РАЗВОДНЫЕ", head)
                require(match and cells(parent) == {d: head}, "缺少开口销父标准")
                standard = match[1]
                require(labels == [parent, g], "分组缺少父标题")
            else:
                require(parent and labels == [g], "分组直径覆盖不全")
        else:
            require(labels == [g], "复合表头须逐组核对")
            line = cells(g)
            for colname in list(line):
                if titles.get(colname) == "CODE":
                    require(re.fullmatch(r"[\w.-]+", line.pop(colname)), "组标题编码异常")
            if g == first:
                rate = [k for k, v in line.items() if re.fullmatch(r"FOB PRICE\s*/\s*1000 PCS", v)]
                amount = [k for k, v in line.items() if v == "SUMM, CNY"]
                require(
                    len(rate) == len(amount) == 1 and len(line) == 3 and q not in line,
                    "二级计价表头不完整或夹带数量",
                )
                rates.append(
                    dict(
                        cell=rate[0] + str(g),
                        amount_cell=amount[0] + str(g),
                        header=line[rate[0]],
                        currencies=["CNY"],
                        modes=["MPCS"],
                    )
                )
            else:
                require(line == {d: title}, "分组中有额外内容")
            match = re.fullmatch(r"DIN (\d{3,6})", title)
            if match:
                standard = match[1]
                standards.append(standard)
                parent = g
            else:
                require(parent and title == "FINE", "缺少父标准或螺距分组")
        for n in labels:
            ref = f"{d}{n}"
            require(n not in markers, "分组重复")
            markers[n] = dict(
                cell=ref,
                label=read(ws, ref),
                first_detail=g + 1,
                last_detail=rows[-1],
                parent=f"{d}{parent}",
            )
        for n in rows:
            ref = f"{d}{n}"
            text = val(ref)
            _standard(text, standard, ref)
            if pins:
                match = re.match(r"ШПЛИНТ (\d+(?:[.,]\d+)?)\s*[ХX×]\s*\d+", text)
                require(
                    match and Decimal(match[1].replace(",", ".")) == size, f"{ref} 直径与分组冲突"
                )
            else:
                require(re.fullmatch("[1-9]", val(kind + str(n))), "螺母类型未确认")
                kinds.add(val(kind + str(n)))
                if title == "FINE":
                    require(
                        re.search(r"\b[MМ]\s*\d+\s*[XХ×]\s*\d+(?:[.,]\d+)?", text),
                        f"{ref} 缺少细牙螺距",
                    )
                try:
                    refs = [c + str(n) for c in (weight, q, total)]
                    require(all(ws[c].data_type == "n" for c in refs), f"{ref} 件重待核对")
                    per, qty, kg = [Decimal(val(c)) for c in refs]
                    require(
                        per > 0 and kg > 0 and abs(per * qty - kg) <= Decimal("1e-12"),
                        f"{ref} 件重冲突",
                    )
                except InvalidOperation as exc:
                    raise PricingError(f"{ref} 件重格式异常") from exc
        covered.update(rows)
    require(
        set(range(min(markers), max(covered) + 1)) == covered | markers.keys(), "分组间存在未核对行"
    )
    if mixed:
        notes = _extra_rows(
            cells, h, first, max(covered), ws.max_row, covered, markers, standards, kinds, q, total
        )
    return markers, notes, rates


def _extra_rows(cells, h, first, last, end, covered, markers, standards, kinds, q, total):
    """Check quotation furniture separately from products. Unknown rows remain unclassified."""
    notes = set()
    pending = False
    legend = set()
    for n in range(h + 1, end + 1):
        if n in covered or n in markers:
            continue
        line = cells(n)
        if not line:
            continue
        if q in line or total in line:
            raise PricingError(f"第 {n} 行可能有漏量")
        cols = "".join(line)
        values = list(line.values())
        if pending:
            require(
                cols == "B"
                and re.fullmatch(r"KIND [1-9]", values[0])
                and values[0][-1] not in legend,
                "图例缺少类别或重复",
            )
            legend.add(values[0][-1])
            pending = False
        elif set(values) == {"NOTE"}:
            pass
        elif (
            n < first
            and cols == "BD"
            and (
                values == ["COMPANY INFORMATION", "CUSTOMER INFORMATION"]
                or all(
                    re.fullmatch(r"(?:COMPANY NAME|CUSTOMER NAME|CONTACT): .+", v) for v in values
                )
            )
        ):
            pass
        elif (
            n < first
            and cols == "BI"
            and values[0] == "QUOTATION"
            and re.fullmatch(r"QUOTE DATE: *[0-9./-]+ QUOTE NO\.: *[A-Z0-9./-]+", values[1])
        ):
            pass
        elif (
            n > last
            and cols == "BC"
            and values[0]
            in {
                "PRODUCT & PALLET SPECIFICATIONS:",
                "PACKAGING SPECIFICATIONS:",
                "PRICE INCLUSIONS:",
                "FOB PORT：",
            }
            and re.search(r"[A-Z]", values[1])
        ):
            pass
        elif n > last and cols in ("C", "CD") and values == standards:
            pending = True
        else:
            continue
        require(
            not any(
                re.search(
                    r"(?:DIN|ISO|ГОСТ)\s*\d|QTY|QTT|QUANTITY|\d\s*(?:PCS?|PIECES?|ШТ|件)|采购量|订购",
                    v,
                )
                for v in values
            ),
            f"第 {n} 行备注疑似明细",
        )
        notes.add(n)
    require(not pending and (not legend or legend == kinds), "图例与明细不一致")
    return notes
