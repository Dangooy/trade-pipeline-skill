"""Read-only proposal from a single workbook. No answers, customer IDs or filename rules."""

import re
from io import BytesIO
from zipfile import ZipFile
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter as col
from trade_pipeline.understanding.rfq_mapping import snapshot


def norm(x):
    return " ".join(str("" if x is None else x).lower().strip().split()).rstrip(".")


def propose(source):
    raw, digest = snapshot(source)
    with ZipFile(BytesIO(raw)) as z:
        if len(z.infolist()) > 5000 or sum(x.file_size for x in z.infolist()) > 100 * 1024**2:
            raise ValueError("oversized zip")
        if any(n.lower().endswith("vbaproject.bin") for n in z.namelist()):
            raise ValueError("unexpected macro")
    book = load_workbook(BytesIO(raw), data_only=False, keep_links=False)
    try:
        ws = book.active
        if not ws or len(book.sheetnames) != 1 or ws.sheet_state != "visible":
            return None
        if len(book.worksheets) != 1 or ws.max_row > 5000 or ws.max_column > 256:
            return None
        rows = {
            i: {col(j): x for j, x in enumerate(row, 1) if norm(x)}
            for i, row in enumerate(ws.values, 1)
        }
        blocks = choose(rows)
        if blocks:
            return dict(version=2, sha256=digest, sheet=ws.title, blocks=blocks)
    finally:
        book.close()


def choose(rows):
    special = additional(rows)
    if special is not None:
        return special
    for h, row in rows.items():
        if h > 12:
            break
        labels = {c: norm(v) for c, v in row.items()}
        if labels.get("A") in ("item / size", "size") and (
            labels.get("B") == "unit" or labels.get("B") == "cartons"
        ):
            return schedule(rows, h, labels.get("B") == "unit")
        names = [
            c
            for c, t in labels.items()
            if t
            in (
                "item",
                "items",
                "номенклатура",
                "product",
                "commodity description",
                "description",
                "name",
                "size",
                "规格",
            )
            or t.startswith("钢垫圈尺寸")
        ]
        qcols = [
            c
            for c, t in labels.items()
            if re.fullmatch(
                r"(?:qty|qtt|quantity|order qty)[ ,(/]+pcs\)?|数量/个|pieces|total quantity|ordered quantity|qty/kgs|需求重量[（(]kg[）)]",
                t,
            )
        ]
        if len(names) != 1 or len(qcols) != 1:
            continue
        d, q = names[0], qcols[0]
        uc = [c for c, t in labels.items() if t.startswith("unit of measurement") or t == "pcs"]
        kg = labels[q] in ("qty/kgs", "ordered quantity", "需求重量（kg）", "需求重量(kg)")
        unit = "kgs" if kg else "pcs"
        if labels[q] in ("total quantity", "ordered quantity") and not uc:
            return []
        x = dict(header=h, description=d, quantity=q, unit=unit)
        if len(uc) == 1:
            x.update(unit_column=uc[0])
        if labels.get("D") == "box pcs" and labels.get("E") == "box qty":
            x.update(multiply=["D", "E"])
        return partition(rows, x)
    return []


def partition(rows, x):
    d, q = x["description"], x["quantity"]
    groups = []
    blocks = []
    for n, r in rows.items():
        if n <= x["header"]:
            continue
        if q not in r or d not in r:
            if d in r and q not in r:
                groups.append(n)
            continue
        if not blocks or blocks[-1]["rows"][-1][1] != n - 1:
            block = dict(x, rows=[[n, n]])
            if groups:
                adjacent = n - 1
                while adjacent in groups:
                    adjacent -= 1
                groups = [g for g in groups if g > adjacent]
            if groups:
                block.update(groups=groups, context=d + str(groups[-1]))
                groups = []
            blocks.append(block)
        else:
            blocks[-1]["rows"][-1][1] = n
    if groups:
        return []
    return blocks


def schedule(rows, h, kg):
    q = "C" if kg else "D"
    end = max((i for i, r in rows.items() if q in r), default=0)
    if end <= h + 1:
        return []
    blocks = []
    for i, r in rows.items():
        if i <= h or i >= end:
            continue
        label = norm(r.get("A"))
        if label.startswith("din"):
            b = dict(
                header=h,
                description="A",
                quantity=q,
                unit="kgs" if kg else "tons",
                rows=[],
                context="A" + str(i),
                schedule_total=q + str(end),
            )
            if kg:
                b["unit_column"] = "B"
            blocks.append(b)
        elif re.match("[mм]", label) and q in r:
            if not blocks:
                return []
            blocks[-1]["rows"].append([i, i])
    return blocks


