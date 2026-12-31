"""Synthetic mapping contract, evidence failures and CLI isolation."""

import json
import sys

from openpyxl import Workbook
import pytest

from trade_pipeline.models.amounts import PricingError
from trade_pipeline.pipeline.main import main
from trade_pipeline.understanding import rfq_mapping as mapping
from trade_pipeline.understanding.rfq_verify import verify


def case(tmp_path, cells, **fields):
    path = tmp_path / "input.xlsx"
    book = Workbook()
    for row in cells:
        book.active.append(row)
    book.save(path)
    book.close()
    plan = dict(
        sha256=mapping.outline(path)["sha256"],
        sheet="Sheet",
        blocks=[
            dict(dict(header=1, description="A", quantity="B", unit="pcs", rows=[[2, 2]]), **fields)
        ],
    )
    target = tmp_path / "map.json"
    target.write_text(json.dumps(plan), encoding="utf-8")
    return path, target


def test_columns_and_second_pass(tmp_path):
    p, t = case(tmp_path, [["规格", "数量", "单位"], ["M8", 65, "件"]], unit_column="C")
    result = mapping.execute(p, t)
    assert result["review_only"] and result["items"][0]["quantity_cell"] == "B2"
    result["items"][0]["quantity"] = 66
    with pytest.raises(PricingError):
        verify(p.read_bytes(), json.loads(t.read_text()), result["items"])
    p.write_bytes(b"changed")
    with pytest.raises(PricingError, match="不符"):
        mapping.execute(p, t)


def test_multiplier(tmp_path):
    p, t = case(
        tmp_path, [["Size", "Qty pcs", "Box PCS", "Box Qty"], ["M4", 45, 9, 5]], multiply=["C", "D"]
    )
    assert mapping.execute(p, t)["items"][0]["verified_factors"] == ["C2", "D2"]


def test_inline(tmp_path):
    p, t = case(tmp_path, [["Line"], ["M8 4500 pcs"]], quantity="A")
    assert mapping.execute(p, t)["items"][0]["description_raw"] == "M8"


def test_inferred(tmp_path):
    p, t = case(
        tmp_path,
        [["Kits"], ["Description", "Total", 6], ["Washer", 30, 5]],
        rows=[[3, 3]],
        header=2,
        multiply=["C", "C2"],
    )
    assert mapping.execute(p, t)["items"][0]["unit_inferred"]


@pytest.mark.parametrize(
    "rows,fields",
    [
        ([["Name", "Qty pcs"], ["A", 10]], {"literal": 1000}),
        ([["Name", "Qty pcs"], ["A", 10]], {"rows": [[2, 2], [2, 2]]}),
        ([["Name", "Qty pcs"], ["A", 10], ["B", 8]], {}),
        ([["Name", "Qty pcs"], ["A", "=SUM(1,2)"]], {}),
        ([["Name", "Qty pcs"], ["A", 1.25]], {}),
        ([["Name", "Qty pcs", "Qty pcs"], ["A", 8, 9]], {}),
        ([["Name", "Quantity", "Unit"], ["A", 10, "pairs"]], {"unit_column": "C"}),
        ([["Name", "Qty kg"], ["A", 8]], {}),
        ([["Name", "Qty"], ["A", 8]], {}),
        ([["Name", "Price/1000 pcs"], ["A", 8]], {}),
        ([["Name", "Qty pcs", "Box pcs", "Box Qty"], ["A", 8, 2, 5]], {"multiply": ["C", "D"]}),
        ([["Name", "Qty pcs", "Box pcs", "Box Qty"], ["A", 8, 2, 4]], {}),
        ([["Line"], ["M3 10 pcs and M4 20 pcs"]], {"quantity": "A"}),
        ([["Line"], ["M3 12.000 pcs"]], {"quantity": "A"}),
    ],
)
def test_rejects_ambiguous_or_untrusted_mapping(tmp_path, rows, fields):
    with pytest.raises(PricingError):
        mapping.execute(*case(tmp_path, rows, **fields))


def test_no_issuance(tmp_path, monkeypatch, capsys):
    p, t = case(tmp_path, [["Name", "Qty pcs"], ["M6", 84]])
    args = ["trade-pipeline", "--input", str(p), "--rfq-plan", str(t)]
    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit):
        main()
    monkeypatch.setattr(sys, "argv", args + ["--review-rfq"])
    main()
    assert json.loads(capsys.readouterr().out)["review_only"]
    assert before == {p: p.read_bytes() for p in tmp_path.iterdir()}


@pytest.mark.parametrize(
    "title", ["Packet Qty", "Package Qty pcs", "Qty/pack", "每包数量", "MOQ Qty"]
)
def test_pack_size_is_never_an_order(tmp_path, title):
    from trade_pipeline.extractors.excel_extractor import extract
    from trade_pipeline.understanding.llm_parser import parse

    p, t = case(tmp_path, [["Description", title, "Unit /1000pcs"], ["M8", 20, None]])
    with pytest.raises(PricingError):
        parse(extract(str(p)), use_llm=False)
    with pytest.raises(PricingError):
        mapping.execute(p, t)


def test_scale_recomputed_by_verifier(tmp_path):
    p, t = case(tmp_path, [["规格", "数量/个"], ["M6", "7万个"]])
    items = mapping.execute(p, t)["items"]
    assert items[0]["quantity"] == 70000 and items[0]["quantity_scale"] == 10000
    items[0]["quantity"] = 7
    with pytest.raises(PricingError):
        verify(p.read_bytes(), json.loads(t.read_text()), items)


@pytest.mark.parametrize("raw", ["3万对", "1.2万个", "12万", "0万个", "3万公斤"])
def test_do_not_guess_scales(tmp_path, raw):
    with pytest.raises(PricingError):
        mapping.execute(*case(tmp_path, [["规格", "数量/个"], ["M6", raw]]))


def test_bounded_tail(tmp_path):
    rows = [
        ["Name", "Qty pcs", "Cartons"],
        ["M8", 80, "=B2/20"],
        [None, None, "=B3/20"],
        ["Total", "=SUM(B2:B3)", "=SUM(C2:C3)"],
    ]
    result = mapping.execute(*case(tmp_path, rows))
    assert result["reserved_and_total_rows"] == [3, 4]
    assert len(result["items"]) == 1
    for bad in [["M9", 50, None], [None, "=B2", None], [None, None, "=B4/20"], [None, None, 50]]:
        with pytest.raises(PricingError):
            mapping.execute(*case(tmp_path, rows[:2] + [bad, rows[-1]]))
    rows[-1][1] = "=SUM(B3:B3)"
    with pytest.raises(PricingError):
        mapping.execute(*case(tmp_path, rows))
