"""V2 plan operators. Only coordinates and finite choices cross the agent boundary."""

from decimal import Decimal
import re

from ..models.amounts import PricingError


def require(ok, why):
    if not ok:
        raise PricingError(why)


def validate_spans(length, spans):
    """Half-open Unicode offsets must partition the whole source cell in order."""
    point = 0
    for start, end in spans:
        if (
            type(start) is not int
            or type(end) is not int
            or start != point
            or end <= start
            or end > length
        ):
            return False
        point = end
    return point > 0 and point == length


def parts(text, n, b):
    """The model predicts item count. Python anchors ends to explicit unit tokens."""
    matches = list(re.finditer(r"(?<=\d)\s*(?:pcs?|pieces?|шт|件)(?!\w)", text, re.I))
    require(len(matches) == b["parts"], f"第 {n} 行商品数或单位冲突")
    pos = 0
    address = b["column"] + str(n)
    for serial, match in enumerate(matches, 1):
        prefix = text[pos : match.start()]
        m = re.search(r"[0-9]+$", prefix)
        require(m, f"{address} 缺件数")
        left = m.start()
        if b.get("grouping") == "space" and len(m[0]) == 3:
            group = re.search(r"(?<![^\s–—-])[1-9][0-9]{0,2}[ \u00a0]$", prefix[:left])
            if group:
                left = group.start()
        require(
            not re.search(r"(?:^|\s)(?:DIN|ISO|ГОСТ|GOST|M)\s*$", prefix[:left], re.I),
            f"{address} 件数可能包含规格号",
        )
        require(left and prefix[left - 1] in " \t\n\u00a0-–—", f"{address} 数字边界不明确")
        desc = prefix[:left].lstrip(" .;,，；\n\t\u00a0").strip()
        if b.get("separator") == "trim":
            desc = desc.rstrip("-—–").strip()
        digits = "".join(prefix[left:].split())
        require(0 < len(digits) <= 15 and digits[0] != "0", f"{address} 件数精度异常")
        end = match.end() if serial < len(matches) else len(text)
        yield dict(
            source_row=n,
            source_fragment=text[pos : pos + left],
            description_raw=desc,
            quantity=int(digits),
            unit="pcs",
            description_cell=address,
            quantity_cell=address,
            span=[pos, end],
            quantity_span=[pos + left, pos + len(prefix)],
            part=serial,
        )
        pos = end


def check_parts(text, n, b, items):
    """Independently parse each claimed slice, including all text between slices."""
    ref = b["column"] + str(n)
    require(
        len(items) == b["parts"] and validate_spans(len(text), [i["span"] for i in items]),
        f"{ref} 片段漏读或重叠",
    )
    for idx, item in enumerate(items, 1):
        start, end = item["span"]
        a, z = item["quantity_span"]
        require(
            start < a < z < end
            and item["source_fragment"] == text[start:a]
            and item["part"] == idx
            and item["source_row"] == n
            and item["quantity_cell"] == item["description_cell"] == ref
            and item["unit"] == "pcs",
            f"{ref} 来源冲突",
        )
        label = text[start:a].lstrip(" .;,，；\n\t\u00a0")
        require(
            label
            and label[-1] in " \t\n\u00a0-–—"
            and re.search(r"[^\W\d_]", label)
            and not re.search(
                r"\b(?:moq|minimum|per box|pack(?:et|age)?|pairs?|kgs?|tons?|price)\b|每箱|起订|单价|公斤|千件|包装|\d\s*(?:pieces?|pcs?|шт|件|对|吨)|\d[.,]\d{3}\s*$",
                label,
                re.I,
            ),
            f"{ref} 可能混入其他数量或计价信息",
        )
        # A hyphen attached to a part number can introduce a numeric suffix.
        # Never annex it as the thousands group just because a mapping says so.
        require(
            not (re.search(r"\s", text[a:z]) and re.search(r"\w[-–—]$", label)),
            f"{ref} 型号后缀和千位分组边界冲突",
        )
        raw = text[a:z]
        require(
            re.fullmatch(r"[1-9][0-9]{0,14}", raw)
            or (
                b.get("grouping") == "space"
                and re.fullmatch(r"[1-9][0-9]{0,2}[ \u00a0][0-9]{3}", raw)
            ),
            f"{ref} 分组不明",
        )
        require(
            not (len(raw) == 3 and re.search(r"(?:^|\s)\d{1,3}\s+$", label)), f"{ref} 可能拆开千位"
        )
        label = label.rstrip()
        if b.get("separator") == "trim":
            label = label.rstrip("—–-").rstrip()
        require(
            label == item["description_raw"]
            and re.fullmatch(r"\s*(?:pc|pcs|piece|pieces|шт|件)[.;,，；\s]*", text[z:end], re.I)
            and int(re.sub(r"\s", "", raw)) == item["quantity"],
            f"{ref} 片段内容或件数不一致",
        )


