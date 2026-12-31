"""Synthetic source and task constraints for the repository RFQ skill."""

import json
import sys

from openpyxl import Workbook
import pytest

from trade_pipeline.models.amounts import PricingError
from trade_pipeline.pipeline.main import main
from trade_pipeline.understanding.rfq_mapping import execute, outline


def fixture(tmp_path, rows, block=None):
    f = tmp_path / "input.xlsx"
    w = Workbook()
    for row in rows:
        w.active.append(row)
    w.save(f)
    p = tmp_path / "map.json"
    b = block or dict(header=1, description="A", quantity="B", unit="pcs", rows=[[2, 2]])
    p.write_text(
        json.dumps(dict(version=2, sha256=outline(f)["sha256"], sheet="Sheet", blocks=[b]))
    )
    return f, p


@pytest.mark.parametrize(
    "sibling",
    [
        "Previous Qty pcs",
        "Stock pcs",
        "First batch (pcs)",
        "首批数量（件）",
        "历史采购量",
        "Annual quantity",
    ],
)
def test_multiple_roles(tmp_path, sibling):
    f, p = fixture(tmp_path, [["Item", "Order Qty (pcs)", sibling], ["Bolt", 140, 700]])
    with pytest.raises(PricingError, match="表头"):
        execute(f, p, expected_unit="pcs")
    report = execute(f, p, expected_unit="pcs", expected_header="ORDER  QTY （PCS）")
    assert report["items"][0]["quantity"] == 140
    assert report["quantity_headers"][0]["alternatives"] == ["C1"]
    obj = json.loads(p.read_text())
    obj["blocks"][0]["quantity"] = "C"
    p.write_text(json.dumps(obj))
    with pytest.raises(PricingError, match="表头"):
        execute(f, p, expected_unit="pcs", expected_header="Order Qty (pcs)")
    obj["blocks"][0]["expected_header"] = sibling
    p.write_text(json.dumps(obj))
    with pytest.raises(PricingError):
        execute(f, p)


def test_same_role_duplicate(tmp_path):
    f, p = fixture(tmp_path, [["Item", "Qty (pcs)", "QTY （PCS）"], ["M6", 115, 50]])
    with pytest.raises(PricingError):
        execute(f, p, expected_header="Qty (pcs)")


def test_history_requires_request(tmp_path):
    f, p = fixture(tmp_path, [["Product", "Previous Qty pcs"], ["M6", 85]])
    with pytest.raises(PricingError):
        execute(f, p)
    assert execute(f, p, expected_header="Previous Qty pcs")["review_only"]


def test_cli_intent(tmp_path, monkeypatch, capsys):
    f, p = fixture(tmp_path, [["Name", "采购数量（件）", "上期数量（件）"], ["M8", 75, 150]])
    args = [
        "trade-pipeline",
        "--review-rfq",
        "--input",
        str(f),
        "--expected-unit",
        "pcs",
        "--expected-header",
        "采购数量（件）",
    ]
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit):
        main()
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", args + ["--rfq-plan", str(p)])
    main()
    report = json.loads(capsys.readouterr().out)
    assert report["quantity_headers"][0]["task_header_checked"]
    assert report["items"][0]["quantity"] == 75
    monkeypatch.setattr(sys, "argv", args[:-1] + ["上期数量（件）", "--rfq-plan", str(p)])
    with pytest.raises(SystemExit):
        main()
    assert capsys.readouterr().out == ""


def test_collect_bad_parts_no_partial_preview(tmp_path):
    block = dict(op="parts", column="A", parts=1, rows=[[1, 4]])
    f, p = fixture(
        tmp_path, [["Nut 25pcs"], ["Bolt 48piecesт"], ["Nut 40pcs"], ["Washer 42 units"]], block
    )
    with pytest.raises(PricingError, match="A2.*A4"):
        execute(f, p)


def test_bracket_code_and_grade(tmp_path):
    block = dict(header=1, description="B", quantity="C", unit="pcs", rows=[[3, 3]], groups=[2])

    def run(label, desc, code="[SKU-34]"):
        f, p = fixture(
            tmp_path, [["Code", "Item", "Qty pcs"], [code, label, None], ["Y", desc, 50]], block
        )
        return execute(f, p)

    assert run("GR 8", "Nut M6 8 DIN 999")["group_evidence"][0]["cell"] == "B2"
    for label, desc, code in [
        ("GR 8", "Nut M8 10 DIN 999", "[X]"),
        ("GR 8", "Nut M8 8.8 DIN 999", "[X]"),
        ("8", "Nut M6 8 DIN 999", "[X]"),
        ("GR 8", "Nut M6 8 DIN 999", "[35 pcs]"),
    ]:
        with pytest.raises(PricingError):
            run(label, desc, code)


def test_no_header_override_inline(tmp_path):
    f, p = fixture(tmp_path, [["Nut 45pcs"]], dict(op="parts", column="A", parts=1, rows=[[1, 1]]))
    with pytest.raises(PricingError):
        execute(f, p, expected_header="Qty pcs")


