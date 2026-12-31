"""Differential and negative tests using synthetic data only."""

import itertools
import json
from pathlib import Path
import shutil
import sys
import subprocess
import time

from openpyxl import Workbook
import pytest

from trade_pipeline.understanding.rfq_mapping import execute, outline
from trade_pipeline.understanding.rfq_parts import validate_spans
from trade_pipeline.understanding.rfq_verify import verify
from trade_pipeline.models.amounts import PricingError


def run(tmp_path, rows, block):
    path = tmp_path / "s.xlsx"
    plan = tmp_path / "p.json"
    book = Workbook()
    for row in rows:
        book.active.append(row)
    book.save(path)
    obj = dict(version=2, sheet="Sheet", sha256=outline(path)["sha256"], blocks=[block])
    plan.write_text(json.dumps(obj))
    return execute(path, plan), obj, path.read_bytes()


def inline(n=1, **opts):
    return dict(op="parts", parts=n, column="A", rows=[[1, 1]], **opts)


def test_segments(tmp_path):
    text = "Washer M5 — 3 456 pcs. 螺母 M8 -89件"
    result, plan, data = run(tmp_path, [[text]], inline(2, grouping="space", separator="trim"))
    items = result["items"]
    assert result["review_only"] and [i["quantity"] for i in items] == [3456, 89]
    assert items[1]["description_raw"] == "螺母 M8"
    assert "".join(text[slice(*i["span"])] for i in items) == text
    for field, value in [
        ("quantity", 8),
        ("span", [2, len(text)]),
        ("quantity_span", [2, 4]),
        ("part", 3),
    ]:
        with pytest.raises(PricingError):
            verify(data, plan, [items[0], {**items[1], field: value}])


@pytest.mark.parametrize(
    "text,block",
    [
        ("M8 6 pcs M9 8pcs", inline()),
        ("A 15 pcs 9kg", inline()),
        ("A 2 pcs 8 pairs", inline(2)),
        ("M8 1,000 pcs", inline()),
        ("M6 12.55pcs", inline()),
        ("M8 3 450 pcs", inline()),
        ("M8 12pcs", inline(2)),
        ("M8 12pcs", inline(True)),
        ("M8 12pcs", inline(literal=2)),
        ("M8 MOQ 18pcs", inline()),
        ("M8 12piecesт", inline()),
        ("M5 2 pcs", {"pause": "unit"}),
        ("DIN 125 420 pcs", inline(grouping="space")),
        ("M8 12 pcs", {"pause": "unknown"}),
    ],
)
def test_decline(tmp_path, text, block):
    with pytest.raises(PricingError):
        run(tmp_path, [[text]], block)


def test_omission(tmp_path):
    with pytest.raises(PricingError):
        run(tmp_path, [["A 3 pcs"], ["B 9 шт. C 15 шт."]], inline())


def test_total(tmp_path):
    block = dict(op="kg_total", description="A", quantity="B", header=1, rows=[[2, 3]], unit="kgs")
    rows = [["Type", "需求重量（kg）"], ["M8", "500 kg"], ["M9", "1,200 kg"], ["合计", "1,700 kg"]]
    result, plan, data = run(tmp_path, rows, block)
    assert result["items"][1]["quantity"] == 1200 and result["verified_weight_totals"] == [4]
    result["items"][1]["quantity"] = 12
    with pytest.raises(PricingError):
        verify(data, plan, result["items"])
    for x, y in [
        ("500 kg", "1,800 kg"),
        ("1,000 kg", "2,200 kg"),
        ("2 kg", "=SUM(B2:B3)"),
        ("2 pieces", "1,202 kg"),
    ]:
        with pytest.raises(PricingError):
            run(tmp_path, [rows[0], ["M8", x], rows[2], ["Total", y]], block)