def additional(rows):
    nonempty = [(i, r) for i, r in rows.items() if r]
    cols = sorted({c for _, r in nonempty for c in r}, key=lambda c: (len(c), c))
    if len(cols) == 1:
        c = cols[0]
        out = []
        mode = "trim"
        if not any(re.search(r"\s-\s*\d", str(r[c])) for _, r in nonempty):
            mode = "keep"
        for n, r in nonempty:
            txt = str(r[c]).strip()
            if re.fullmatch(r"(?:exw|fob|cif)(?:[ ,/]+(?:exw|fob|cif))? [a-z ]+", txt, re.I):
                continue
            count = len(re.findall(r"(?<=\d)\s*(?:pcs?|pieces?|шт|件)(?!\w)", txt, re.I))
            if not count:
                return []
            b = dict(op="parts", column=c, rows=[[n, n]], parts=count, separator=mode)
            if re.search(r"(?:mm|—|-)\s*[1-9]\d{0,2}[ \xa0]\d{3}\s*(?:pcs?|pieces?)\b", txt, re.I):
                if re.search(
                    r"(?:\d\s*mm|\s[-–—])\s+\d{1,3}[ \xa0]\d{3}\s*(?:pcs?|pieces?)\b", txt, re.I
                ):
                    b["grouping"] = "space"
            out.append(b)
        return out
    if len(cols) == 2:
        d, q = cols
        if all(
            d in row and re.fullmatch(r"\d+\s+(?:pcs|pieces?)", norm(row.get(q)))
            for _, row in nonempty
        ):
            return [
                dict(
                    op="piece_text",
                    description=d,
                    quantity=q,
                    unit="pcs",
                    rows=[[i, i] for i, _ in nonempty],
                )
            ]
        if norm(nonempty[0][1].get(q)) == "pieces":
            return partition(
                rows, dict(header=nonempty[0][0], description=d, quantity=q, unit="pcs")
            )
    for h, row in nonempty[:12]:
        t = {c: norm(v) for c, v in row.items()}
        if t.get("B") == "descrição" and t.get("D") == "total":
            blocks = []
            for i, r in nonempty:
                if norm(r.get("B")) == "kits":
                    continue
                if (
                    norm(r.get("B")) == "descrição"
                    and type(r.get("C")) is int
                    and norm(r.get("D")) == "total"
                    and norm(rows.get(i - 1, {}).get("B")) == "kits"
                ):
                    blocks.append(
                        dict(
                            header=i,
                            description="B",
                            quantity="D",
                            context="B" + str(i - 1),
                            multiply=["C", "C" + str(i)],
                            unit="pcs",
                            rows=[],
                        )
                    )
                elif blocks and "D" in r and "C" in r:
                    blocks[-1]["rows"].append([i, i])
                else:
                    return []
            return blocks
        if t.get("B") == "规格" and t.get("D") == "需求重量（kg）":
            sums = [i for i, r in nonempty if r.get("A") == "合计" and "D" in r]
            if len(sums) == 1:
                return [
                    dict(
                        op="kg_total",
                        description="B",
                        quantity="D",
                        header=h,
                        rows=[[h + 1, sums[0] - 1]],
                        unit="kgs",
                    )
                ]
        if (
            t.get("C") == "product"
            and t.get("D") == "quantity, kgs"
            and t.get("E") == "quantity, pcs"
        ):
            out = []
            for i, r in nonempty:
                if i <= h:
                    continue
                if not ("D" in r or "E" in r):
                    if norm(r.get("C")).startswith("din"):
                        continue
                    return []
                if ("D" in r) == ("E" in r):
                    return []
                q = "D" if "D" in r else "E"
                out.append(
                    dict(
                        header=h,
                        description="C",
                        quantity=q,
                        unit="kgs" if q == "D" else "pcs",
                        rows=[[i, i]],
                    )
                )
            return out
        if t.get("E") == "description & application" and t.get("I") == "order qty (pcs)":
            rr = [
                [i, i]
                for i, r in nonempty
                if i > h and "E" in r and type(r.get("I")) in (int, float)
            ]
            if rr and rr[-1][0] - rr[0][0] + 1 == len(rr):
                rr = [[rr[0][0], rr[-1][0]]]
            return [dict(header=h, description="E", quantity="I", unit="pcs", rows=rr)]
        if (
            t.get("B") == "size"
            and t.get("F") == "qty pcs"
            and t.get("D") == "box pcs"
            and t.get("E") == "box qty"
        ):
            rr = [[i, i] for i, r in nonempty if i > h and "B" in r and "F" in r]
            return [
                dict(
                    header=h,
                    description="B",
                    quantity="F",
                    multiply=["D", "E"],
                    unit="pcs",
                    rows=rr,
                )
            ]
        if t.get("C") == "item" and t.get("G") == "qtt, pcs":
            # Restrict the proposal to the data span. The independent validator
            # still reads every original row, including all footers and legends.
            last = max((i for i, r in nonempty if i > h and "G" in r), default=h)
            return partition(
                {i: r for i, r in rows.items() if i <= last},
                dict(header=h, description="C", quantity="G", unit="pcs"),
            )
