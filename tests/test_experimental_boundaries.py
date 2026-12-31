"""Synthetic boundary tests only."""

import json
from hashlib import sha256
import pytest
from openpyxl import Workbook
from trade_pipeline.understanding.rfq_mapping import execute
from trade_pipeline.models.amounts import PricingError


def run(tmp_path, rows, block):
    src = tmp_path / "test.xlsx"
    b = Workbook()
    for row in rows:
        b.active.append(row)
    b.save(src)
    plan = tmp_path / "test.json"
    plan.write_text(
        json.dumps(
            dict(
                version=2,
                sha256=sha256(src.read_bytes()).hexdigest(),
                sheet="Sheet",
                blocks=[block],
            )
        )
    )
    return execute(src, plan)["items"]


B = dict(header=1, description="A", quantity="B", unit="pcs", rows=[[2, 2]])


@pytest.mark.parametrize("t", ["EUR / 1000 pcs", "usd/1000pcs", "CNY/1000PCS"])
def test_valid_rate(tmp_path, t):
    assert run(tmp_path, [["Item", "Order Qty (pcs)", t], ["Part", 100]], B)[0]["quantity"] == 100


@pytest.mark.parametrize("t", ["ABC/1000pcs", "1000 pcs", "XYZ /1000 pcs", "EUR/2000pcs"])
def test_unknown_rate(tmp_path, t):
    with pytest.raises(PricingError):
        run(tmp_path, [["Item", "Order Qty (pcs)", t], ["Part", 100]], B)


@pytest.mark.parametrize("extra", ["USD/1000pcs", "1000 pcs"])
def test_not_header(tmp_path, extra):
    with pytest.raises(PricingError):
        run(
            tmp_path,
            [["Item", "Order Qty (pcs)", "EUR/1000pcs"], ["Part", 100], [None, None, extra]],
            B,
        )


def test_suffix(tmp_path):
    block = dict(op="parts", parts=1, column="A", rows=[[1, 1]], separator="trim")
    values = [["Bolt ISO 4321-23 567pcs"]]
    assert run(tmp_path, values, block)[0]["quantity"] == 567
    block["grouping"] = "space"
    with pytest.raises(PricingError, match="后缀"):
        run(tmp_path, values, block)
    assert run(tmp_path, [["Nut 7mm 2 567 pcs"]], block)[0]["quantity"] == 2567
