"""Synthetic boundary tests only."""

import json
from hashlib import sha256
import pytest
from openpyxl import Workbook
from trade_pipeline.understanding.rfq_mapping import execute
from trade_pipeline.models.amounts import PricingError


def run(tmp_path, rows, block):
    src = tmp_path / "test.xlsx"
    b = Workbook()
    for row in rows:
        b.active.append(row)
    b.save(src)
    plan = tmp_path / "test.json"
    plan.write_text(
        json.dumps(
            dict(
                version=2,
                sha256=sha256(src.read_bytes()).hexdigest(),
                sheet="Sheet",
                blocks=[block],
            )
        )
    )
    return execute(src, plan)["items"]


B = dict(header=1, description="A", quantity="B", unit="pcs", rows=[[2, 2]])


@pytest.mark.parametrize("t", ["EUR / 1000 pcs", "usd/1000pcs", "CNY/1000PCS"])
def test_valid_rate(tmp_path, t):
    assert run(tmp_path, [["Item", "Order Qty (pcs)", t], ["Part", 100]], B)[0]["quantity"] == 100


@pytest.mark.parametrize("t", ["ABC/1000pcs", "1000 pcs", "XYZ /1000 pcs", "EUR/2000pcs"])
def test_unknown_rate(tmp_path, t):
    with pytest.raises(PricingError):
        run(tmp_path, [["Item", "Order Qty (pcs)", t], ["Part", 100]], B)


@pytest.mark.parametrize("extra", ["USD/1000pcs", "1000 pcs"])
def test_not_header(tmp_path, extra):
    with pytest.raises(PricingError):
        run(
            tmp_path,
            [["Item", "Order Qty (pcs)", "EUR/1000pcs"], ["Part", 100], [None, None, extra]],
            B,
        )


def test_suffix(tmp_path):
    block = dict(op="parts", parts=1, column="A", rows=[[1, 1]], separator="trim")
    values = [["Bolt ISO 4321-23 567pcs"]]
    assert run(tmp_path, values, block)[0]["quantity"] == 567
    block["grouping"] = "space"
    with pytest.raises(PricingError, match="后缀"):
        run(tmp_path, values, block)
    assert run(tmp_path, [["Nut 7mm 2 567 pcs"]], block)[0]["quantity"] == 2567


def test_separate_tools(tmp_path, monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from experiments import rfq_archive, tool_eval

    src = tmp_path / "test.xlsx"
    Workbook().save(src)
    assert rfq_archive.book(src) == sha256(src.read_bytes()).hexdigest()
    assert callable(rfq_archive.check)
    assert tool_eval.metrics([], {})["calls"] == 0
    assert tool_eval.same(1, 1)


@pytest.mark.parametrize("weight", [2, 0, 20, "=1+1"])
def test_weight_gate(tmp_path, monkeypatch, weight):
    from trade_pipeline.pipeline import review_quote as bridge

    monkeypatch.setattr(bridge, "_store", lambda: tmp_path / "private")
    src = tmp_path / "test.xlsx"
    rows = [["Item", "Qty pcs", "Weight kg/pc.", "QTT, kgs"], ["Nut", 100, 0.02, weight]]
    if isinstance(weight, str):
        with pytest.raises(PricingError):
            run(tmp_path, rows, B)
        return
    run(tmp_path, rows, B)
    plan = tmp_path / "test.json"
    if weight != 2:
        with pytest.raises(PricingError, match="件重冲突"):
            bridge.prepare(src, plan, "pcs")
        return
    result = bridge.prepare(src, plan, "pcs")
    path = bridge._store() / "decisions" / (result["source_sha256"] + ".json")
    path.parent.mkdir()
    path.write_text('{"decision":"CONFLICT"}')
    with pytest.raises(PricingError, match="冲突"):
        bridge.prepare(src, plan, "pcs")
    with pytest.raises(PricingError, match="冲突"):
        bridge._load(src, result["review_id"])
    with pytest.raises(PricingError, match="冲突"):
        from types import SimpleNamespace

        evidence = dict(
            review_id=result["review_id"],
            record={k: v for k, v in result.items() if k != "review_id"},
        )
        model = SimpleNamespace(meta=SimpleNamespace(rfq_evidence=evidence))
        bridge.check_mapped_rows(model, None, {})


def test_price_conflict(tmp_path, monkeypatch):
    from trade_pipeline.pipeline import review_quote as bridge

    monkeypatch.setattr(bridge, "_store", lambda: tmp_path / "private")
    run(tmp_path, [["Item", "Qty pcs", "USD/1000pcs", "EUR/1000pcs"], ["Nut", 100]], B)
    with pytest.raises(PricingError, match="计价表头冲突"):
        bridge.prepare(tmp_path / "test.xlsx", tmp_path / "test.json", "pcs")
