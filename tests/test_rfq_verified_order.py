"""Synthetic quote, order and shipment. Do not use real entities or waive warnings."""

import json
from pathlib import Path

from openpyxl import Workbook, load_workbook

from trade_pipeline.pipeline.main import run, run_price_update
from trade_pipeline.understanding.rfq_mapping import execute, outline


def test_review_to_confirmed_example(tmp_path, inject_test_config):
    source = tmp_path / "inquiry.xlsx"
    w = Workbook()
    sheet = w.active
    sheet.append(["INQUIRY — Global Fasteners LLC"])
    sheet.append([])
    sheet.append(
        [
            "No.",
            "Barcode",
            "Commodity Description",
            "UOM",
            "Total Quantity (PCS)",
            "KG/MPCS",
            "Quantity in Box",
        ]
    )
    sheet.append([1, "LAB-001", "FLAT WASHER DIN 125A M8 ZP", "pcs", 12000, 2.5, 1000])
    sheet.append([2, "LAB-002", "FLAT WASHER DIN 9021 M10 ZP", "pcs", 8000, 5, 500])
    w.save(source)
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps(
            dict(
                version=2,
                sha256=outline(source)["sha256"],
                sheet="Sheet",
                blocks=[
                    dict(
                        header=3,
                        rows=[[4, 5]],
                        description="C",
                        quantity="E",
                        unit_column="D",
                        unit="pcs",
                    )
                ],
            )
        )
    )
    preview = execute(source, plan, expected_unit="pcs")
    assert preview["review_only"]
    assert [x["quantity_cell"] for x in preview["items"]] == ["E4", "E5"]
    assert list(tmp_path.glob("*.xlsx")) == [source]

    # Explicit approval in this fictional order only. Reconcile the separate parser.
    result = run(
        str(source),
        "LAB6",
        buyer_id="global_fasteners",
        output_dir=str(tmp_path),
        quote_only=True,
        save_packing_to_catalog=False,
        config_file=str(inject_test_config),
    )
    assert result["success"]
    paths = result["outputs"]
    assert not set(paths).intersection({"pi_xlsx", "ci_xlsx", "pl_xlsx"})
    model = Path(paths["model_json"])
    data = json.loads(model.read_text(encoding="utf8"))
    assert data["order"]["price_unit"] == "CNY/MPCS"
    assert [(i["description_raw"], i["quantity"], i["unit"]) for i in data["items"]] == [
        (x["description_raw"], x["quantity"], x["unit"]) for x in preview["items"]
    ]
    quote = paths["quotation_xlsx"]
    wb = load_workbook(quote)
    ws = wb.active
    for n, item, price in zip([11, 12], data["items"], [30, 60]):
        assert ws[f"I{n}"].value == item["item_uuid"]
        assert ws[f"E{n}"].value == item["quantity"]
        assert ws[f"G{n}"].value == f"=ROUND(E{n}/1000*F{n},2)"
        ws[f"F{n}"] = price
    wb.save(quote)

    def update():
        return run_price_update(quote, str(model), config_file=str(inject_test_config))

    blocked = update()
    assert blocked["errors"] and blocked["precheck_report"]["has_warnings"]
    assert not any((tmp_path / f"LAB6_{doc}.xlsx").exists() for doc in ("pi", "ci", "pl"))

    # Supply separately confirmed destination and packing, not inferred shipping data.
    data["derived"].update(port_of_destination="LOS ANGELES, USA", has_weight=True)
    for it, kg, pc in zip(data["items"], [2.5, 5], [1000, 500]):
        it.update(weight_kg=kg * it["quantity"] / 1000, kg_mpcs=kg, pcs_per_carton=pc)
    model.write_text(json.dumps(data), encoding="utf8")
    completed = update()
    assert not completed["errors"] and not completed["precheck_report"]["has_warnings"]
    for doc, cols in [("pi", "LMNO"), ("ci", "NOPQ")]:
        ws = load_workbook(completed[doc + "_path"]).active
        q, kg, p, a = cols
        total = 0
        for row, expected in [(17, [12000, 30, 30]), (19, [8000, 40, 60])]:
            assert [ws[c + str(row)].value for c in (q, kg, p)] == expected
            assert ws[a + str(row)].value == f"=ROUND({q}{row}/1000*{p}{row},2)"
            total += expected[0] * expected[2] / 1000
        assert total == 840
        assert ws[a + ("20" if doc == "pi" else "21")].value == f"=SUM({a}16:{a}19)"
    pl = load_workbook(completed["pl_path"]).active
    assert [pl[c + "15"].value for c in "CEFG"] == [28, 20000, 70, 98]
    assert [pl[c + "12"].value for c in "CEF"] == [12, 12000, 30]
    assert [pl[c + "14"].value for c in "CEF"] == [16, 8000, 40]
