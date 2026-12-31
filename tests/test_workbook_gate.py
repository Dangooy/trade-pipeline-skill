from pathlib import Path
import pytest
from openpyxl import load_workbook

from tests.conftest import make_model
from tests.test_precheck_cli import _setup_priced_order
from trade_pipeline.pipeline.main import _write_trade_docs, load_config, run_price_update, run
from trade_pipeline.understanding.assembler import resolve_entities
from trade_pipeline.writers.ci_writer import CIWriter
from trade_pipeline.writers.pi_writer import PIWriter
from trade_pipeline.writers.pl_writer_lite import PLWriterLite


def _issue(root, model):
    config = load_config()
    return _write_trade_docs(resolve_entities(model, config), config, str(root), "TEST01", 8)


def _corrupt(monkeypatch, writer, col, mode):
    original = writer.write

    def write(self, path, *args, **kwargs):
        result = original(self, path, *args, **kwargs)
        wb = load_workbook(path)
        ws = wb.active
        rows = [cell.row for cell in ws[col] if type(cell.value) in (int, float)]
        if mode == "swap":
            a, b = [ws[f"{col}{r}"] for r in rows[:2]]
            assert a.value != b.value
            a.value, b.value = b.value, a.value
        elif mode == "formula":
            ws[f"Q{rows[0]}"] = "=ROUND(N1*P1,2)"
        elif mode == "hidden":
            ws.row_dimensions[rows[0]].hidden = True
        elif mode == "extra":
            ws[f"{col}{ws.max_row + 1}"] = 1
        elif mode == "mutate":
            self.model.items[0].quantity += 1
            ws[f"{col}{rows[0]}"] = self.model.items[0].quantity
        wb.save(path)
        wb.close()
        return result

    monkeypatch.setattr(writer, "write", write)


@pytest.mark.parametrize(
    "writer,col,mode",
    [
        (PLWriterLite, "F", "swap"),
        (PLWriterLite, "E", "swap"),
        (CIWriter, "P", "swap"),
        (CIWriter, "N", "formula"),
        (CIWriter, "N", "hidden"),
        (PIWriter, "L", "extra"),
        (PIWriter, "L", "mutate"),
    ],
)
def test_direct_protects_group_when_rendered_bytes_change(tmp_path, monkeypatch, writer, col, mode):
    good = _issue(tmp_path, make_model(with_prices=True))
    assert not good["errors"]
    before = {p: p.read_bytes() for p in tmp_path.glob("*.xlsx")}
    assert len(before) == 3
    _corrupt(monkeypatch, writer, col, mode)
    bad = _issue(tmp_path, make_model(with_prices=True))
    assert "整组核验失败" in str(bad["errors"])
    assert not bad["outputs"]
    assert before == {p: p.read_bytes() for p in tmp_path.glob("*.xlsx")}


def test_price_update_cannot_bypass_readback(tmp_path, monkeypatch):
    quote, model = _setup_priced_order(str(tmp_path), with_prices=True, clean_port=True)
    assert not run_price_update(quote, model)["errors"]
    before = {p: p.read_bytes() for p in tmp_path.iterdir() if p.suffix in (".xlsx", ".json")}
    _corrupt(monkeypatch, PLWriterLite, "F", "swap")
    bad = run_price_update(quote, model, precheck=False, skip_warnings=True)
    assert "整组核验失败" in str(bad["errors"])
    assert not any(k in bad for k in ("pi_path", "ci_path", "pl_path"))
    assert all(p.read_bytes() == v for p, v in before.items())


@pytest.mark.parametrize("unit,basis", [("pcs", "MPCS"), ("kgs", "KG"), ("tons", "TON")])
def test_average_not_rounded_back_into_net(tmp_path, unit, basis):
    model = make_model(with_prices=True)
    model.order.price_unit = "USD/" + basis
    for it in model.items:
        it.unit = unit
        if unit != "pcs":
            it.quantity = it.weight_kg / (1000 if unit == "tons" else 1)
    result = _issue(tmp_path, model)
    assert not result["errors"]
    wb = load_workbook(result["outputs"]["pl_xlsx"])
    ws = wb.active
    assert any(c.value == f"Qty ({unit})" for c in ws["E"])
    assert [v.value for v in ws["F"] if type(v.value) in (float, int)] == [290, 280, 570]
    wb.close()


def test_unpriced_escape_is_draft_only(tmp_path):
    result = run(
        input_path="examples/sample_inquiry.xlsx",
        order_no="D1",
        buyer_id="global_fasteners",
        output_dir=str(tmp_path),
        precheck=False,
    )
    assert result["draft_only"]
    for role in ("pi", "ci"):
        path = Path(result["outputs"][role + "_xlsx"])
        assert "DRAFT" in path.name and not (tmp_path / f"D1_{role}.xlsx").exists()
        wb = load_workbook(path)
        assert wb.active["A1"].value.startswith("DRAFT")
        wb.close()
