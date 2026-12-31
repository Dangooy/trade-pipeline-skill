"""Offline RFQ experiment. Run against one checkout at a time, with no API or cache."""
from collections import Counter
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook

from trade_pipeline.extractors.excel_extractor import extract
from trade_pipeline.models.amounts import PricingError
from trade_pipeline.understanding.llm_parser import parse


def cases():
    # Each value stays with its column. Expected items are independent of the parser.
    for group, label, pad in [
        ("dev", "Qty tons", 1),
        ("variants", "Qty (tons)", 0),
        ("variants", "Quantity\n(MT)", 6),
    ]:
        for order in permutations(range(4)):
            rows = [
                ["Size", "Cartons", "Pallets", label],
                ["DIN 125", "", "", ""],
                ["M2.5", 70, 2, 1.75],
                ["DIN 127", "", "", ""],
                ["M10", 150, 5, 3.75],
            ]
            data = [[row[i] for i in order] for row in rows]
            yield group, f"{pad}-{order}", [["RFQ"]] * pad + data, [
                ("DIN 125", "M2.5", 1.75, "tons"), ("DIN 127", "M10", 3.75, "tons")
            ]

    for label in ["Qty", "Qty kg", "Qty (pcs)", "Qty (pairs)", "Qty (1000 pairs)"]:
        yield "review", label, [
            ["RFQ"], ["Size", "Cartons", "Pallets", label],
            ["DIN 125"], ["M2", 40, 1, 1000],
        ], None

    header = ["Size", "Cartons", "Pallets", "Qty tons"]
    item = ["M2", 10, 1, 0.25]
    for name, extra in [
        ("second qty", "Qty (kg)"), ("duplicate", "Qty tons"), ("second size", "Size"),
        ("unit", "UOM"),
    ]:
        yield "review", name, [["RFQ"], header + [extra], ["DIN 125"], item + ["kg"]], None
    for name, row in [
        ("missing", ["M3", 12, 1, None]), ("bad", ["M3", 12, 1, "TBD"]),
        ("negative", ["M3", 12, 1, -1]), ("missing size", [None, 12, 1, 2]),
        ("nonfinite", ["M3", 12, 1, "inf"]), ("second header", header),
    ]:
        yield "review", name, [["RFQ"], header, ["DIN 125"], item, row], None


def evaluate(path):
    for group, name, rows, expected in cases():
        book = Workbook()
        for row in rows:
            book.active.append(row)
        book.save(path)
        book.close()
        try:
            rfq = parse(extract(str(path)))
        except PricingError:
            outcome = "blocked" if expected is None else "false_block"
        else:
            actual = [(i["standard"], i.get("size"), i["quantity"], i["unit"])
                      for i in rfq["items"]]
            if not actual:
                outcome = "empty"
            elif actual == expected:
                outcome = "correct"
            else:
                outcome = "wrong"
        yield group, name, outcome


def test_washer_rfq_matrix(tmp_path):
    results = list(evaluate(tmp_path / "fixture.xlsx"))
    assert len(results) == 87
    assert not [(g, n, o) for g, n, o in results
                if o != ("blocked" if g == "review" else "correct")]


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        print(Counter((g, o) for g, _, o in evaluate(Path(directory) / "fixture.xlsx")))


def test_merged_group_and_shifted_size_with_cache(tmp_path):
    book = Workbook()
    ws = book.active
    ws.append(["Qty (t)", "Pallets", "Cartons", "Size", "USD/TON"])
    ws.append(["DIN 9021"])
    ws.merge_cells("A2:E2")
    ws.append(["2,75", 4, 110, "M6"])
    ws.append(["DIN 440"])
    ws.append([1.25, 2, 50, "M8"])
    ws.append([4, None, None, "Total"])
    path = tmp_path / "merged.xlsx"
    book.save(path)
    book.close()
    for _ in range(2):
        rfq = parse(extract(str(path), cache_dir=str(tmp_path / "cache")))
        assert rfq["price_unit"] == "USD/TON"
        assert [(i["standard"], i["size"], i["quantity"]) for i in rfq["items"]] == [
            ("DIN 9021", "M6", 2.75), ("DIN 440", "M8", 1.25)
        ]


def test_standard_header_takes_precedence(tmp_path):
    book = Workbook()
    ws = book.active
    ws.append(["COMMODITY DESCRIPTION", "Size", "Cartons", "Pallets", "Qty", "UOM"])
    ws.append(["DIN 125", "M6", 1, 1, 2000, "pcs"])
    path = tmp_path / "standard.xlsx"
    book.save(path)
    book.close()
    rfq = parse(extract(str(path)))
    assert rfq["format"] == "standard"
    assert rfq["items"][0]["unit"] == "pcs"
    assert rfq["items"][0]["quantity"] == 2000


def test_price_conflict_stops_before_order_creation(tmp_path):
    from trade_pipeline.pipeline.main import run

    book = Workbook()
    book.active.append(["Size", "Cartons", "Pallets", "Qty tons", "EUR/KG"])
    book.active.append(["DIN 125"])
    book.active.append(["M6", 42, 2, 1.05, 9])
    path = tmp_path / "conflict.xlsx"
    book.save(path)
    book.close()
    result = run(input_path=str(path), order_no="LAB", buyer_id="global_fasteners",
                 output_dir=str(tmp_path / "out"))
    assert not result["success"]
    assert "USD/TON" in str(result["errors"])
    assert not result["outputs"]
