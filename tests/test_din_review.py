from hashlib import sha256
import json
import sys

import pytest
from openpyxl import Workbook

from trade_pipeline.validation.din_review import main, run_plan

META = dict(order="test", currency="USD", unit="pcs")


def _plan(root, role, rows, *, hidden=False):
    wb = Workbook()
    ws = wb.active
    ws.title = role
    for row in rows:
        ws.append(row)
    ws.row_dimensions[2].hidden = hidden
    path = root / f"{role}.xlsx"
    wb.save(path)
    wb.close()
    cols = dict(desc="A", qty="B", kg="C")
    p = dict(
        file=path.name,
        sha256=sha256(path.read_bytes()).hexdigest(),
        sheet=role,
        first=1,
        last=len(rows),
        cols=cols,
    )
    if role in ("pi", "ci"):
        p["basis"] = "MPCS"
        cols.update(price="D", amount="E")
    return p


def test_rfq_pending_pitch_and_form(tmp_path, monkeypatch, capsys):
    p = _plan(
        tmp_path,
        "rfq",
        [
            ["DIN 935"],
            ["М30х2,0", 10, 5],
            ["M30x1.5", 20, 8],
            ["M16"],
            ["DIN 440"],
            ["FROM R"],
            ["d 6,6", 80, 2],
            ["FORM V"],
            ["d11 (М10)", 80, 3],
        ],
    )
    file = tmp_path / "plan.json"
    file.write_text(json.dumps(dict(**META, rfq=p)))
    monkeypatch.setattr(sys, "argv", ["din_review", str(file)])
    assert main() == 1
    doc = json.loads(capsys.readouterr().out)["rfq"]
    assert [it["sku"] for it in doc["lines"]] == [
        "935 M30X2",
        "935 M30X1.5",
        "440R D6.6",
        "440V D11(M10)",
    ]
    assert doc["pending"][0]["sku"] == "935 M16"
    assert doc["notes"]


def test_split_pl_does_not_net_away_opposite_deltas(tmp_path):
    rows = [
        ["DIN 433"],
        ["M6", 100, 2, 30, 3],
        ["M8", 200, 6, 30, 6],
        ["TOTAL:", None, 8, "USD", 9],
    ]
    plan = dict(**META)
    for k in ("pi", "ci"):
        plan[k] = dict(_plan(tmp_path, k, rows), derive_qty=True)
    plan["pl"] = _plan(
        tmp_path,
        "pl",
        [["DIN 433"], ["M6", 40, 1], ["M8", 190, 5], ["M6", 70, 2], ["TOTAL:", 300, 8]],
    )
    result = run_plan(tmp_path, plan)
    assert result["review_only"]
    assert result["counts"] == dict(pi=2, ci=2, pl=2)
    assert sorted(x["delta"] for x in result["issues"]) == ["-1", "-10", "1", "10"]
    assert len(result["issues"][0]["sources"][1]) == 2


@pytest.mark.parametrize(
    "mode",
    [
        "hidden",
        "duplicate",
        "missing_cache",
        "missing_desc",
        "zero",
        "version",
        "wrong_group",
        "columns",
        "partial",
    ],
)
def test_ambiguous_inputs_stop(tmp_path, mode):
    rows = [["DIN 433"], ["M6", 100, 2]]
    rows.append(
        {
            "duplicate": ["M6", 200, 4],
            "missing_cache": ["M8", "=1", 4],
            "missing_desc": [None, 20, 4],
            "zero": ["M8", 0, 0],
            "wrong_group": ["M8 DIN 440", 5, 2],
            "partial": ["M8", 20, None],
        }.get(mode, ["M8", 200, 4])
    )
    p = _plan(tmp_path, "rfq", rows, hidden=mode == "hidden")
    if mode == "version":
        p["sha256"] = "stale"
    if mode == "columns":
        p["cols"]["kg"] = "B"
    with pytest.raises(ValueError):
        run_plan(tmp_path, dict(**META, rfq=p))


def test_kg_preview(tmp_path):
    p = _plan(tmp_path, "rfq", [["DIN 125"], ["М3", 1.5]])
    p["cols"]["kg"] = "B"
    report = run_plan(tmp_path, dict(META, unit="kg", rfq=p))
    assert report["rfq"]["lines"][0]["kg"] == 1.5


def test_cache_dust_at_half_cent_preserves_price_precision(tmp_path):
    rows = [
        ["DIN 125"],
        ["M8", 5000, 4, 2.895, 14.474999999999998],
        ["M10", 1000, 2, 7.123456789123, 7.123456789123],
        ["TOTAL:", 6000, 6, "USD", 21.598456789123],
    ]
    plan = dict(
        **META,
        pi=_plan(tmp_path, "pi", rows),
        ci=_plan(tmp_path, "ci", rows),
        pl=_plan(
            tmp_path, "pl", [["DIN 125"], ["M8", 5000, 4], ["M10", 1000, 2], ["TOTAL:", 6000, 6]]
        ),
    )
    result = run_plan(tmp_path, plan)
    assert result["issues"] == []
    assert result["records"]["pi"]["lines"][1]["price"] == 7.123456789123
