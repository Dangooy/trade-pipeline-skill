"""All records fictional. The audit is independent of document creation."""

from copy import deepcopy
import json
import sys

import pytest
from trade_pipeline.validation.shipment_review import review, main


@pytest.fixture
def case():
    rows = [
        dict(sku=key, qty=q, kg=kg, price=100, basis="MPCS", amount=q / 10, ref=addr)
        for key, q, kg, addr in [("A", 300, 6, "D1"), ("B", 100, 4, "D2")]
    ]
    record = dict(order="demo", unit="pcs", currency="CNY", qty=400, kg=10, total=40, lines=rows)
    return dict(
        order="demo",
        unit="pcs",
        currency="CNY",
        pi=record,
        ci=deepcopy(record),
        pl=dict(
            order="demo",
            unit="pcs",
            qty=400,
            kg=10,
            lines=[
                dict(sku="B", ref="F1", qty=100, kg=4),
                dict(sku="A", ref="F2", qty=175, kg=3),
                dict(sku="A", ref="F3", qty=125, kg=3),
            ],
        ),
    )


def test_split_across_pallets(case):
    result = review(case)
    assert result["review_only"] and not result["issues"]
    assert result["counts"]["pl"] == 2


def test_same_total_different_skus(case):
    a, b, _ = case["pl"]["lines"]
    a["qty"] += 15
    b["qty"] -= 15
    report = review(case)["issues"]
    assert [(i["kind"], i["delta"]) for i in report] == [("ci_pl_qty", "-15"), ("ci_pl_qty", "15")]
    assert report[0]["sources"][1] == ["F2", "F3"]


def test_different_stage_and_wrong_extended_price(case):
    case["ci"]["lines"][0]["qty"] = 299
    case["pi"]["total"] = 39
    assert {i["kind"] for i in review(case)["issues"]} == {
        "pi_ci_qty",
        "ci_pl_qty",
        "total_amount",
        "total_qty",
        "line_amount",
    }


def test_price_and_weight(case):
    case["ci"]["lines"][1].update(kg=5, price=101)
    kinds = {i["kind"] for i in review(case)["issues"]}
    assert kinds == {"total_kg", "pi_ci_price", "ci_pl_kg", "line_amount"}


def test_missing_sku(case):
    case["pl"]["lines"][0]["sku"] = "C"
    assert [i["doc"] for i in review(case)["issues"]] == ["pl", "ci"]


@pytest.mark.parametrize(
    "change",
    [
        {"qty": None},
        {"qty": 0},
        {"qty": 0.1},
        {"kg": "NaN"},
        {"kg": "Infinity"},
        {"price": "free"},
        {"ref": "D2"},
        {"sku": "B"},
        {"basis": "KG"},
        {"amount": True},
    ],
)
def test_incomplete_input(case, change):
    case["pi"]["lines"][0].update(change)
    with pytest.raises(ValueError):
        review(case)


@pytest.mark.parametrize(
    "field,value", [("order", "other"), ("unit", "kg"), ("currency", "USD"), ("lines", [])]
)
def test_mixed_documents(case, field, value):
    case["ci"][field] = value
    with pytest.raises(ValueError):
        review(case)


def test_weight_based_order(case):
    case["unit"] = "kg"
    for doc in ("pi", "ci", "pl"):
        case[doc].update(unit="kg", qty=10, total=10)
        for row in case[doc]["lines"]:
            row.update(qty=row["kg"], amount=row["kg"], price=1, basis="KG")
    assert not review(case)["issues"]
    case["pl"]["lines"][0]["qty"] = 1
    with pytest.raises(ValueError):
        review(case)


def test_cli(case, monkeypatch, tmp_path, capsys):
    f = tmp_path / "docs.json"
    monkeypatch.setattr(sys, "argv", ["review", str(f)])
    f.write_text(json.dumps(case))
    assert main() == 0 and json.loads(capsys.readouterr().out)["review_only"]
    case["pl"]["qty"] = 100
    f.write_text(json.dumps(case))
    assert main() == 1
    f.write_text("{}")
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2


def test_duplicate_key_rejected(monkeypatch, tmp_path):
    f = tmp_path / "docs.json"
    f.write_text('{"pi":{},"pi":{}}')
    monkeypatch.setattr(sys, "argv", ["review", str(f)])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2


def test_holdback_must_exclude_receiving_shortage(case):
    case["pi"]["lines"][0].update(qty=350, amount=35)
    case["pi"].update(qty=450, total=45)
    case["receipts"] = [dict(sku="A", ref="intake!E3", received=280, short=20, pending=50)]
    assert [r["kind"] for r in review(case)["issues"]] == ["pi_ci_qty"]
    case["receipts"][0].update(pending=70)
    error = review(case)["issues"][-1]
    assert error["kind"] == "receipt_split" and error["excess_vs_order"] == "20"


def test_partial_receipt_unknown_is_not_zero(case):
    case["receipts"] = [dict(sku="B", ref="intake!E5", received=100, short=0, pending=0)]
    assert not review(case)["issues"]
    case["receipts"][0].pop("short")
    with pytest.raises(ValueError):
        review(case)
