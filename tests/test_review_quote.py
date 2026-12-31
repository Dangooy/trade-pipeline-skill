"""Round trips through the public CLI using only fictional data."""

import json
import sys

import pytest
import yaml
from openpyxl import Workbook, load_workbook

from trade_pipeline.models.order_model import OrderModel
from trade_pipeline.pipeline import review_quote as bridge
from trade_pipeline.pipeline.main import main
from trade_pipeline.pipeline.price_updater import PriceUpdateError, update_prices
from trade_pipeline.understanding.rfq_mapping import snapshot


@pytest.fixture
def case(tmp_path, monkeypatch, inject_test_config):
    monkeypatch.setattr(bridge, "_store", lambda: tmp_path / "private")
    src, plan = tmp_path / "request.xlsx", tmp_path / "map.json"

    def build(
        unit="pcs", qty=12000, extra=None, group="DIN 999 250 HV", desc="Washer DIN 999 250 HV"
    ):
        book = Workbook()
        sheet = book.active
        sheet.append(["Code", "Item", "Packing pcs", "Qty " + unit, "Old price"])
        sheet.append([1, group])
        sheet.append([2, desc, 50, qty, 45])
        sheet.append([3, desc, 50, qty, 65])
        if extra == "sheet":
            book.create_sheet()
        elif extra:
            sheet.append([extra])
        book.save(src)
        block = dict(
            header=1,
            description="B",
            quantity="D",
            unit=unit,
            rows=[[3, 4]],
            groups=[2],
            context="B2",
        )
        plan.write_text(
            json.dumps(dict(version=2, sha256=snapshot(src)[1], sheet="Sheet", blocks=[block]))
        )
        return src, plan, yaml.safe_load(inject_test_config.read_text(encoding="utf8"))

    return build


def test_cli_no_excel_reparse(case, tmp_path, monkeypatch, capsys):
    src, p, _ = case()

    def cli(*flags):
        monkeypatch.setattr(sys, "argv", ["trade_pipeline", "--input", str(src), *map(str, flags)])
        main()
        return json.loads(capsys.readouterr().out)

    preview = cli("--review-rfq", "--rfq-plan", p, "--expected-unit", "pcs")
    assert preview["review_only"] and not bridge._store().exists()
    ready = cli("--prepare-quote", p, "--expected-unit", "pcs", "--expected-header", "Qty pcs")
    assert ready["preview"]["items"] == preview["items"]

    def stop(*a, **kw):
        pytest.fail("reparsed")

    for name in [
        "pipeline.main.extract",
        "pipeline.main.parse",
        "pipeline.main.canonicalize",
        "understanding.rfq_mapping.load_workbook",
        "understanding.rfq_verify.load_workbook",
        "pipeline.review_quote.verified_mapping",
    ]:
        monkeypatch.setattr("trade_pipeline." + name, stop)
    p.unlink()
    flags = [
        "--quote-from-review",
        ready["review_id"],
        "--price-unit",
        "USD/MPCS",
        "--buyer",
        "global_fasteners",
        "--order",
        "Q7",
        "--output-dir",
        tmp_path,
    ]
    for rest in [[], ["--quote-only", "--no-precheck"], ["--quote-only", "--skip-warnings"]]:
        with pytest.raises(SystemExit):
            cli(*flags, *rest)
    out = cli(*flags, "--quote-only")["outputs"]
    assert sorted(out) == ["model_json", "quotation_xlsx"]
    m = OrderModel.from_json(out["model_json"])
    assert m.meta.rfq_evidence["record"]["preview"]["items"][0]["quantity_cell"] == "D3"
    assert len(set(m.meta.rfq_evidence["item_uuids"])) == 2
    assert m.derived.total_qty == 24000 and m.items[0].qty_box is None
    path = out["quotation_xlsx"]
    wb = load_workbook(path)
    ws = wb.active
    assert ws["F11"].value is None and ws["G11"].value == "=ROUND(E11/1000*F11,2)"
    ws["F11"], ws["F12"] = 4, 6
    wb.save(path)
    with pytest.raises(SystemExit):
        cli(*flags, "--quote-only")
    assert update_prices(m, path)["updated"] == 2
    assert [a.unit_price for a in m.items] == [4, 6]
    for cell, changed in [
        ("I11", None),
        ("E11", 11),
        ("D11", "pairs"),
        ("C11", "Other"),
        ("F10", "Unit Price (EUR/PC)"),
    ]:
        original = ws[cell].value
        ws[cell] = changed
        wb.save(path)
        with pytest.raises(PriceUpdateError):
            update_prices(m, path)
        ws[cell] = original
    wb.save(path)
    m.meta.rfq_evidence["record"]["preview"]["items"][0]["quantity"] = 1
    with pytest.raises(PriceUpdateError):
        update_prices(m, path)
    assert not list(tmp_path.glob("Q7_??.xlsx"))


