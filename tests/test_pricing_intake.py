"""Protect pricing column interpretation at the entry point for external quotes."""
import pytest

from trade_pipeline.extractors.base import ContentBlock, ExtractedDocument
from trade_pipeline.models.amounts import PricingError
from trade_pipeline.understanding.llm_parser import parse


def _parse(price_header, *, alt_header="Previous Price"):
    rows = [
        ["Product description", "Qty", "UOM", "Net Weight (kg)", alt_header, price_header],
        ["Fastener", "2500", "pcs", "250", "77", "0.8"],
    ]
    content = "\n".join("\t".join(r) for r in rows)
    return parse(ExtractedDocument(content, [ContentBlock("table", content, rows)],
                                   {}, 1, "quote.xlsx", "fixture"))


@pytest.mark.parametrize("header,ccy,price_unit", [
    ("Unit Price (EUR/KG)", "EUR", "EUR/KG"),
    ("USD/MT", "USD", "USD/TON"),
    ("Current Price (USD/PC)", "USD", "USD/PC"),
    ("本次单价：CNY per 1,000 PCS", "CNY", "CNY/MPCS"),
])
def test_intake_ignores_historical_price_and_does_not_infer_basis_from_weight(header, ccy, price_unit):
    rfq = _parse(header)
    assert rfq["currency"] == ccy
    assert rfq["price_unit"] == price_unit
    assert rfq["items"][0]["unit_price"] == .8
    assert rfq["items"][0]["weight_kg"] == 250
    assert rfq["items"][0]["quantity"] == 2500


def test_intake_rejects_ambiguous_or_unlabeled_current_price():
    with pytest.raises(PricingError, match="多个"):
        _parse("EUR/KG", alt_header="USD/MT")
    with pytest.raises(PricingError, match="计价单位"):
        _parse("Unit Price (USD)")


@pytest.mark.parametrize("headers,values,expected_weight", [
    (["Gross Weight (kg)", "Unit Price (EUR/KG)", "UOM"], ["401", ".8", "pcs"], None),
    (["Gross Weight (kg)", "Net Weight (kg)", "Unit Price (EUR/KG)", "UOM"],
     ["401", "250", ".8", "pcs"], 250),
    (["Net Weight (lb)", "Unit Price (EUR/KG)", "UOM"], ["401", ".8", "pcs"], None),
    (["Unit Price (USD/PC)", "UOM", "Net Weight (kg)"], [".2", "pcs", "250"], 250),
])
def test_pricing_weight_and_quantity_unit_columns(headers, values, expected_weight):
    rows = [["Product description", "Qty", *headers], ["Fastener", "2500", *values]]
    content = " | ".join(" ".join(row) for row in rows)
    rfq = parse(ExtractedDocument(content, [ContentBlock("table", content, rows)],
                                  {}, 1, "quote.xlsx", "fixture"))
    item, = rfq["items"]
    assert item.get("weight_kg") == expected_weight
    assert item["unit"] == "pcs" and item["quantity"] == 2500
