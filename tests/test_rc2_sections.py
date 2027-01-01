"""Only fabricated workbooks."""

import json
import hashlib
from pathlib import Path
from copy import deepcopy
import pytest
from openpyxl import Workbook
from trade_pipeline.understanding.rfq_mapping import verified_mapping
from trade_pipeline.models.amounts import PricingError


def run(tmp_path, rows, blocks, hide=None):
    f = tmp_path / "input.xlsx"
    book = Workbook()
    for row in rows:
        book.active.append(row)
    if hide:
        book.active.row_dimensions[hide].hidden = True
    book.save(f)
    p = tmp_path / "plan.json"
    p.write_text(
        json.dumps(
            dict(
                version=2,
                sheet="Sheet",
                sha256=hashlib.sha256(f.read_bytes()).hexdigest(),
                blocks=blocks,
            )
        )
    )
    return verified_mapping(f, p, expected_unit="pcs", expected_header=None)


def block(start, end, groups, quantity="B"):
    return dict(
        description="A",
        quantity=quantity,
        header=1,
        unit="pcs",
        context="A" + str(start - 1),
        rows=[[start, end]],
        groups=groups,
    )


def test_pins(tmp_path):
    rows = [
        ["Item", "Qty pcs"],
        ["DIN 99 Шплинты разводные"],
        ["d 2,5 x"],
        ["Шплинт 2.5х20 DIN 99", 4],
        ["d 3 x"],
        ["Шплинт 3x10 DIN 99", 2],
    ]
    blocks = [block(4, 4, [2, 3]), block(6, 6, [5])]
    assert run(tmp_path, rows, blocks)["preview"]["group_evidence"][-1]["parent"] == "A2"
    for row, val in [
        (4, ["d 3 x", 1]),
        (5, ["Шплинт 2x10 DIN 99", 2]),
        (5, ["Шплинт 3x10 DIN 991", 2]),
        (1, ["DIN 98 Шплинты разводные"]),
    ]:
        bad = deepcopy(rows)
        bad[row] = val
        with pytest.raises(PricingError):
            run(tmp_path, bad, blocks)
    with pytest.raises(PricingError):
        run(tmp_path, rows, blocks, 2)


def test_mixed(tmp_path):
    rows = [
        ["Item", "QTT, pcs", "Weight, kgs", "QTT, kgs", "Kind of Nut"],
        ["DIN 777", None, None, None, None, "FOB Price/1000 pcs", "Summ, CNY"],
        ["Nut M5 DIN 777", 2, 0.1, 0.2, 1],
        ["Fine"],
        ["Nut M6x1 DIN 777", 4, 0.2, 0.8, 1],
        ["NOTE", None],
    ]
    blocks = [block(3, 3, [2]), block(5, 5, [4])]
    result = run(tmp_path, rows, blocks)
    assert result["pricing_headers"][-1]["modes"] == ["MPCS"]
    assert result["preview"]["reserved_and_total_rows"] == [6]
    for i, j, value in [
        (1, 1, 1),
        (1, 6, "Summ, EUR"),
        (4, 0, "Nut M6 DIN 777"),
        (4, 0, "Nut M6x1 DIN 778"),
        (4, 3, 12),
        (5, 1, 30),
    ]:
        bad = deepcopy(rows)
        bad[i][j] = value
        with pytest.raises(PricingError):
            run(tmp_path, bad, blocks)


def test_later_conflict(tmp_path):
    with pytest.raises(PricingError, match="标准号与分组冲突"):
        run(
            tmp_path,
            [["Item", "Qty pcs"], ["DIN 123"], ["DIN 123 Nut", 10], ["ISO 456 Nut", 20]],
            [block(3, 4, [2])],
        )


def test_repair(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from experiments.trade_bench.repair import admit, loop, unchanged

    f = tmp_path / "in"
    f.write_bytes(b"fixture")
    digest = hashlib.sha256(f.read_bytes()).hexdigest()
    plan = dict(sha256=digest, blocks=[block(4, 4, [3])])
    edited = deepcopy(plan)
    edited["blocks"][0]["groups"] = [2, 3]
    event = dict(source=digest, error="分组缺少父标题", stage="preview")
    for bad in [plan, dict(edited, sheet="other"), dict(edited, blocks=[block(4, 5, [2, 3])])]:
        with pytest.raises(PricingError):
            admit(f, [plan], event, bad)
    for reason in ["件重冲突", "空量规格", "AI 请求复核"]:
        with pytest.raises(PricingError):
            admit(f, [plan], dict(event, error=reason), edited)
    with pytest.raises(PricingError):
        unchanged([{"quantity": 1}], [{"quantity": 2}])
    history, events = loop(
        f,
        plan,
        lambda src, p: event if p == plan else dict(source=digest, stage="validated"),
        lambda *_: edited,
    )
    assert history == [plan, edited] and len(events) == 2
    with pytest.raises(PricingError):
        admit(f, [plan, edited, edited], event, edited)
    f.write_bytes(b"changed")
    with pytest.raises(PricingError):
        admit(f, [plan], event, edited)


def test_separator(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from experiments.trade_bench.scoring import display_only

    row = dict(
        source_row=1, quantity=5, unit="pcs", description_raw="A-10", source_fragment="A-10 — "
    )
    score = dict(state="mismatch", issues={"description": 1})
    truth = [(1, "A-10 —", 5, "pcs", "")]
    assert display_only(truth, [row], score)
    for override in [
        dict(description_raw="A10"),
        dict(source_fragment=""),
        dict(quantity=50),
        dict(unit="kgs"),
    ]:
        assert not display_only(truth, [dict(row, **override)], score)


def test_legend(tmp_path):
    rows = [
        [
            None,
            "Code",
            "Item",
            "Packing, pcs",
            "Weight, kgs",
            "Kind Of Nut",
            "QTT, pcs",
            "QTT, kgs",
        ],
        [None, "Company Information", None, "Customer Information"],
        [None, 123, "DIN 777", None, None, None, None, None, "FOB Price/1000 pcs", "Summ, CNY"],
        [None, 42, "Nut M5 DIN 777", 10, 0.1, 1, 2, 0.2],
        [None, "Packaging Specifications:", "Bulk carton"],
        [None, None, 777],
        [None, "KIND 1"],
    ]
    b = dict(
        header=1, description="C", quantity="G", unit="pcs", context="C3", groups=[3], rows=[[4, 4]]
    )
    result = run(tmp_path, rows, [b])
    assert result["preview"]["reserved_and_total_rows"] == [2, 5, 6, 7]
    for i, j, v in [(6, 1, "KIND 2"), (5, 2, 778), (4, 2, "Extra DIN 888"), (2, 1, "=A1")]:
        bad = deepcopy(rows)
        bad[i][j] = v
        with pytest.raises(PricingError):
            run(tmp_path, bad, [b])


def test_old_snapshot_requires_recheck(tmp_path):
    from trade_pipeline.pipeline.review_gate import recheck

    with pytest.raises(PricingError):
        recheck(tmp_path, dict(decision_sha256=None, source_sha256="0" * 64))
