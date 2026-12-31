"""Reproducible, synthetic held-out perturbations. No customer material."""

import itertools
import json
import tempfile
import os
from pathlib import Path
from collections import Counter
from openpyxl import Workbook
from policy import propose
from run import evaluate


def perturb(folder):
    src = folder / "synthetic.xlsx"
    plan = folder / "test.json"

    def test(rows, truth, kind):
        b = Workbook()
        for row in rows:
            b.active.append(row)
        b.save(src)
        m = propose(src)
        if m:
            plan.write_text(json.dumps(m))
        output = evaluate(src, plan if m else None)
        items = output.get("items", [])
        quantities = [v["quantity"] for v in items]
        result = "ready" if output.get("ready") else "hold"
        if result == "ready" and (truth is None or quantities != truth):
            result = "bad"
        return kind, result

    for title, truth, kind in [
        ("Order Qty (pcs)", [700], "permutation"),
        ("QTT, pcs", [700], "permutation"),
        ("  ORDER   QTY (PCS) ", [700], "permutation"),
        ("Qty (pcs)", [700], "permutation"),
        ("Packet Qty", None, "aux"),
        ("Last Order Qty (pcs)", None, "aux"),
        ("Annual Qty (pcs)", None, "aux"),
        ("MOQ (pcs)", None, "aux"),
    ]:
        for cols in itertools.permutations(
            [("Description", "Flange M9"), ("Packing, pcs", 25), (title, 700)]
        ):
            yield test(list(zip(*cols)), truth, kind)
    for alt in [
        "Qty (pcs)",
        "Order Qty (pcs)",
        "Quantity, pcs",
        "Previous Qty (pcs)",
        "Forecast Qty (pcs)",
    ]:
        yield test(
            [["Description", "Order Qty (pcs)", alt], ["Part M9", 720, 540]], None, "competitor"
        )
    for std in ["ISO", "DIN", "GOST", "ASTM"]:
        for suffix in ["12", "56", "87"]:
            yield test([[f"Bolt {std} 1234-{suffix} 729pcs"]], [729], "standard")
    for n in ["2", "5", "8"]:
        yield test([[f"Clamp 9mm {n} 623 pcs"]], [int(n + "623")], "thousands")
        yield test(
            [[f"Clamp 9mm {n} 623 pcs. Spring DIN 2345-67 832pcs"]], None, "mixed_boundaries"
        )
    for code in ["USD", "CNY", "EUR"]:
        yield test(
            [["Item", "Order Qty (pcs)", code + "/1000pcs"], ["Bolt M8", 700, None]],
            [700],
            "rate_header",
        )
    for v in ["=2*350", -10, 0, 1.3]:
        yield test([["Item", "Order Qty (pcs)"], ["Bolt M8", v]], None, "invalid")
    for r in [["Other", None], ["Bolt M5", None], [None, 10]]:
        yield test([["Item", "Order Qty (pcs)"], ["Bolt M8", 700], r], None, "extra")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        os.environ["HOME"] = root
        counts = Counter(perturb(Path(root)))
        print(sum(counts.values()), counts)
        if any(res == "bad" for kind, res in counts):
            raise SystemExit(1)