def kg_number(raw):
    require(
        re.fullmatch(r"(?:[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+)\s*kg", raw, re.I),
        "仅支持明确的整数 kg 及三位逗号分组",
    )
    digits = raw[:-2].strip().replace(",", "")
    require(len(digits) <= 15, "公斤数量超出精度")
    return int(digits)


def check_weight(ws, b, items, read):
    """Reject if the total also balances when commas are decimal separators."""
    lo, hi = b["rows"][0]
    col = b["quantity"]
    title = read(ws, col + str(b["header"]))
    require(
        re.fullmatch(
            r"(?:需求重量|采购重量|订购重量|order weight|quantity|qty)\s*[（(]?kg[）)]?",
            title,
            re.I,
        ),
        "重量列不是明确的需求公斤数",
    )
    require(
        any(
            str(c.value).strip().casefold() in ("合计", "总计", "total")
            and read(ws, c.coordinate).casefold() in ("合计", "总计", "total")
            for c in ws[hi + 1]
            if c.value is not None
        ),
        "缺少紧邻明细的合计标签",
    )
    exact = Decimal(0)
    alt = Decimal(0)
    for row in range(lo, hi + 2):
        q, d = col + str(row), b["description"] + str(row)
        raw = read(ws, q)
        require(raw.lower().endswith("kg"), f"{q} 公斤单位缺失")
        num = raw[:-2].strip()
        chunks = num.split(",")
        require(
            all(re.fullmatch(r"[0-9]+", v) for v in chunks)
            and not num.startswith("0")
            and (
                len(chunks) == 1 or (len(chunks[0]) <= 3 and all(len(x) == 3 for x in chunks[1:]))
            ),
            f"{q} 数字分组不明确",
        )
        qty = Decimal("".join(chunks))
        other = Decimal(num.replace(",", ".")) if len(chunks) <= 2 else None
        if row == hi + 1:
            require(
                exact == qty and (alt is None or other is None or "," not in num or alt != other),
                "公斤合计不符或小数点仍有歧义",
            )
            return row
        item = items[row - lo]
        desc = read(ws, d)
        require(
            item["description_raw"] == desc
            and re.search(r"[^\W\d_]", desc)
            and item["quantity"] == qty
            and item["unit"] == "kgs"
            and item["source_row"] == row
            and item["quantity_cell"] == q
            and item["description_cell"] == d,
            f"{q} 公斤或商品来源不符",
        )
        exact += qty
        alt = alt + other if alt is not None and other is not None else None


