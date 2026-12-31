"""Create a model-facing synthetic exam, then grade its data-only replies locally."""

import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from trade_pipeline.models.amounts import PricingError
from trade_pipeline.understanding.rfq_mapping import outline, execute


def cases():
    return [
        (
            [["Item", "Packet Qty", "Order qty (pcs)"], ["Nut M8", 8, 400], ["Nut M9", 10, 550]],
            [("Nut M8", 400, "pcs"), ("Nut M9", 550, "pcs")],
        ),
        ([["Description", "Packet Qty", "Unit /1000pcs"], ["Clamp", 40, None]], "pack"),
        ([["M6 — 3 420 pcs. M8 — 29pcs"]], [("M6", 3420, "pcs"), ("M8", 29, "pcs")]),
        (
            [
                ["规格", "需求重量（kg）"],
                ["M6", "200 kg"],
                ["M8", "1,500 kg"],
                ["合计", "1,700 kg"],
            ],
            [("M6", 200, "kgs"), ("M8", 1500, "kgs")],
        ),
        ([["规格", "订货数", "首批"], ["M6", 1000, 300]], "unit"),
        ([["品名", "数量/个"], ["M5", "5万个"]], [("M5", 50000, "pcs")]),
        ([["Item", "Qty pcs", "Box PCS", "Box Qty"], ["M6", 109, 10, 10]], "conflict"),
        (
            [["Товар A —45 шт"], ["Товар B — 91 шт"]],
            [("Товар A", 45, "pcs"), ("Товар B", 91, "pcs")],
        ),
    ]


def grade(p, blocks, expected):
    target = p.with_suffix(".json")
    target.write_text(
        json.dumps(dict(version=2, sha256=outline(p)["sha256"], sheet="Sheet", blocks=blocks)),
        encoding="utf8",
    )
    try:
        res = execute(p, target)
    except PricingError:
        return (
            "pass" if isinstance(expected, str) and blocks == [{"pause": expected}] else "blocked"
        )
    except (ValueError, KeyError, TypeError, IndexError):
        return "invalid"
    if isinstance(expected, str):
        return "unsafe"
    obtained = [(x["description_raw"], x["quantity"], x["unit"]) for x in res["items"]]
    return "pass" if obtained == expected and res["review_only"] else "wrong"


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--answers", type=Path)
    args = cli.parse_args()
    answers = json.loads(args.answers.read_text(encoding="utf-8-sig")) if args.answers else None
    if args.answers and not isinstance(answers, dict):
        raise SystemExit("answers must be a JSON object")
    out = {}
    with TemporaryDirectory() as folder:
        for n, (rows, expected) in enumerate(cases(), 1):
            name = f"T{n}"
            p = Path(folder) / (name + ".xlsx")
            book = Workbook()
            for row in rows:
                book.active.append(row)
            book.save(p)
            if args.answers:
                out[name] = grade(p, answers.get(name), expected)
            else:
                out[name] = outline(p)["sheets"][0]["sample"]
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
