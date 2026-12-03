"""Entry-point regressions for fictional order evidence and atomic legacy writeback."""
from pathlib import Path

import pytest
from openpyxl import load_workbook

from tests.test_precheck_cli import _setup_priced_order
from tests.test_workbuddy_documents import OrderCase
from trade_pipeline.models.amounts import PricingError
from trade_pipeline.models.order_model import OrderModel
from trade_pipeline.pipeline import main
from trade_pipeline.writers.ci_writer import CIWriter
from trade_pipeline.writers.pi_writer import PIWriter


@pytest.mark.parametrize("case,field", [
    ("correct", None), ("wrong-price", "items.1.unit_price"),
    ("wrong-row", "items.1.unit_price"), ("wrong-column", "items.1.unit_price"),
    ("missing-cell", "items.1.unit_price"), ("history", "items.1.unit_price"),
    ("duplicate-price", "items.1.unit_price"), ("wrong-quantity", "items.1.quantity"),
    ("wrong-payment", "details.payment"), ("wrong-bank", "details.bank_account"),
    ("wrong-delivery", "details.delivery"), ("wrong-product", "items.1.description"),
    ("wrong-unit", "items.1.unit"),
])
def test_evidence_via_order_review(tmp_path, case, field):
    order = OrderCase(tmp_path)
    order.data["items"] = order.data["items"][:1]
    order.data["evidence"] = {k: v for k, v in order.data["evidence"].items()
                              if k.startswith(("details.", "items.1."))}
    detail = order.data["details"]
    detail.update(currency="EUR", price_unit="EUR/KG", payment="30% deposit, balance before shipment")
    order.write_terms_source()
    item = order.data["items"][0]
    item.update(quantity=100, unit_price=.8, quoted_weight_kg=100)
    evidence = order.data["evidence"]
    evidence["items.1.quoted_weight_kg"] = ["source", "Quote!H2"]
    book = load_workbook(order.source)
    sheet = book.active
    sheet["E2"], sheet["G1"], sheet["G2"] = 100, "Unit Price (EUR/KG)", .8
    sheet["G3"] = .8  # Same value on another product.
    sheet["H1"], sheet["H2"] = "Net Weight (kg)", 100
    sheet["I1"], sheet["I2"] = "Previous price (EUR/KG)", .8
    if case == "duplicate-price":
        sheet["I1"] = sheet["G1"].value
    if case == "wrong-quantity":
        # A piece-priced example makes the overcharge visible.
        detail["price_unit"], sheet["G1"], sheet["G2"], item["unit_price"] = "EUR/PCS", "Unit Price (EUR/PCS)", 2, 2
        item["quantity"] = 900
    book.save(order.source)
    book.close()
    if case == "wrong-price":
        item["unit_price"] = 2.8
    if case in ("wrong-row", "wrong-column", "missing-cell", "history"):
        evidence[field][1] = "Quote!" + {
            "wrong-row": "G3", "wrong-column": "H2", "missing-cell": "G90", "history": "I2",
        }[case]
    if case == "wrong-payment":
        detail["payment"] = "100% due before shipment"
    if case == "wrong-bank":
        detail["bank_account"] += "99"
    if case == "wrong-delivery":
        detail["delivery"] = "FOB SOMEWHERE ELSE"
    if case == "wrong-product":
        item["description"] = "Other fictional product"
    if case == "wrong-unit":
        item["unit"] = "kg"
    review = order.call("review", ("pi",))
    pi = review["documents"]["pi"]
    assert pi["can_issue"] == ("review_token" in review) == (field is None)
    if field is None:
        assert pi["amount"] == 80
    else:
        assert field in review["unverified_actuals"]
        if field.startswith("items."):
            assert pi["amount"] is None
    assert order.status()["status"] == "not_committed"


@pytest.mark.parametrize("payment,ready", [
    ("30% T/T in usd", False), ("30% in US$", False), ("L/C in usd", False),
    ("try to ship in May", True), ("30% T/T in eur", True), ("L/C 30 days", True),
])
def test_currency_via_review(tmp_path, payment, ready):
    order = OrderCase(tmp_path)
    order.data["details"].update(payment=payment, currency="EUR", price_unit="EUR/MPCS")
    order.write_terms_source()
    book = load_workbook(order.source)
    book.active["G1"] = "Unit Price (EUR/MPCS)"
    book.save(order.source)
    book.close()
    result = order.call("review", ("pi",))
    assert result["documents"]["pi"]["can_issue"] == ("review_token" in result) == ready