def group_evidence(ws, block, read):
    """Check that a proposed section label has no amount and introduces detail rows."""
    if "groups" not in block:
        return {}
    labels = block["groups"]
    require(
        isinstance(labels, list)
        and 0 < len(labels) <= 256
        and all(type(v) is int for v in labels)
        and labels == sorted(set(labels)),
        "分组行格式或次序错误",
    )
    h = block["header"]
    desc, qty = block["description"], block["quantity"]
    require(
        desc != qty and type(h) is int and h < labels[0] and labels[-1] < ws.max_row,
        "分组行超出明细范围",
    )
    lines = {n for lo, hi in block["rows"] for n in range(lo, hi + 1)}
    require(not lines.intersection(labels), "分组与明细重叠")
    result = {}
    next_line = None
    unresolved = []
    for n in reversed(labels):
        if n + 1 in lines:
            next_line = n + 1
        else:
            require(n + 1 in result, "组标题后须直接接明细或下一级组标题")
        label = read(ws, desc + str(n))
        first = read(ws, desc + str(next_line))
        for cell in ws[n]:
            if cell.value is None or cell.column_letter == desc:
                continue
            col = cell.column_letter
            require(
                col != qty
                and read(ws, col + str(h)).casefold() in {"code", "item code", "物料号", "货号"}
                and re.fullmatch(r"(?:[\w.-]+|\[[\w.-]+\])", read(ws, cell.coordinate)),
                f"第 {n} 行含非编码数据，不得作为组标题",
            )
        normalized = " ".join(label.upper().replace("М", "M").split())
        sample = " ".join(first.upper().replace("М", "M").split())
        match = re.fullmatch(
            r"(?:(?:DIN|ISO|ГОСТ) )?(\d{3,6}(?:-\d+)?)(?: \d{1,2}[,.]\d)?", normalized
        )
        size = re.fullmatch(r"M ?(\d{1,3})", normalized)
        if match:
            prefix = (
                normalized.split()[0]
                if normalized.split()[0] in ("DIN", "ISO", "ГОСТ")
                else "(?:DIN|ISO|ГОСТ)"
            )
            if not re.search(prefix + r"\s*" + re.escape(match[1]) + r"(?![\d-])", sample):
                unresolved.append((desc + str(n), "标准号无明细佐证"))
            # A match on the first detail cannot authorize a conflicting later row.
            for detail in sorted(lines):
                row_text = read(ws, desc + str(detail)).upper()
                codes = re.findall(r"\b(DIN|ISO|ГОСТ)\s*(\d+(?:-\d+)?)\b", row_text)
                require(
                    all(
                        re.fullmatch(prefix, family) and code == match[1] for family, code in codes
                    ),
                    f"第 {detail} 行标准号与分组冲突，请核对原件",
                )
        elif size:
            require(re.search(r"M ?" + size[1] + r"(?![\d.,])", sample), f"第 {n} 行尺寸无明细佐证")
        elif (
            (form := re.fullmatch(r"FORM ([A-Z])", normalized))
            or (std := re.fullmatch(r"DIN (\d{3,6}) (?:ШАЙБА|WASHER|NUT|ГАЙКА)", normalized))
            or (
                hv_label := re.fullmatch(
                    r"(?:СТАЛЬ\. С ПОКРЫТИЕМ |STEEL )?(\d{2,4}) HV", " ".join(label.upper().split())
                )
            )
        ):
            require(labels[-1] + 1 == min(lines) and len(labels) <= 2, "特性分组须单独分块")
            if form:
                pattern = rf"\bFORM +{form[1]}\b"
            elif std:
                pattern = rf"\bDIN *{std[1]}(?![\d-])"
            else:
                pattern = rf"(?<![\d.,]){hv_label[1]} *HV\b"
            for detail in sorted(lines):
                value = read(ws, desc + str(detail))
                require(re.search(pattern, value, re.I), f"第 {detail} 行特性与分组不符")
        elif normalized == "FINE" or (
            hardness := re.fullmatch(r"(DIN|ISO) (\d{3,6}) (\d{2,4}) ?HV", normalized)
        ):
            # Accept a literal label only. Do not infer a pitch or a hardness.
            require(len(labels) == 1 and min(lines) == n + 1, "请将特性分组分块核对")
            for detail in sorted(lines):
                text = " ".join(read(ws, desc + str(detail)).upper().replace("М", "M").split())
                if normalized == "FINE":
                    require(
                        re.search(r"\bM ?[1-9]\d{0,2} *[XХ×] *\d+(?:[,.]\d+)?(?![\d.,])", text),
                        f"第 {detail} 行缺少显式螺距，无法确认 FINE 分组",
                    )
                else:
                    standard, number, hv = hardness.groups()
                    require(
                        re.search(rf"\b{standard} *{number}(?![\d-])", text)
                        and re.search(rf"(?<![\d.,]){hv} *HV\b", text),
                        f"第 {detail} 行标准或硬度与分组不符",
                    )
        elif normalized.startswith("GR "):
            grade = normalized[3:]
            require(
                re.fullmatch(r"\d{1,2}", grade)
                and re.search(r"(?<![\w.,])" + grade + r"(?![\w.,])", sample),
                f"第 {n} 行等级待核对",
            )
        else:
            unresolved.append((desc + str(n), "无法确认是组标题"))
        result[n] = dict(cell=desc + str(n), label=label, first_detail=next_line)
    if unresolved:
        summary = "，".join(f"{cell} {reason}" for cell, reason in reversed(unresolved))
        raise PricingError(f"分组待核对，{summary}。未放行整单")
    return result
