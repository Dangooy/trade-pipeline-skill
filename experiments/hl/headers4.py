"""Opt-in validators for a single-process offline experiment."""

import re
from decimal import Decimal
from contextlib import contextmanager
from trade_pipeline.understanding import rfq_schedule
from unittest.mock import patch
from trade_pipeline.understanding import rfq_verify as verify, rfq_intent as intent
from trade_pipeline.understanding.rfq_parts import require


def text(ws, key):
    return " ".join(verify._value(ws, key).upper().split())


def details(b):
    return [i for a, z in b["rows"] for i in range(a, z + 1)]


def secondary(ws, n):
    return (
        ws.max_column == 10
        and ws[f"I{n}"].value is not None
        and re.fullmatch(r"FOB PRICE/1000 PCS", text(ws, f"I{n}"))
        and text(ws, f"J{n}") == "SUMM, CNY"
    )


def mixed(ws, blocks, seen):
    if not all(
        b.get("description") == "C"
        and b.get("quantity") == "G"
        and b.get("header") == 1
        and b.get("unit") == "pcs"
        and len(b.get("groups", [])) == 1
        for b in blocks
    ):
        return set()
    start = blocks[0]["groups"][0]
    if not secondary(ws, start):
        return set()
    require(
        [text(ws, k + "1") for k in "BCDEFGH"]
        == [
            "CODE",
            "ITEM",
            "PACKING, PCS",
            "WEIGHT, KGS",
            "KIND OF NUT",
            "QTT, PCS",
            "QTT, KGS",
        ],
        "mixed schema",
    )
    groups = {b["groups"][0] for b in blocks}
    require(seen | groups == set(range(start, max(seen) + 1)), "gap in product rows")
    standards = []
    kinds = set()
    for b in blocks:
        h = b["groups"][0]
        label = text(ws, "C" + str(h))
        if label != "FINE":
            m = re.fullmatch(r"DIN (\d{3,5})", label)
            require(m, "standard missing")
            standards.append(m[1])
        require(standards, "missing parent")
        for i in details(b):
            require(
                re.findall(r"\bDIN *(\d+)(?![\d-])", text(ws, f"C{i}"))
                == standards[-1:],
                "wrong DIN parent",
            )
            kind = text(ws, f"F{i}")
            require(re.fullmatch("[1-9]", kind), "unknown kind")
            kinds.add(kind)
            require(
                abs(
                    Decimal(text(ws, f"E{i}")) * Decimal(text(ws, f"G{i}"))
                    - Decimal(text(ws, f"H{i}"))
                )
                < Decimal("0.000001"),
                "mass conflict",
            )
    notes = set()
    legend = set()
    pending = False
    for i, row in enumerate(ws.rows, 1):
        if i in seen | groups | {1}:
            continue
        cells = {
            c.column_letter: text(ws, c.coordinate) for c in row if c.value is not None
        }
        if not cells:
            continue
        cols = "".join(cells)
        values = list(cells.values())
        if all(v == "NOTE" for v in values) and cols in ("BD", "BI", "BC", "CD", "B"):
            pass
        elif i < start:
            require(
                (
                    cols == "BD"
                    and (
                        values == ["COMPANY INFORMATION", "CUSTOMER INFORMATION"]
                        or all(
                            re.match(r"^(COMPANY NAME|CUSTOMER NAME|CONTACT):", v)
                            for v in values
                        )
                    )
                )
                or (
                    cols == "BI"
                    and values[0] == "QUOTATION"
                    and values[1].startswith("QUOTE DATE:")
                ),
                "unknown metadata",
            )
        elif cols == "BC":
            require(
                values[0]
                in (
                    "PRODUCT & PALLET SPECIFICATIONS:",
                    "PACKAGING SPECIFICATIONS:",
                    "PRICE INCLUSIONS:",
                    "FOB PORT：",
                ),
                "unknown note",
            )
        elif cols == "CD":
            require(not pending and values == standards, "legend mismatch")
            pending = True
        else:
            require(
                pending
                and cols == "B"
                and re.fullmatch(r"KIND [1-9]", values[0])
                and values[0][-1] not in legend,
                "unmapped row",
            )
            legend.add(values[0][-1])
            pending = False
        require(
            not any(
                re.search(r"\b(?:DIN|QTY|QTT|QUANTITY|PCS|PIECES|ШТ)\b", v)
                for v in values
            ),
            "quantity or product in metadata",
        )
        notes.add(i)
    require(not pending and (not legend or legend == kinds), "incomplete legend")
    return notes