@pytest.mark.parametrize("case", ["success", "reject", "check-only", "writer", "commit", "model-save"])
def test_price_update_transaction(tmp_path, monkeypatch, case):
    quote, model = map(Path, _setup_priced_order(tmp_path, with_prices=True, clean_port=True))
    baseline = OrderModel.from_json(model)
    baseline.items[0].unit_price = .8
    if case == "reject":
        baseline.order.currency, baseline.order.price_unit = "EUR", "EUR/KG"
        for row in baseline.items:
            row.unit, row.quantity = "kgs", row.weight_kg
        baseline.items[0].unit, baseline.items[0].quantity, baseline.items[0].weight_kg = "kgs", 80, 100
    baseline.to_json(model)
    book = load_workbook(quote)
    sheet = book.active
    price = next(cell for row in sheet for cell in row if str(cell.value).startswith("Unit Price"))
    first = next(row for row in sheet if baseline.items[0].item_uuid in [cell.value for cell in row])
    first[price.column - 1].value = .9
    if case == "reject":
        price.value = "Unit Price (EUR/KG)"
    book.save(quote)
    book.close()
    docs = [tmp_path / f"TEST01_{kind}.xlsx" for kind in ("pi", "pl", "ci")]
    for doc in docs:
        doc.write_bytes(quote.read_bytes())
    before = {path: path.read_bytes() for path in [model, quote, *docs]}
    def fail(*args, **kwargs):
        raise OSError("injected controlled save failure")
    if case == "writer":
        monkeypatch.setattr(main.CIWriter, "write", fail)
    elif case == "model-save":
        monkeypatch.setattr(OrderModel, "to_json", fail)
    elif case == "commit":
        replace = main.os.replace
        def fail_third(source, destination):
            if Path(source).name == "replacement" and destination == docs[2]:
                fail()
            return replace(source, destination)
        monkeypatch.setattr(main.os, "replace", fail_third)
    result = main.run_price_update(str(quote), str(model), check_only=case == "check-only", skip_warnings=True)
    assert bool(result["errors"]) == (case not in ("success", "check-only"))
    if case == "reject":
        assert "计价净重" in str(result["precheck_report"])
    if case != "success":
        assert all(path.read_bytes() == data for path, data in before.items())
    else:
        assert OrderModel.from_json(model).items[0].unit_price == .9
        for path in docs:
            wb = load_workbook(path)
            values = {c.value for row in wb.active for c in row}
            if path != docs[1]:
                assert .9 in values
                assert any(baseline.order.currency in str(v) for v in values)
            assert path.read_bytes() != before[path]
            wb.close()
        assert quote.read_bytes() == before[quote]


def test_check_only_input_preserves_existing_order(tmp_path):
    targets = [tmp_path / f"DOCheck_{suffix}" for suffix in ("rfq.json", "model.json", "pi.xlsx", "ci.xlsx", "pl.xlsx")]
    for target in targets:
        target.write_bytes(target.name.encode())
    result = main.run("examples/sample_inquiry.xlsx", "DOCheck", buyer_id="global_fasteners",
                      output_dir=str(tmp_path), check_only=True)
    assert not result["success"] and set(result["outputs"]) == {"precheck_md"}
    assert Path(result["outputs"]["precheck_md"]).is_file()
    assert all(target.read_bytes() == target.name.encode() for target in targets)


@pytest.mark.parametrize("writer", [PIWriter, CIWriter])
def test_mixed_quantity_units_at_writer(tmp_path, writer):
    from tests.conftest import make_model, SAMPLE_CONFIG
    from trade_pipeline.understanding.assembler import resolve_entities
    model = make_model(with_prices=True, with_weights=True)
    model.items = model.items[:2]
    model.order.currency, model.order.price_unit = "EUR", "EUR/KG"
    for item, (qty, unit, kg) in zip(model.items, [(2500, "pcs", 100), (50, "kgs", 50)]):
        item.quantity, item.unit, item.weight_kg, item.unit_price = qty, unit, kg, .8
    path = tmp_path / "existing.xlsx"
    path.write_bytes(b"original")
    with pytest.raises(PricingError, match="数量单位"):
        writer(resolve_entities(model, SAMPLE_CONFIG), SAMPLE_CONFIG).write(str(path))
    assert path.read_bytes() == b"original"


def test_non_excel_payment_needs_explicit_facts_confirmation(tmp_path, monkeypatch):
    from workbuddy.scripts import documents
    order = OrderCase(tmp_path)
    order.data["details"]["payment"] = "45% deposit, balance before shipment"
    order.data["evidence"]["details.payment"] = ["confirmed", "Fictional amended order"]
    assert "review_token" not in order.call("review", ("pi",))
    messages = []
    def simulated_confirmation(message, *, verifying_actuals=False):
        messages.append(message)
        return verifying_actuals
    monkeypatch.setattr(documents, "approve_on_desktop", simulated_confirmation)
    order.call("confirm-actuals")
    assert order.data["details"]["payment"] in messages[0]
    assert "review_token" in order.call("review", ("pi",))
    order.data["details"]["payment"] = "100% due before shipment"
    assert "review_token" not in order.call("review", ("pi",))