def test_rust_parity(tmp_path, capsys):
    rustc = shutil.which("rustc")
    if not rustc:
        pytest.skip("rustc not available for optional experiment")
    binary = tmp_path / "spans"
    source = Path(__file__).resolve().parents[1] / "experiments" / "rfq_spans.rs"
    subprocess.run([rustc, "--edition=2021", "-O", str(source), "-o", str(binary)], check=True)
    cases = list(itertools.product(range(5), repeat=5))
    payload = "".join(" ".join(map(str, t)) + "\n" for t in cases)
    start = time.perf_counter()
    expected = [str(int(validate_spans(n, [(a, b), (c, d)]))) for n, a, b, c, d in cases]
    middle = time.perf_counter()
    output = subprocess.run(
        [str(binary)], text=True, input=payload, capture_output=True, check=True
    )
    end = time.perf_counter()
    assert output.stdout.splitlines() == expected
    # A length n admits n-1 nonempty two-part partitions for n >= 2.
    assert expected.count("1") == sum(n - 1 for n in range(2, 5))
    with capsys.disabled():
        print(
            f"Span parity cases={len(cases)} python_inprocess_ms={(middle - start) * 1000:.2f} rust_cli_ms={(end - middle) * 1000:.2f}"
        )


def test_extra_column(tmp_path):
    with pytest.raises(PricingError):
        run(tmp_path, [["A 4 pcs", "B 2 pcs"]], inline())


def test_group_evidence(tmp_path):
    rows = [["Code", "Item", "Qty pcs"], [9, "DIN 1234", None], [78, "Nut M6 DIN 1234", 67]]
    b = dict(header=1, rows=[[3, 3]], description="B", quantity="C", unit="pcs", groups=[2])
    out, _, _ = run(tmp_path, rows, b)
    assert out["group_evidence"] == [dict(cell="B2", label="DIN 1234", first_detail=3)]
    for label in ("M 6", "1234", "ISO 1234"):
        rows[1][1] = label
        if label == "ISO 1234":
            with pytest.raises(PricingError):
                run(tmp_path, rows, b)
        else:
            assert run(tmp_path, rows, b)[0]["items"][0]["quantity"] == 67
    for group in (
        [9, "DIN 1234", 7],
        [9, "M8", None],
        [9, "DIN 2345", None],
        [9, "8", None],
        [9, "Subtotal", None],
        [9, "DIN 1234", "=1+2"],
    ):
        with pytest.raises(PricingError):
            run(tmp_path, [rows[0], group, rows[2]], b)
    with pytest.raises(PricingError):
        run(tmp_path, [["Weight", "Item", "Qty pcs"], [8, "DIN 1234", None], rows[2]], b)


@pytest.mark.parametrize("unit", ["pcs", "kgs"])
def test_external_intent(tmp_path, monkeypatch, capsys, unit):
    from trade_pipeline.pipeline.main import main

    b = dict(header=1, description="A", quantity="B", unit="pcs", rows=[[2, 2]])
    run(tmp_path, [["Item", "Qty pcs", "Qty kg"], ["Washer", 900, 2]], b)
    args = [
        "trade-pipeline",
        "--review-rfq",
        "--input",
        str(tmp_path / "s.xlsx"),
        "--rfq-plan",
        str(tmp_path / "p.json"),
        "--expected-unit",
        unit,
    ]
    monkeypatch.setattr(sys, "argv", args)
    if unit == "pcs":
        main()
        assert json.loads(capsys.readouterr().out)["items"][0]["quantity"] == 900
    else:
        with pytest.raises(SystemExit):
            main()
        assert not capsys.readouterr().out
    with pytest.raises(PricingError):
        run(tmp_path, [["Item", "Qty pcs"], ["Nut", 90]], {**b, "expected_unit": "pcs"})


def test_inference_not_evidence():
    from trade_pipeline.understanding.rfq_verify import check_requested_unit

    with pytest.raises(PricingError):
        check_requested_unit({"items": [dict(unit="pcs", unit_inferred=True)]}, "pcs")