@contextmanager
def extended():
    base = verify.group_evidence
    tail = verify._reserved_tail
    pricing = intent.pricing_headers

    def group(ws, b, read):
        labels = b.get("groups", [])
        if not labels:
            return base(ws, b, read)
        n = labels[0]
        if b["description"] == "C" and secondary(ws, n):
            require(
                labels == [n]
                and b["header"] == 1
                and b["unit"] == "pcs"
                and b["quantity"] == "G"
                and text(ws, "G1") == "QTT, PCS",
                "wrong rate row",
            )
            require(
                all(c.value is None or c.column_letter in "BCIJ" for c in ws[n]),
                "data on rate row",
            )
            if ws[f"B{n}"].value is not None:
                require(text(ws, f"B{n}").isdigit(), "bad group code")
            require(re.fullmatch(r"DIN \d{3,5}", text(ws, f"C{n}")), "bad mixed label")
            return {
                n: dict(
                    cell=f"C{n}",
                    label=read(ws, f"C{n}"),
                    first_detail=n + 1,
                    rate=f"I{n}",
                    amount=f"J{n}",
                )
            }
        if b["description"] == "B" and re.fullmatch(
            r"D *\d+(?:[.,]\d+)? *X", text(ws, "B" + str(labels[-1]))
        ):
            last = labels[-1]
            require(
                labels in ([last], [last - 1, last]) and last + 1 == min(details(b)),
                "diameter adjacency",
            )
            for j in labels:
                require(
                    all(c.value is None or c.column_letter == "B" for c in ws[j]),
                    "nonempty diameter row",
                )
            parent = next(
                (
                    j
                    for j in range(last - 1, 1, -1)
                    if ws[f"B{j}"].value
                    and re.fullmatch(r"DIN \d+ ШПЛИНТЫ РАЗВОДНЫЕ", text(ws, f"B{j}"))
                ),
                None,
            )
            require(
                parent and (len(labels) == 1 or parent == n), "missing pin standard"
            )
            standard = text(ws, f"B{parent}").split()[1]
            size = Decimal(text(ws, f"B{last}")[1:-1].replace(",", "."))
            for j in details(b):
                val = text(ws, f"B{j}")
                m = re.match(r"ШПЛИНТ (\d+(?:[.,]\d+)?) *[ХX×] *\d+", val)
                require(
                    m
                    and Decimal(m[1].replace(",", ".")) == size
                    and re.findall(r"DIN *(\d+)(?![\d-])", val) == [standard],
                    "pin diameter or standard mismatch",
                )
            return {
                j: dict(
                    cell=f"B{j}",
                    label=read(ws, f"B{j}"),
                    first_detail=last + 1,
                    parent=f"B{parent}",
                )
                for j in labels
            }
        return base(ws, b, read)

    def prices(ws, blocks):
        out = pricing(ws, blocks)
        for b in blocks:
            for n in b.get("groups", []):
                if secondary(ws, n):
                    out.append(
                        dict(
                            cell=f"I{n}",
                            header=text(ws, f"I{n}"),
                            currencies=["CNY"],
                            modes=["MPCS"],
                        )
                    )
        return out

    base_schedule = rfq_schedule.verify_schedule

    def schedule(ws, blocks, items, read):
        b = blocks[0]
        h = b["header"]
        end = int(b["schedule_total"][1:])
        if (
            b["unit"] == "kgs"
            and ws[f"E{h}"].value
            and text(ws, f"E{h}") == "ИТОГО CNY"
            and ws[f"E{end}"].data_type == "n"
            and ws[f"E{end}"].value == 0
        ):
            # Classify a zero amount marker only after verifying the entire amount column.
            require(
                all(
                    ws[f"E{i}"].value is None
                    or (ws[f"E{i}"].data_type == "n" and ws[f"E{i}"].value == 0)
                    for i in range(h + 1, end + 1)
                ),
                "nonzero amount",
            )
            cell = ws[f"E{end}"]
            old = cell.value
            try:
                cell.value = None
                audit = base_schedule(ws, blocks, items, read)
            finally:
                cell.value = old
            audit["schedule_notes"].append(
                dict(cell=cell.coordinate, text="zero amount marker")
            )
            return audit
        return base_schedule(ws, blocks, items, read)

    with (
        patch.object(rfq_schedule, "verify_schedule", schedule),
        patch.object(verify, "group_evidence", group),
        patch.object(
            verify, "_reserved_tail", lambda w, b, s: tail(w, b, s) | mixed(w, b, s)
        ),
        patch.object(intent, "pricing_headers", prices),
    ):
        yield
