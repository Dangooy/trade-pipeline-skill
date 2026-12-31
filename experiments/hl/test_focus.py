"""Synthetic, private offline tests; no real customer records."""

import json
from copy import deepcopy
import pytest
from openpyxl import Workbook
from focus import focus, evaluate, propose, sha


def sample(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    f = tmp_path / "only.xlsx"
    wb = Workbook()
    wb.active.append(["Description", "Order Qty (pcs)"])
    wb.active.append(["Washer M10", 145])
    wb.save(f)
    plan = tmp_path / "demo.json"
    plan.write_text(json.dumps(propose(f), sort_keys=True, ensure_ascii=False))
    b = evaluate(f, plan)
    assert b.get("ready")
    return f, dict(
        input=sha(f.read_bytes()),
        A=deepcopy(b),
        B=b,
        source_status="MAPPED",
        release=False,
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("unit", "kgs"),
        ("quantity", 1234),
        ("source_row", 3),
        ("quantity_cell", "D2"),
        ("description_raw", "changed"),
        ("group", "other"),
    ],
)
def test_disagreement(tmp_path, monkeypatch, field, value):
    f, record = sample(tmp_path, monkeypatch)
    record["A"]["items"][0][field] = value
    old = deepcopy(record)
    r, b = focus(f, record, tmp_path / "log")
    assert r["status"] == "ambiguous" and r["needs_review"] and r["release"] is False
    assert record == old and b == old["B"]
    assert r["question"]["disputes"][0]["fields"] == [field]
    assert r["question"]["choices"] == ["hold"]


@pytest.mark.parametrize(
    "action", ["replace", "adjacent", "parent", {"quantity": 12}, None]
)
def test_invalid_action(tmp_path, monkeypatch, action):
    f, record = sample(tmp_path, monkeypatch)
    q, _ = focus(f, record, tmp_path / "q", question_only=True)
    with pytest.raises(ValueError, match="forbidden"):
        focus(f, record, tmp_path / "bad", dict(ticket=q["ticket"], action=action))


def test_unmodified(tmp_path, monkeypatch):
    f, record = sample(tmp_path, monkeypatch)
    q, _ = focus(f, record, tmp_path / "q", question_only=True)
    with pytest.raises(ValueError, match="wrong ticket"):
        focus(
            f,
            record,
            tmp_path / "bad",
            dict(ticket=q["ticket"], action="hold", quantity=144),
        )
    with pytest.raises(FileExistsError):
        focus(f, record, tmp_path / "q")
    record["source_status"] = "HOLD"
    with pytest.raises(ValueError, match="wrong ticket"):
        focus(f, record, tmp_path / "stale", dict(ticket=q["ticket"], action="hold"))
    r, _ = focus(f, record, tmp_path / "hold")
    assert r["needs_review"] and not r["release"] and r["status"] == "original_hold"
    record["B"]["items"][0]["quantity"] += 1
    with pytest.raises(ValueError, match="frozen B differs"):
        focus(f, record, tmp_path / "bad2")
    f.write_bytes(f.read_bytes() + b" ")
    with pytest.raises(ValueError, match="wrong workbook"):
        focus(f, record, tmp_path / "bad3")


def test_explicit_hold(tmp_path, monkeypatch):
    f, record = sample(tmp_path, monkeypatch)
    q, _ = focus(f, record, tmp_path / "q", question_only=True)
    r, _ = focus(f, record, tmp_path / "out", dict(ticket=q["ticket"], action="hold"))
    assert r["needs_review"] and r["status"] == "reviewer_hold" and r["technical_ready"]