def test_cli_window(tmp_path, monkeypatch, capsys):
    f = tmp_path / "sample.xlsx"
    w = Workbook()
    ws = w.create_sheet("Detail")
    ws["A23"] = "M6"
    ws["B23"] = "=C23+2"
    ws["C23"] = 80
    ws["D24"] = "x" * 255
    ws.merge_cells("A23:A24")
    ws.row_dimensions[23].hidden = True
    ws.column_dimensions.group("B", "C", hidden=True)
    w.save(f)
    before = f.read_bytes()
    args = ["trade-pipeline", "--input", str(f), "--rfq-window", "2!A22:H42"]
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit):
        main()
    monkeypatch.setattr(sys, "argv", args + ["--review-rfq"])
    main()
    info = json.loads(capsys.readouterr().out)
    assert info["sha256"] == outline(f)["sha256"]
    assert info["window"] == "A22:D24" and info["hidden_columns"] == ["B", "C"]
    assert info["hidden_rows"] == [23] and info["merges"] == ["A23:A24"]
    assert info["formulas"] == ["B23"] and info["cells"]["B23"] == "=C23+2"
    assert info["truncated"] == ["D24"] and len(info["cells"]["D24"]) == 240
    assert before == f.read_bytes()


@pytest.mark.parametrize(
    "bad", ["0!A1:B2", "1!B4:A2", "1!A1:X500", "2!A1:A1", "1!A5001:A5002", "1!A2:C9", "1!A1:ZZ2"]
)
def test_window_limits(tmp_path, bad):
    from trade_pipeline.understanding.rfq_mapping import window

    f, _ = fixture(tmp_path, [["Name", "Qty"]])
    with pytest.raises(PricingError):
        window(f, bad)


def test_hidden_range_includes_last_column(tmp_path):
    f, p = fixture(
        tmp_path,
        [["Name", "Code", "Qty pcs"], ["M8", "Z", 12]],
        dict(header=1, description="A", quantity="C", unit="pcs", rows=[[2, 2]]),
    )
    from openpyxl import load_workbook

    w = load_workbook(f)
    w.active.column_dimensions.group("B", "C", hidden=True)
    w.save(f)
    obj = json.loads(p.read_text())
    obj["sha256"] = outline(f)["sha256"]
    p.write_text(json.dumps(obj))
    with pytest.raises(PricingError, match="隐藏"):
        execute(f, p)


def test_rules_cannot_promote_stock(tmp_path):
    from trade_pipeline.extractors.excel_extractor import extract
    from trade_pipeline.understanding.llm_parser import parse

    f, _ = fixture(tmp_path, [["Description", "库存数量", "计量单位"], ["M8", 999, "pcs"]])
    with pytest.raises(PricingError):
        parse(extract(str(f)))


@pytest.mark.parametrize("bad", ["pcs", "12 pcs", 13, "=B2", "kg", None])
def test_literal_unit_is_not_a_second_order(tmp_path, bad):
    block = dict(
        header=1, description="A", quantity="B", unit="pcs", unit_column="C", rows=[[2, 3]]
    )
    f, p = fixture(
        tmp_path,
        [["Item", "Total quantity", "PCS"], ["Bolt", 130, "pcs"], ["Nut", 500, bad]],
        block,
    )
    if bad == "pcs":
        assert execute(f, p)["quantity_headers"][0]["alternatives"] == []
    else:
        with pytest.raises(PricingError):
            execute(f, p)


@pytest.mark.parametrize("heading", ["CNY/Kgs", "Previous QTY kgs", "CNY/Kgs Qty kgs"])
def test_rate_vs_order(tmp_path, heading):
    f, p = fixture(
        tmp_path,
        [["Item", "Qty/Kgs", heading], ["Nut", 20, 10]],
        dict(header=1, description="A", quantity="B", unit="kgs", rows=[[2, 2]]),
    )
    if heading == "CNY/Kgs":
        assert execute(f, p)["items"][0]["quantity"] == 20
    else:
        with pytest.raises(PricingError):
            execute(f, p)


@pytest.mark.parametrize(
    "total",
    [
        ["Total:", 5, 2, 1.5],
        ["Total:", 4, 2, 1.5],
        ["Total:", 5, 2, 1.6],
        ["Total:", 5, 2, "=SUM(D2:D3)"],
        ["M12", 5, 2, 1.5],
    ],
)
def test_verify_all_summary_measures(tmp_path, total):
    block = dict(header=1, description="A", quantity="D", unit="tons", rows=[[2, 3]])
    f, p = fixture(
        tmp_path,
        [["Size", "Cartons", "Pallets", "Qty tons"], ["M6", 2, 1, 0.5], ["M8", 3, 1, 1], total],
        block,
    )
    if total == ["Total:", 5, 2, 1.5]:
        assert execute(f, p)["reserved_and_total_rows"] == [4]
    else:
        with pytest.raises(PricingError):
            execute(f, p)


@pytest.mark.parametrize(
    "data",
    [
        [["Bolt M6", "520 pieces"]],
        [["Bolt M6", "520 pieces", "pack"]],
        [["Bolt M6", "520 pieces"], ["Nut", "80 pcs"]],
        [["MOQ", "520 pcs"]],
        [["Previous quantity", "520 pcs"]],
        [["Nut", "5.000 pcs"]],
        [["Bolt M6", "520 pairs"]],
        [["Nut", "0 pcs"]],
        [["Nut", "=520"]],
        [["Nut", "520 pcs per box"]],
        [["Nut", "25pcs 520 pcs"]],
    ],
)
def test_headerless_requires_exactly_two_literal_columns(tmp_path, data):
    block = dict(op="piece_text", description="A", quantity="B", unit="pcs", rows=[[1, 1]])
    f, p = fixture(tmp_path, data, block)
    if data == [["Bolt M6", "520 pieces"]]:
        assert execute(f, p)["items"][0]["quantity"] == 520
        with pytest.raises(PricingError):
            execute(f, p, expected_header="Order Qty")
    else:
        with pytest.raises(PricingError):
            execute(f, p)