@pytest.mark.parametrize("ccy", ["CNY", "USD", "EUR", "GBP", "RUB", "AED"])
def test_currencies(case, tmp_path, ccy):
    src, p, cfg = case()
    key = bridge.prepare(src, p, "pcs")["review_id"]
    cfg["format_defaults"]["standard_" + ccy.lower()] = {
        **cfg["format_defaults"]["standard"],
        "currency": ccy,
    }

    def run():
        return bridge.quote(
            src, key, cfg, "TEST", "global_fasteners", ccy.lower() + "/PC", tmp_path
        )

    cfg["terms_templates"]["default_usd"]["payment"] = "Payment in CHF"
    with pytest.raises(ValueError):
        run()
    assert not (tmp_path / "TEST_model.json").exists()
    cfg["terms_templates"]["default_usd"]["payment"] = "Payment in " + ccy
    out = run()["outputs"]
    assert OrderModel.from_json(out["model_json"]).order.currency == ccy
    ws = load_workbook(out["quotation_xlsx"]).active
    assert ccy + "/PC" in ws["F10"].value and ccy in ws["G10"].value


def test_closed_handoff(case, tmp_path):
    src, p, cfg = case()
    for unit in ("pairs", "kgs", None):
        with pytest.raises(ValueError):
            bridge.prepare(src, p, unit)
    key = bridge.prepare(src, p, "pcs")["review_id"]

    def run(k=key, rate="USD/PC", buyer="global_fasteners"):
        return bridge.quote(src, k, cfg, "T", buyer, rate, tmp_path)

    for k in ["../file", str(p), "1" * 64]:
        with pytest.raises(ValueError):
            run(k)
    for rate in ["USD/KG", "CNY/PC", "USD/PAIR"]:
        with pytest.raises(ValueError):
            run(rate=rate)
    with pytest.raises(ValueError):
        run(buyer="unknown")
    src.write_bytes(b"changed")
    with pytest.raises(ValueError, match="原件"):
        run()
    (bridge._store() / key).write_bytes(b"{}")
    with pytest.raises(ValueError, match="快照"):
        run()
    for opts in [
        dict(extra="sheet"),
        dict(extra="Missing item"),
        dict(group="FINE"),
        dict(desc="DIN 999 200 HV"),
    ]:
        src, p, cfg = case(**opts)
        with pytest.raises(ValueError):
            bridge.prepare(src, p, "pcs")
    assert not (tmp_path / "T_model.json").exists()


def test_weight_and_fine(case, tmp_path):
    src, p, cfg = case("tons", 1.25, group="FINE", desc="Nut M16x1.5")
    key = bridge.prepare(src, p, "tons")["review_id"]
    paths = bridge.quote(src, key, cfg, "W", "global_fasteners", "USD/TON", tmp_path)["outputs"]
    m = OrderModel.from_json(paths["model_json"])
    assert m.items[0].description == "FINE / Nut M16x1.5"
    assert m.items[0].weight_kg == 1250
    wb = load_workbook(paths["quotation_xlsx"])
    assert wb.active["E11"].value == 1.25 and wb.active["E11"].number_format == "General"
    wb.active["G11"] = 123
    wb.save(paths["quotation_xlsx"])
    with pytest.raises(PriceUpdateError):
        update_prices(m, paths["quotation_xlsx"])
