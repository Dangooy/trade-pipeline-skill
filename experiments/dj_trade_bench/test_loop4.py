import json
import pytest
from openpyxl import Workbook
import loop4 as L
from headers4 import extended
from trade_pipeline.pipeline.review_quote import prepare


def fixture(tmp_path, change=None):
    w = Workbook()
    s = w.active
    s.append(
        [
            None,
            "Code",
            "Item",
            "Packing, pcs",
            "Weight, kgs",
            "Kind Of Nut",
            "QTT, pcs",
            "QTT, kgs",
            "Seller",
        ]
    )
    s.append([None, "Company Information", None, "Customer Information"])
    s.append(
        [
            None,
            121,
            "DIN 723",
            None,
            None,
            None,
            None,
            None,
            "FOB Price/1000 pcs",
            "Summ, CNY",
        ]
    )
    s.append([None, "A", "Nut M10 DIN 723", 100, 0.1, 1, 500, 50])
    s.append([None, "B", "Nut M12 DIN 723", 100, 0.2, 1, 500, 100])
    if change:
        change(s)
    x = tmp_path / "x.xlsx"
    w.save(x)
    b = dict(
        header=1,
        quantity="G",
        description="C",
        unit="pcs",
        groups=[3],
        context="C3",
        rows=[[4, 5]],
    )
    p = dict(version=2, sha256=L.sha(x.read_bytes()), sheet="Sheet", blocks=[b])
    plan = tmp_path / "p.json"
    L.save(plan, p)
    return x, plan


def test_valid(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    x, p = fixture(tmp_path)
    with extended():
        assert prepare(x, p, "pcs")["pricing_headers"][-1]["modes"] == ["MPCS"]
    with pytest.raises(ValueError):
        prepare(x, p, "pcs")


@pytest.mark.parametrize(
    "ref,value",
    [
        ("G3", 34),
        ("G2", 22),
        ("C5", "Nut M12 DIN 724"),
        ("H5", 98),
        ("J3", "Summ, USD"),
        ("C4", "=1"),
        ("I3", "FOB Price/pc"),
        ("B2", "New Qty 35 pcs"),
        ("G6", 501),
    ],
)
def test_reject(tmp_path, ref, value):
    x, p = fixture(tmp_path, lambda w: w.__setitem__(ref, value))
    with extended(), pytest.raises(ValueError):
        prepare(x, p, "pcs")


def test_repeat(tmp_path, monkeypatch):
    x, p = fixture(tmp_path)
    monkeypatch.setattr(
        L,
        "test_one",
        lambda a, b, c, d: c.mkdir() or {"stage": "preview", "error": "bad"},
    )
    assert (
        len(
            L.loop(
                x, json.loads(p.read_text()), tmp_path / "run", {}, lambda *_: "parents"
            )
        )
        == 1
    )
    with pytest.raises(FileExistsError):
        L.loop(x, json.loads(p.read_text()), tmp_path / "run", {})


def test_digest(tmp_path):
    x, p = fixture(tmp_path)
    x.write_bytes(x.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="source changed"):
        L.loop(x, json.loads(p.read_text()), tmp_path / "run", {}, preflight=False)


@pytest.mark.parametrize(
    "wrong", [None, "Шплинт 1,5х20 zn DIN 92", "Шплинт 1,2х20 zn DIN 93"]
)
def test_pin(tmp_path, monkeypatch, wrong):
    monkeypatch.setenv("HOME", str(tmp_path))
    w = Workbook()
    s = w.active
    for r in [
        ("code", "Item", "QTT, pcs"),
        (None, "DIN 92 Шплинты разводные"),
        (None, "d 1,2 x"),
        ("b", wrong or "Шплинт 1,2х20 zn DIN 92", 100),
    ]:
        s.append(r)
    x = tmp_path / "p.xlsx"
    w.save(x)
    p = tmp_path / "p.json"
    L.save(
        p,
        dict(
            version=2,
            sheet="Sheet",
            sha256=L.sha(x.read_bytes()),
            blocks=[
                dict(
                    header=1,
                    description="B",
                    quantity="C",
                    unit="pcs",
                    rows=[[4, 4]],
                    groups=[2, 3],
                    context="B3",
                )
            ],
        ),
    )
    with extended():
        if wrong:
            with pytest.raises(ValueError):
                prepare(x, p, "pcs")
        else:
            assert prepare(x, p, "pcs")["preview"]["items"][0]["quantity"] == 100


@pytest.mark.parametrize("total", [0, 1, "=0"])
def test_zero(tmp_path, monkeypatch, total):
    monkeypatch.setenv("HOME", str(tmp_path))
    w = Workbook()
    s = w.active
    for r in [
        ("Item / size", "Unit", "Total Qty,Kgs", "Цена CNY/кг", "Итого CNY"),
        ("DIN 723 ZINC PLATED",),
        ("M5", "Kgs", 10, None, 0),
        ("M6", "Kgs", None, None, 0),
        ("TOTAL", None, 10, None, total),
    ]:
        s.append(r)
    x = tmp_path / "p.xlsx"
    w.save(x)
    p = tmp_path / "p.json"
    L.save(
        p,
        L.revise(
            x,
            dict(
                version=2,
                sheet="Sheet",
                sha256=L.sha(x.read_bytes()),
                blocks=[{"pause": "missing"}],
            ),
            "schedule",
        ),
    )
    with extended():
        if total == 0:
            assert L.execute(x, p)["blank_quantities"][0]["quantity_cell"] == "C4"
        else:
            with pytest.raises(ValueError):
                L.execute(x, p)
        with pytest.raises(ValueError):
            prepare(x, p, "kgs")
