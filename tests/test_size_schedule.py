"""Fictional sizes, packing, dimensions and negative controls."""

import json

import pytest
from openpyxl import Workbook
from trade_pipeline.models.amounts import PricingError
from trade_pipeline.pipeline.review_quote import prepare
from trade_pipeline.understanding.rfq_mapping import snapshot, execute


def sample(tmp_path, mutate=None, tons=False):
    book = Workbook()
    w = book.active
    if tons:
        rows = [
            ["Size", "Cartons", "Pallets", "Qty, tons", "FOB price for 1TON in USD"],
            ["DIN777 ZP"],
            ["M7", 40, 1, 1.25],
            ["M9"],
            ["M10", 40, 1, 2],
            ["TOTAL", 80, 2, 3.25],
        ]
    else:
        rows = [
            ["Item / size", "Unit", "Total Qty,Kgs", "Цена CNY/кг", "Итого CNY"],
            ["DIN 777 ZINC PLATED", None, None, None, None, "d1"],
            [None] * 5 + ["min", "max"],
            ["М7", "Kgs", 250, None, 0, 7.1, 7.3],
            ["М8", "Kgs", None, None, 0, 8.1, 8.3],
            ["М9", "Kgs", 500, None, 0, 9.1, 9.3],
            ["TOTAL", None, 750],
        ]
    for row in rows:
        w.append(row)
    block = dict(
        header=1,
        description="A",
        quantity="C",
        unit="kgs",
        unit_column="B",
        context="A2",
        rows=[[4, 4], [6, 6]],
        schedule_total="C7",
    )
    if tons:
        block.pop("unit_column")
        block.update(quantity="D", unit="tons", schedule_total="D6", rows=[[3, 3], [5, 5]])
    if mutate:
        mutate(w, block)
    src = tmp_path / "size.xlsx"
    book.save(src)
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps(dict(version=2, sha256=snapshot(src)[1], sheet="Sheet", blocks=[block]))
    )
    return src, plan


def test_blank_is_not_zero(tmp_path, monkeypatch):
    monkeypatch.setattr("trade_pipeline.pipeline.review_quote._store", lambda: tmp_path / "private")
    src, p = sample(tmp_path)
    r = execute(src, p, expected_unit="kgs")
    assert r["filled_total"] == "750" and r["blank_quantities"][0]["quantity_cell"] == "C5"
    assert [i["description_raw"] for i in r["items"]] == ["М7", "М9"]
    assert all(i["standard"] == "DIN 777" for i in r["items"])
    for confirmed in (None, "C4", "C5,C7", "C5,C5"):
        with pytest.raises(PricingError):
            prepare(src, p, "kgs", confirmed_blanks=confirmed)
    from trade_pipeline.pipeline.review_quote import _load
    from hashlib import sha256

    with pytest.raises(PricingError, match="独立确认"):
        prepare(src, p, "kgs", confirmed_blanks="C5")
    root = tmp_path / "private" / "decisions"
    root.mkdir(parents=True)
    source = snapshot(src)[1]
    path = root / (source + ".json")
    evidence = dict(
        source_sha256=source,
        plan_sha256=sha256(p.read_bytes()).hexdigest(),
        sheet=r["sheet"],
        cells=["C5"],
        reviewer="test",
        evidence_ref="fixture",
        confirmed_at="2025-01-01T12:00:00+08:00",
        decision="EXCLUDE_BLANKS",
    )
    for key, bad in [
        ("decision", "HOLD"),
        ("decision", "CONFLICT"),
        ("sheet", "other"),
        ("plan_sha256", "wrong"),
        ("cells", ["C4"]),
        ("reviewer", " "),
        ("confirmed_at", "2025-01-01"),
        ("source_sha256", "other"),
        ("evidence_ref", ""),
    ]:
        path.write_text(json.dumps({**evidence, key: bad}))
        with pytest.raises(PricingError):
            prepare(src, p, "kgs", confirmed_blanks="C5")
    path.write_text(json.dumps(evidence))
    receipt = prepare(src, p, "kgs", confirmed_blanks="C5")
    assert receipt["confirmed_exclusions"] == ["C5"]
    _load(src, receipt["review_id"])
    for change in [dict(decision="CONFLICT"), dict(evidence_ref="new")]:
        path.write_text(json.dumps({**evidence, **change}))
        with pytest.raises(PricingError):
            _load(src, receipt["review_id"])
    path.unlink()
    with pytest.raises(PricingError):
        _load(src, receipt["review_id"])
    assert execute(*sample(tmp_path, tons=True))["filled_total"] == "3.25"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda w, b: w.__setitem__("C5", 1),
        lambda w, b: w.__setitem__("C7", 900),
        lambda w, b: w.__setitem__("C7", "=SUM(C4:C6)"),
        lambda w, b: w.__setitem__("G5", "250 pcs"),
        lambda w, b: w.__setitem__("D5", 99),
        lambda w, b: w.__setitem__("B5", "pcs"),
        lambda w, b: w.__setitem__("C8", 30),
        lambda w, b: w.__setitem__("H4", 2000),
        lambda w, b: setattr(w.row_dimensions[5], "hidden", True),
        lambda w, b: b.update(rows=[[4, 4]]),
        lambda w, b: b.update(context="A4"),
        lambda w, b: b.update(schedule_total="C6"),
    ],
)
def test_schedule_stops_before_quote(tmp_path, mutate):
    with pytest.raises(PricingError):
        execute(*sample(tmp_path, mutate))


@pytest.mark.parametrize("changed", ["B4", "C6"])
def test_pack_checks(tmp_path, changed):
    with pytest.raises(PricingError):
        execute(*sample(tmp_path, lambda w, b: w.__setitem__(changed, 5), True))


def test_form_requires_all_rows_and_keeps_title(tmp_path):
    f = tmp_path / "form.xlsx"
    w = Workbook()
    s = w.active
    for row in [
        ["Inquiry"],
        ["Code", "Item", "QTY pcs"],
        [9, "DIN 555"],
        [10, "Form A"],
        [11, "Washer DIN 555 Form A", 532],
        [12, "Washer DIN 555 Form A", 312],
    ]:
        s.append(row)

    def run():
        w.save(f)
        block = dict(
            header=2,
            description="B",
            quantity="C",
            unit="pcs",
            rows=[[5, 6]],
            groups=[3, 4],
            context="B4",
        )
        p = tmp_path / "map.json"
        p.write_text(
            json.dumps(dict(version=2, sha256=snapshot(f)[1], sheet="Sheet", blocks=[block]))
        )
        return execute(f, p)

    assert run()["verified_preamble"][0]["cell"] == "A1"
    s["B6"] = "Washer DIN 555 Form B"
    with pytest.raises(PricingError):
        run()


def test_zero_amount_marker(tmp_path):
    def change(value):
        return sample(tmp_path, lambda w, b: w.__setitem__("E7", value))

    preview = execute(*change(0))
    assert preview["schedule_notes"][-1]["cell"] == "E7"
    assert preview["blank_quantities"][0]["quantity_cell"] == "C5"
    for invalid in [False, 1, "0", "=SUM(E4:E6)"]:
        with pytest.raises(PricingError):
            execute(*change(invalid))
