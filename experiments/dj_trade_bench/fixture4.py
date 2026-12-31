"""Trusted offline fixture runner. No production identities or release paths."""

from pathlib import Path
from copy import deepcopy
from decimal import Decimal as D, ROUND_HALF_UP
from unittest.mock import patch
from openpyxl import load_workbook
from trade_pipeline.pipeline import review_quote as bridge
from trade_pipeline.pipeline.price_updater import (
    update_prices,
    _find_anchor,
    _find_price_column,
)
from trade_pipeline.models.order_model import OrderModel, effective_weight_kg
from trade_pipeline.understanding.assembler import resolve_entities
from trade_pipeline.writers.pi_writer import PIWriter
from trade_pipeline.validation.engine import validate_order
from trade_pipeline.validation.workbook_gate import _check_sheet
from trade_pipeline.models.amounts import parse_price_unit, item_amount


def ensure(ok, reason):
    if not ok:
        raise ValueError(reason)


def money(x):
    return D(str(x)).quantize(D(".01"), rounding=ROUND_HALF_UP)


def run(src, key, config, name, unit, folder, currency="USD", stages=None):
    ensure(unit in ("kgs", "pcs", "tons"), "unsupported fixture basis")
    cfg = deepcopy(config)
    for seller in cfg["sellers"].values():
        seller["name_en"] = "INTERNAL TEST ONLY - DO NOT SEND"
    cfg["format_defaults"]["standard"]["currency"] = currency
    basis = currency + {"kgs": "/KG", "pcs": "/MPCS", "tons": "/TON"}[unit]
    label = parse_price_unit(basis)
    folder = Path(folder)
    with patch.object(
        bridge, "verified_mapping", side_effect=RuntimeError("source reparsed")
    ):
        paths = bridge.quote(src, key, cfg, name, "global_fasteners", basis, folder)[
            "outputs"
        ]
    data = OrderModel.from_json(paths["model_json"])
    ensure(data.meta.rfq_evidence["review_id"] == key, "wrong evidence")
    facts = data.meta.rfq_evidence["record"]["preview"]["items"]
    if stages is None:
        synthetic = [
            (
                10 + (j % 37),
                x.quantity * 1000
                if unit == "tons"
                else x.quantity
                if unit == "kgs"
                else round(x.quantity * 0.001, 6),
            )
            for j, x in enumerate(data.items)
        ]
        stages = [("synthetic", synthetic)]
    results = {}
    for phase, prices in stages:
        model = resolve_entities(OrderModel.from_json(paths["model_json"]), cfg)
        wb = load_workbook(paths["quotation_xlsx"])
        ws = wb.active
        h, u = _find_anchor(ws)
        p = _find_price_column(ws, h, model)
        index = {
            ws.cell(r, u).value: r
            for r in range(h + 1, ws.max_row + 1)
            if ws.cell(r, u).value
        }
        ensure(len(index) == len(model.items), "uuid count")
        for x, (price, kg), f in zip(model.items, prices, facts, strict=True):
            ensure(
                f["quantity"] == x.quantity
                and f["description_raw"] == x.description_raw
                and x.unit == unit,
                "source drift",
            )
            ensure(kg > 0 and price > 0, "incomplete fixture")
            if unit == "pcs":
                x.weight_kg = kg
            else:
                ensure(
                    x.quantity * (1000 if unit == "tons" else 1) == kg, "weight drift"
                )
            ws.cell(index[x.item_uuid], p).value = price
        priced = folder / (phase + "-quote.xlsx")
        wb.save(priced)
        wb.close()
        r = update_prices(model, str(priced))
        ensure(not r["errors"] and r["updated"] == len(prices), "price writeback")
        total = D(0)
        raw = D(0)
        for x, (price, kg) in zip(model.items, prices, strict=True):
            ensure(abs(D(str(x.unit_price)) - D(str(price))) < D("1e-8"), "price drift")
            amt = D(str(x.quantity)) * D(str(price)) / (1000 if unit == "pcs" else 1)
            value = item_amount(label, x, effective_weight_kg(x))
            ensure(money(amt) == value, "rounding boundary")
            x.amount = float(value)
            total += value
            raw += amt
        review = validate_order(model)
        ensure(not review.errors, str([x.message for x in review.errors][:3]))
        model.to_json(folder / (phase + "-model.json"))
        if phase != "initial":
            path = folder / (phase + "-PI-DRAFT.xlsx")
            PIWriter(model, cfg).write(str(path))
            wb = load_workbook(path)
            _check_sheet(wb.active, "pi", model, label, [None] * len(prices), {})
            wb.close()
        results[phase] = dict(
            rows=len(prices),
            rounded_lines=str(total),
            rounded_total=str(money(raw)),
            warnings=[x.rule_id for x in review.warnings],
        )
    return results
