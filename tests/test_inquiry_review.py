"""Generated fixtures only. No customer files, mail identifiers or labels."""

import json
import sys

import pytest
from openpyxl import Workbook

from trade_pipeline.extractors.excel_extractor import extract
from trade_pipeline.models.amounts import PricingError
from trade_pipeline.pipeline.main import main, run
from trade_pipeline.understanding.assembler import assemble
from trade_pipeline.understanding.llm_parser import parse


def make(path, rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    book.save(path)
    book.close()
    return str(path)


@pytest.mark.parametrize(
    "rows,quantity,unit",
    [
        (
            [["QTT, kgs", "Item", "QTT, pcs", "packing, pcs"], [8, "DIN 999 M4", 400, 100]],
            400,
            "pcs",
        ),
        (
            [
                ["UNIT", "Item / size", "Total Qty,Kgs"],
                ["", "DIN 555"],
                ["kg", "M4", 120],
                ["", "TOTAL", 120],
            ],
            120,
            "kgs",
        ),
        (
            [
                ["Size", "Cartons", "Pallets", "Qty, tons"],
                ["DIN 555", "", "", "", "note"],
                ["M8"],
                ["M10", 10, 2, 1.75],
                [None, 10, 2, 1.75],
            ],
            1.75,
            "tons",
        ),
        (
            [
                ["NAME", "Ordered quantity", "Unit of measurement", "Minimum order quantity"],
                ["M5", 40, "кг", 4],
            ],
            40,
            "kgs",
        ),
        ([["Product", "Quantity, pcs.", "Quantity, kgs."], ["M5", "", 12]], 12, "kgs"),
        ([["", "DIN 555 M8", "77 pieces"]], 77, "pcs"),
        ([["Part", "Pieces"], ["M6", 72]], 72, "pcs"),
        ([["DIN 555 M3", "Кол-во"], ["", 18]], 18, "pcs"),
        (
            [
                ["Commodity Description", "Qty/Kgs", "CNY/Kgs", "Unit of measurement"],
                ["M5", 65, 4, "kg"],
            ],
            65,
            "kg",
        ),
    ],
)
def test_review_never_assembles(tmp_path, rows, quantity, unit):
    source = make(tmp_path / "review.xlsx", rows)
    rfq = parse(extract(source))
    (item,) = rfq["items"]
    assert (item["quantity"], item["unit"]) == (quantity, unit)
    assert rfq["review_only"] and item["source_row"]
    with pytest.raises(ValueError, match="不能直接组装"):
        assemble(rfq, {}, "TEST")
    result = run(
        source,
        "TEST",
        buyer_id="global_fasteners",
        output_dir=str(tmp_path / "out"),
        quote_only=True,
        precheck=False,
    )
    assert not result["success"] and not result["outputs"]
    assert "--review-rfq" in str(result["errors"])


@pytest.mark.parametrize(
    "rows",
    [
        [["Commodity Description", "Qty/Kgs", "CNY/Kgs", "UOM"], ["M8", 20, 1, "pcs"]],
        [["Qty, tons", "Size"], ["", "DIN 555"], [1, "M4"], [2, "Total"]],
        [["Item", "QTT, pcs", "QTT, kgs"], ["M4", 2.5, 1]],
        [["Item", "QTT, pcs", "QTT, kgs"], ["M4", "", 1]],
        [["Product", "Quantity, pcs.", "Quantity, kgs."], ["M4", 20, 1]],
        [["Description", "Qty", "Qty"], ["M4", 8, 9]],
        [["Description", "Qty"], ["M4", 0]],
        [["Unknown", "Unknown"], ["item", 1]],
        [["M4", "500 pieces"], ["M6", "20 pairs"]],
        [["Item / size", "Unit", "Total Qty,Kgs"], ["DIN 555"], ["M4", "kg", 2], ["Total", "", 3]],
    ],
)
def test_ambiguity_does_not_produce_an_order(tmp_path, rows):
    with pytest.raises(PricingError):
        parse(extract(make(tmp_path / "bad.xlsx", rows)))


def test_review_cli_no_config_or_files(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    src = make(tmp_path / "rfq.xlsx", [["DIN 555 M3", "Кол-во"], ["", 18]])
    monkeypatch.setattr("trade_pipeline.pipeline.main.config_path", lambda: pytest.fail("config"))
    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    args = ["trade-pipeline", "--input", src, "--review-rfq"]
    monkeypatch.setattr(sys, "argv", args)
    main()
    (record,) = json.loads(capsys.readouterr().out)["items"]
    assert record["unit_inferred"] and record["quantity_row"] == 2
    assert {p: p.read_bytes() for p in tmp_path.iterdir()} == before
    monkeypatch.setattr(sys, "argv", args + ["--price-update", src])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
