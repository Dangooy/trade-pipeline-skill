"""Synthetic acceptance of the WorkBuddy order orchestration."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.utils import get_column_letter

from workbuddy.scripts import documents as doc
from workbuddy.scripts.intake import inspect_workbook

ALL = ("pi", "ci", "pl")


class OrderCase:
    def __init__(self, tmp_path):
        self.root = tmp_path
        self.order = "DEMO-6"
        self.source = tmp_path / "fictional_quotation.xlsx"
        self.sources = [self.source]
        self.input = tmp_path / "order-input.json"
        self.output = tmp_path / "output" / self.order
        book = Workbook()
        book.active.title = "Quote"
        book.active.append(["Description", "Spec", "Material", "Finish", "Qty", "Unit",
                            "Unit Price (CNY/MPCS)"])
        for index in range(1, 7):
            book.active.append([f"Demo part {index}", f"M{index + 2}", "Steel", "Zinc",
                                1000 * index, "pcs", 10 * index])
        book.save(self.source)
        book.close()
        self.original = self.source.read_bytes()
        extracted = tmp_path / "extracted.json"
        inspect_workbook(self.source, extracted)
        rows = json.loads(extracted.read_text())["Quote"]
        details = {
            "seller": "DEMO EXPORT LTD", "buyer": "DEMO IMPORT LTD",
            "currency": "CNY", "price_unit": "CNY/MPCS",
            "payment": "Payment before shipment", "delivery": "CIF DEMO PORT",
            "port_loading": "DEMO ORIGIN", "port_destination": "DEMO PORT",
            "date": "2026-11-20", "bank_name": "DEMO BANK",
            "bank_account": "TEST ACCOUNT", "swift": "TESTCNSH",
        }
        self.data = {
            "details": details, "items": [],
            "evidence": {f"details.{key}": ["confirmed", "Synthetic order confirmation"]
                         for key in details},
        }
        self.data["evidence"]["details.price_unit"] = ["source", "Quote!G1"]
        fields = ("description", "spec", "material", "finish", "quantity", "unit", "unit_price")
        for index in range(1, 7):
            cells = rows[str(index + 1)]
            self.data["items"].append(dict(zip(fields, cells.values(), strict=True)))
            for field, column in zip(fields, cells, strict=True):
                self.data["evidence"][f"items.{index}.{field}"] = [
                    "source", f"Quote!{column}{index + 1}",
                ]

        self.write_terms_source()
        self.original = self.source.read_bytes()

    def write_terms_source(self):
        book = load_workbook(self.source)
        if "Order terms" in book:
            del book["Order terms"]
        sheet = book.create_sheet("Order terms")
        for key, value in self.data["details"].items():
            if key in ("price_unit", "ci_number", "packing", "gross_kg"):
                continue
            sheet.append([key, value])
            self.data["evidence"][f"details.{key}"] = ["source", f"'Order terms'!B{sheet.max_row}"]
        book.save(self.source)
        book.close()

    def actual(self, *, manual=False):
        path = self.root / "fictional_shipment.xlsx"
        book = Workbook()
        sheet = book.active
        sheet.title = "Shipment"
        for pos, (key, value) in enumerate({
            "ci_number": "CI-DEMO-6", "gross_kg": 97.5, "packing": "Verified cartons",
        }.items(), 1):
            sheet.append([key, value])
            self.data["details"][key] = value
            self.data["evidence"][f"details.{key}"] = (
                ["confirmed", "Fictional packing record"] if manual
                else ["source", f"{path.name}#Shipment!B{pos}"]
            )
        sheet.append(["description", "shipped_quantity", "invoice_unit_price", "net_kg", "cartons"])
        for index, row in enumerate(self.data["items"], 1):
            actual = {
                "shipped_quantity": row["quantity"], "invoice_unit_price": row["unit_price"],
                "net_kg": index * 4.25, "cartons": index + 2,
            }
            row.update(actual)
            sheet.append([row["description"], *actual.values()])
            for column, key in zip("BCDE", actual, strict=True):
                self.data["evidence"][f"items.{index}.{key}"] = (
                    ["confirmed", f"Synthetic shipment record row {index}"] if manual
                    else ["source", f"{path.name}#Shipment!{column}{index + 4}"]
                )
        if not manual:
            book.save(path)
            if path not in self.sources:
                self.sources.append(path)
        book.close()

    def call(self, action, types=None, *, include_input=True, **kwargs):
        if include_input:
            self.input.write_text(json.dumps(self.data), encoding="utf-8")
        return doc.run(self.root, action, self.order, types,
                       self.sources if include_input else (),
                       self.input if include_input else None, **kwargs)

    def status(self):
        return self.call("status", include_input=False)

    def file(self, kind):
        return Path(self.status()["documents"][kind]["path"])

    def sheet(self, kind):
        book = load_workbook(self.file(kind))
        try:
            return list(book.active.values)
        finally:
            book.close()

    def files(self):
        return sorted(Path(record["path"]).name.rsplit("_", 1)[-1]
                      for record in self.status()["documents"].values())


@pytest.fixture
def order(tmp_path):
    return OrderCase(tmp_path)


def test_a_pi_only_and_preserves_original(order):
    result = order.call("draft", ("pi",))["documents"]
    assert set(result) == {"pi"}
    assert result["pi"]["file"]["status"] == "draft"
    assert order.files() == ["pi.xlsx"]
    assert order.source.read_bytes() == order.original
    assert "INTERNAL DRAFT" in order.sheet("pi")[0][0]


def test_delivery_reports_pending_draft_fields_even_when_formal_check_is_clear(order):
    order.actual()
    del order.data["details"]["price_unit"], order.data["evidence"]["details.price_unit"]
    del order.data["items"][0]["unit_price"], order.data["evidence"]["items.1.unit_price"]
    del order.data["items"][0]["spec"], order.data["evidence"]["items.1.spec"]

    result = order.call("draft", ("pi", "pl"))
    assert result["documents"]["pl"]["missing"] == []
    assert {"卖方地址", "买方地址", "规格"} <= set(result["draft_pending"]["pl"]["fields"])
    assert {"计价单位", "报价单价"} <= set(result["draft_pending"]["pi"]["fields"])
    assert result["draft_pending"]["pi"]["amount_pending"]
    assert not result["draft_pending"]["pl"]["amount_pending"]
    sheet = order.sheet("pl")
    assert any(row[:2] == ("卖方地址", "待确认") for row in sheet)
    assert any(row[:2] == ("Demo part 1", "待确认") for row in sheet)

    message = doc.delivery_markdown(result, "draft", include_pending=True)
    assert message.splitlines()[0].startswith("- [形式发票（PI）]")
    assert message.splitlines()[1].startswith("- [装箱单（PL）]")
    assert "形式发票（PI）的金额待核算" in message
    assert "装箱单（PL）的卖方地址、买方地址" in message
    assert "装箱单（PL）的金额" not in message
    assert "规格" in message
    assert doc.delivery_markdown(
        order.status(), "status", ("pi", "pl"), include_pending=True,
    ) == message
    pi_only = doc.delivery_markdown(order.status(), "status", ("pi",), include_pending=True)
    assert "待核算" in pi_only and "装箱单" not in pi_only


def test_delivery_groups_split_commits_without_relaxing_recovery(order):
    order.actual()
    del order.data["details"]["price_unit"], order.data["evidence"]["details.price_unit"]
    pl = order.call("draft", ("pl",))
    pl_path = Path(pl["documents"]["pl"]["file"]["path"])
    before_pi = doc.delivery_markdown(pl, "draft", include_pending=True)
    assert before_pi.startswith("- [装箱单（PL）]") and "形式发票" not in before_pi
    assert order.call("delivery", ("pi", "pl"), include_input=False,
                      delivery_files=(pl_path, pl_path.with_name("DEMO-6_pi.xlsx")))["status"] == "blocked"

    pi = order.call("draft", ("pi",), include_input=False)
    pi_path = Path(pi["documents"]["pi"]["file"]["path"])
    previous = order.status()
    assert order.call("status", ("pi", "pl"), include_input=False)["status"] == "blocked"
    result = order.call("delivery", ("pi", "pl"), include_input=False,
                        delivery_files=(pl_path, pi_path))
    assert result["status"] == "committed"
    assert set(result["documents"]) == {"pi", "pl"}
    assert all(record["status"] == "draft" for record in result["documents"].values())
    reply = doc.delivery_markdown(result, "delivery", include_pending=True)
    pi_link, pl_link = reply.split("\n\n", 1)[0].splitlines()
    assert pi_link.startswith("- [形式发票（PI）]") and str(pi_path) in pi_link
    assert pl_link.startswith("- [装箱单（PL）]") and str(pl_path) in pl_link
    assert "形式发票（PI）的金额待核算" in reply
    assert "装箱单（PL）的卖方地址、买方地址" in reply
    assert order.status() == previous

    order.data["details"]["price_unit"] = "CNY/MPCS"
    order.data["evidence"]["details.price_unit"] = ["source", "Quote!G1"]
    order.call("draft", ("pi",))
    stale = order.call("delivery", ("pi", "pl"), include_input=False,
                       delivery_files=(pl_path, pi_path))
    assert stale["status"] == "blocked"
    assert not doc.delivery_markdown(stale, "delivery", include_pending=True)


@pytest.mark.parametrize("count,basis,with_reference_note", [
    (6, "CNY per 1,000 PCS", True),
    (10, "CNY/1,000 PCS", False),
])
def test_explicit_quote_basis_calculates_without_user_confirmation(
    order, count, basis, with_reference_note,
):
    book = Workbook()
    sheet = book.active
    sheet.title = "Quote"
    sheet.append(["Description", "Spec", "Qty", "Unit", basis])
    order.data["evidence"] = {
        key: value for key, value in order.data["evidence"].items() if key.startswith("details.")
    }
    order.data["details"]["price_unit"] = basis
    order.data["evidence"]["details.price_unit"] = ["source", "Quote!E1"]
    order.data["items"] = []
    expected = []
    for i in range(1, count + 1):
        qty, price = 500 * i, 12 * i
        sheet.append([f"Demo part {i}", f"M{i}", qty, "pcs", price])
        if with_reference_note:
            sheet[f"E{i + 1}"].comment = Comment(
                "Equivalent reference: 8 CNY/kg", "Fictional quote",
            )
        order.data["items"].append(dict(
            description=f"Demo part {i}", spec=f"M{i}", quantity=qty, unit="pcs", unit_price=price,
        ))
        expected.append(qty * price / 1000)
        for column, field in zip("ABCDE", order.data["items"][-1], strict=True):
            order.data["evidence"][f"items.{i}.{field}"] = [
                "source", f"Quote!{column}{i + 1}",
            ]
    book.save(order.source)
    book.close()
    order.write_terms_source()
    original = order.source.read_bytes()
    result = order.call("draft", ALL)["documents"]
    pi = order.sheet("pi")
    header = next(row for row in pi if "报价单价" in row)
    products = [row for row in pi if str(row[0]).startswith("Demo part")]
    assert [row[header.index("金额")] for row in products] == expected
    assert result["pi"]["amount"] == sum(expected)
    assert result["ci"]["amount"] is None
    assert order.source.read_bytes() == original
    saved = order.call("snapshot", include_input=False)
    assert saved["evidence"]["details.price_unit"] == ["source", "Quote!E1"]


def test_b_six_rows_share_one_parse_and_dont_invent_actuals(order, monkeypatch):
    # The fixture extracted the source once. Subsequent operations use the saved snapshot.
    def unexpected_parse(*args, **kwargs):
        pytest.fail("A document writer attempted another input workbook parse")
    monkeypatch.setattr("workbuddy.scripts.intake.load_workbook", unexpected_parse)
    first = order.call("draft", ALL)["documents"]
    second = order.call("draft", ALL, include_input=False)["documents"]
    assert order.files() == ["ci.xlsx", "pi.xlsx", "pl.xlsx"]
    assert all(not item["file"]["updated"] for item in second.values())
    assert all(item["file"]["version"] == 1 for item in first.values())
    for kind in ALL:
        sheet = order.sheet(kind)
        products = [row for row in sheet if isinstance(row[0], str) and row[0].startswith("Demo part")]
        assert [row[:6] for row in products] == [
            (f"Demo part {i}", f"M{i + 2}", "Steel", "Zinc", i * 1000, "pcs")
            for i in range(1, 7)
        ]
        if kind != "pi":
            assert all(row[6] == "待确认" for row in products)
            assert any(row[4] == "报价数量（仅参考）" for row in sheet)
    assert first["pi"]["amount"] == 910
    assert first["ci"]["amount"] is None


def test_c_ci_pl_can_be_issued_without_a_pi(order, monkeypatch):
    order.actual()
    messages = []
    monkeypatch.setattr(doc, "approve_on_desktop", lambda text: messages.append(text) or True)
    review = order.call("review", ("ci", "pl"))
    assert all(item["can_issue"] for item in review["documents"].values())
    result = order.call("formal", ("ci", "pl"), review_token=review["review_token"])["documents"]
    assert set(result) == {"ci", "pl"} and order.files() == ["ci.xlsx", "pl.xlsx"]
    assert len(messages) == 1 and "CIF DEMO PORT" in messages[0]
    assert "金额 910.00 CNY" in messages[0]
    ci = order.sheet("ci")
    pl = order.sheet("pl")
    assert any("CNY / CIF DEMO PORT" in row for row in ci)
    assert any("Order No.:DEMO-6" in row for row in ci)
    assert any(row[-2:] == ("Order No.:", "DEMO-6") for row in pl)
    assert any("SAY: CNY NINE HUNDRED TEN ONLY." in row for row in ci)
    total = next(row for row in pl if "TOTAL:" in row)
    assert total[2:7] == (33, None, 21000, 89.25, 97.5)
    assert not any("EURO-PALLET" in str(cell) for row in pl for cell in row)


def test_b_complete_order_issues_three_from_the_same_numbers(order, monkeypatch):
    order.actual()
    monkeypatch.setattr(doc, "approve_on_desktop", lambda _: True)
    review = order.call("review", ALL)
    issued = order.call("formal", ALL, review_token=review["review_token"])["documents"]
    assert issued["pi"]["amount"] == issued["ci"]["amount"] == 910
    assert all(item["file"]["status"] == "formal" for item in issued.values())
    pi_rows = [row[11] for row in order.sheet("pi") if str(row[0]).startswith("Demo part")]
    ci_rows = [row[13] for row in order.sheet("ci") if str(row[2]).startswith("Demo part")]
    pl_rows = [row[4] for row in order.sheet("pl") if str(row[1]).startswith("Demo part")]
    assert pi_rows == ci_rows == pl_rows == list(range(1000, 7000, 1000))
    assert order.files() == ["ci.xlsx", "pi.xlsx", "pl.xlsx"]
    # A quote-only edit must not turn actual shipment data into revised estimates.
    order.data["items"][0]["quantity"] = 20000
    order.data["evidence"]["items.1.quantity"] = ["confirmed", "Updated quote only"]
    revision = order.call("draft", ("pi",), sync=True)["documents"]
    assert set(revision) == {"pi"}
    assert revision["pi"]["file"]["version"] == 2
    assert order.files() == ["ci.xlsx", "pi.xlsx", "pl.xlsx"]


def test_d_shared_edits_update_current_versions_and_invalidate_review(order, monkeypatch):
    monkeypatch.setattr(doc, "approve_on_desktop", lambda *_a, **_k: True)
    original = order.call("draft", ALL)["documents"]
    review = order.call("review", ALL, include_input=False)
    order.data["items"][0]["quantity"] = 20000
    order.data["evidence"]["items.1.quantity"] = ["confirmed", "Fictional revision"]
    with pytest.raises(doc.DocumentError, match="重新核对"):
        order.call("formal", ALL, review_token=review["review_token"])
    order.call("confirm-actuals")
    updated = order.call("draft", ("pi",), sync=True)["documents"]
    assert len(updated) == 3
    assert updated["pi"]["amount"] == 1100
    for kind in ALL:
        assert updated[kind]["file"]["version"] == 2
        assert updated[kind]["file"]["path"] != original[kind]["file"]["path"]
        assert doc.file_digest(Path(original[kind]["file"]["path"])) == original[kind]["file"]["sha256"]
        assert any(row[0] == "Demo part 1" and row[4] == 20000 for row in order.sheet(kind))
    order.data["details"]["lead_time"] = "Four weeks"
    order.data["evidence"]["details.lead_time"] = ["confirmed", "PI delivery timetable"]
    order.call("confirm-actuals")
    change = order.call("draft", ("pi",), sync=True)["documents"]
    assert set(change) == {"pi"}
    assert order.files() == ["ci.xlsx", "pi.xlsx", "pl.xlsx"]


def test_e_missing_terms_makes_drafts_and_does_not_confirm(order, monkeypatch):
    for key in ("payment", "delivery"):
        order.data["details"].pop(key)
        order.data["evidence"].pop(f"details.{key}")
    order.data["items"][0].pop("unit_price")
    order.data["evidence"].pop("items.1.unit_price")
    monkeypatch.setattr(doc, "approve_on_desktop", lambda _: pytest.fail("Approval called"))
    review = order.call("review", ALL)
    assert "review_token" not in review
    result = order.call("draft", ALL)["documents"]
    assert all(not item["can_issue"] and item["file"]["status"] == "draft"
               for item in result.values())
    assert {"付款条件", "贸易条件及地点"} <= set(result["pi"]["missing"])
    assert any("待核算" in row for row in order.sheet("pi"))
    assert any(row[:2] == ("实际总毛重 (kg)", "待确认") for row in order.sheet("pl"))
    assert all(row[6:9] == ("待确认", "待确认", "待确认")
               for row in order.sheet("pl") if str(row[0]).startswith("Demo part"))


def test_f_check_is_read_only(order):
    result = order.call("check")
    assert result["findings"]["evidence"]["items.1.quantity"] == ["source", "Quote!E2"]
    assert result["documents"]["pi"]["amount"] == 910
    assert not order.output.exists()
    assert not (order.root / ".workbuddy-orders").exists()
    assert order.source.read_bytes() == order.original


def test_g_mixed_formal_can_cancel_then_promote_one_current_file(order, monkeypatch):
    order.call("draft", ALL)
    review = order.call("review", ALL, include_input=False)
    versions = {name: doc.file_digest(order.file(name)) for name in ALL}
    monkeypatch.setattr(doc, "approve_on_desktop", lambda _: False)
    with pytest.raises(doc.DocumentError, match="未通过"):
        order.call("formal", ALL, include_input=False, review_token=review["review_token"])
    assert all(doc.file_digest(order.file(name)) == old
               for name, old in versions.items())
    monkeypatch.setattr(doc, "approve_on_desktop", lambda _: True)
    result = order.call("formal", ALL, include_input=False, review_token=review["review_token"])[
        "documents"
    ]
    assert result["pi"]["file"]["status"] == "formal"
    assert result["pi"]["file"]["version"] == 2
    assert result["ci"]["file"]["status"] == result["pl"]["file"]["status"] == "draft"
    assert result["ci"]["file"]["version"] == result["pl"]["file"]["version"] == 1
    assert len(order.files()) == 3
    assert any(isinstance(cell, str) and "/1000*" in cell for row in order.sheet("pi") for cell in row)
    assert order.source.read_bytes() == order.original


def test_g_tampered_outputs_and_order_review_expiry(order, monkeypatch):
    review = order.call("review", ("pi",))
    issued = int(review["review_token"].split(".")[0])
    monkeypatch.setattr(doc.time, "time", lambda: issued + doc.REVIEW_SECONDS)
    monkeypatch.setattr(doc, "approve_on_desktop", lambda _: pytest.fail("Approval called"))
    with pytest.raises(doc.DocumentError, match="已过期"):
        order.call("formal", ("pi",), review_token=review["review_token"])
    order.output.mkdir(parents=True)
    customer_file = order.output / f"{order.order}_pi.xlsx"
    customer_file.write_bytes(order.original)
    order.call("draft", ("pi",))
    assert order.file("pi") != customer_file
    assert customer_file.read_bytes() == order.original


def test_interruption_after_first_file_keeps_complete_current_and_allows_retry(order, monkeypatch):
    order.call("draft", ALL)
    baseline = order.status()
    old_files = {kind: Path(record["path"]).read_bytes()
                 for kind, record in baseline["documents"].items()}
    write = doc.write_draft

    def stop_after_pi(path, data, order_no, kind, missing, version):
        if kind == "pl":
            raise PermissionError("simulated interruption")
        write(path, data, order_no, kind, missing, version)

    order.data["items"][0]["quantity"] = 20000
    with monkeypatch.context() as injected:
        injected.setattr(doc, "write_draft", stop_after_pi)
        with pytest.raises(PermissionError, match="interruption"):
            order.call("draft", ALL)
    pending = order.status()
    assert pending["documents"] == baseline["documents"]
    assert pending["pending_attempts"] == 1
    completed = order.call("draft", ALL)
    assert all(result["file"]["version"] == 2 for result in completed["documents"].values())
    assert order.status()["receipt"]["changed"] == list(doc.DOCUMENT_NAMES)
    assert order.status()["pending_attempts"] == 0
    assert all(Path(baseline["documents"][kind]["path"]).read_bytes() == before
               for kind, before in old_files.items())


def test_abrupt_interruption_keeps_uncommitted_pi_out_of_receipt(order):
    order.call("draft", ("ci", "pl"))
    before = order.status()
    child = """
import os
import sys
from pathlib import Path
from workbuddy.scripts import documents as doc

write = doc.write_draft
def exit_after_pi(path, data, order, kind, missing, version):
    write(path, data, order, kind, missing, version)
    if kind == "pi":
        os._exit(91)
doc.write_draft = exit_after_pi
doc.run(Path(sys.argv[1]), 'draft', sys.argv[2], ('pi', 'ci', 'pl'))
"""
    result = subprocess.run([sys.executable, "-B", "-c", child, str(order.root), order.order])
    assert result.returncode == 91
    current = order.status()
    assert current["documents"] == before["documents"]
    assert current["pending_attempts"] == 1
    recovered = order.call("draft", ALL, include_input=False)
    assert recovered["receipt"]["changed"] == ["pi"]
    assert set(order.status()["documents"]) == set(ALL)
    assert order.source.read_bytes() == order.original


def test_committed_receipt_survives_lost_formal_response_and_blocks_stale_retry(order, monkeypatch):
    order.actual()
    calls = []
    monkeypatch.setattr(doc, "approve_on_desktop", lambda text: calls.append(text) or True)
    review = order.call("review", ("ci", "pl"))
    commit = doc.OrderStore.commit

    def lose_response(self, attempt, state):
        commit(self, attempt, state)
        raise InterruptedError("lost command response after commit")

    with monkeypatch.context() as injected:
        injected.setattr(doc.OrderStore, "commit", lose_response)
        with pytest.raises(InterruptedError):
            order.call("formal", ("ci", "pl"), review_token=review["review_token"])
    outcome = order.status()
    assert outcome["status"] == "committed"
    assert outcome["receipt"] == {"action": "formal", "requested": ["pl", "ci"], "changed": ["pl", "ci"]}
    assert all(x["status"] == "formal" for x in outcome["documents"].values())
    with pytest.raises(doc.DocumentError, match="重新核对"):
        order.call("formal", ("ci", "pl"), review_token=review["review_token"])
    assert len(calls) == 1
    assert order.status() == outcome


def test_document_generation_needs_no_unlink_rename_or_temp_worksheet(order, monkeypatch):
    order.actual()
    monkeypatch.setattr(doc, "approve_on_desktop", lambda _: True)
    order.call("draft", ALL)
    review = order.call("review", ALL)

    def forbidden(*args, **kwargs):
        pytest.fail("WorkBuddy document path attempted destructive scratch cleanup")

    with monkeypatch.context() as injected:
        for operation in ("remove", "unlink", "rename", "replace", "rmdir", "link"):
            injected.setattr(os, operation, forbidden)
        result = order.call("formal", ALL, review_token=review["review_token"])
        assert result["status"] == "committed"
        assert all(record["status"] == "formal" for record in order.status()["documents"].values())
    assert set(order.status()["documents"]) == set(ALL)


@pytest.mark.parametrize("claim", [
    ["source", "Quote!E2"], ["source", "Shipment!B7"], ["confirmed", "用户已核对"],
])
def test_quote_only_cannot_grant_formal_ci_or_pl(order, claim, monkeypatch):
    order.actual(manual=True)
    for key in order.data["evidence"]:
        if key.startswith("items.") and key.rsplit(".", 1)[-1] in (
            "shipped_quantity", "net_kg", "invoice_unit_price", "cartons"
        ):
            order.data["evidence"][key] = claim
    monkeypatch.setattr(doc, "approve_on_desktop", lambda *_a, **_k: pytest.fail("unexpected pop-up"))
    review = order.call("review", ("ci", "pl"))
    assert "review_token" not in review
    assert not any(item["can_issue"] for item in review["documents"].values())
    assert "items.1.shipped_quantity" in review["unverified_actuals"]
    draft = order.call("draft", ("ci", "pl"))
    assert draft["documents"]["ci"]["amount"] is None
    assert any(row[:2] == ("实际总毛重 (kg)", "待确认") for row in order.sheet("pl"))


@pytest.mark.parametrize("wrong", ["column", "row", "value", "unit"])
def test_actual_document_reference_has_to_match_field_product_and_value(order, wrong):
    order.actual()
    key = "items.1.shipped_quantity"
    if wrong == "column":
        order.data["evidence"][key] = ["source", "Shipment!C5"]
    elif wrong == "row":
        order.data["items"][0]["shipped_quantity"] = 2000
        order.data["evidence"][key] = ["source", "Shipment!B6"]
    elif wrong == "value":
        order.data["items"][0]["shipped_quantity"] = 9999
    else:
        # Where a shipment unit column is present, it is part of the actual quantity evidence.
        workbook = load_workbook(order.sources[-1])
        workbook.active["F4"] = "unit"
        workbook.active["F5"] = "kg"
        workbook.save(order.sources[-1])
        workbook.close()
    result = order.call("review", ("ci", "pl"))
    assert key in result["unverified_actuals"]
    assert "review_token" not in result


def test_manual_verification_is_real_separate_and_survives_quote_only_revision(order, monkeypatch):
    order.actual(manual=True)
    review = order.call("review", ("ci", "pl"))
    assert review["manual_verification_pending"]
    assert "review_token" not in review
    seen = []
    def ask(text, *, verifying_actuals=False):
        seen.append((verifying_actuals, text))
        return len(seen) > 1
    monkeypatch.setattr(doc, "approve_on_desktop", ask)
    with pytest.raises(doc.DocumentError, match="未确认"):
        order.call("confirm-actuals")
    assert order.status()["status"] == "not_committed"
    before = order.call("confirm-actuals")
    assert before["status"] == "actuals_verified"
    assert order.call("confirm-actuals") == before and len(seen) == 2
    assert seen[1][0] and "实际出货数量：1000" in seen[1][1]
    review = order.call("review", ("ci", "pl"))
    assert "review_token" in review and not review["manual_verification_pending"]
    order.data["items"][0]["quantity"] = 20000
    with pytest.raises(doc.DocumentError, match="重新核对"):
        order.call("formal", ("ci", "pl"), review_token=review["review_token"])
    second = order.call("review", ("ci", "pl"))
    assert second["documents"]["ci"]["items"][0]["shipped_quantity"] == 1000
    order.data["items"][0]["net_kg"] = 99
    assert "review_token" not in order.call("review", ("ci", "pl"))


@pytest.mark.parametrize("basis,currency,qty,kg,price,total,words", [
    ("CNY per 1,000 PCS", "CNY", 2500, 250, 364, 910, "NINE HUNDRED TEN"),
    ("EUR/KG", "EUR", 2500, 250, .8, 200, "TWO HUNDRED"),
    ("USD/MT", "USD", 2500, 250, 800, 200, "TWO HUNDRED"),
    ("USD/PC", "USD", 2500, 250, .004002, 10.01, "TEN AND ONE CENTS"),
])
def test_invoice_approval_to_workbook_amount(
    order, monkeypatch, basis, currency, qty, kg, price, total, words,
):
    import re
    from decimal import ROUND_HALF_UP, Decimal
    order.data["details"].update(currency=currency, price_unit=basis)
    order.write_terms_source()
    order.data["evidence"]["details.price_unit"] = ["confirmed", "Synthetic price basis"]
    order.data["items"] = [dict(description="Demo fastener", quantity=qty, unit="pcs",
                               unit_price=price, quoted_weight_kg=kg)]
    order.data["evidence"] = {
        key: value for key, value in order.data["evidence"].items() if key.startswith("details.")
    }
    for key in order.data["items"][0]:
        order.data["evidence"][f"items.1.{key}"] = ["confirmed", "Synthetic quotation"]
    order.actual(manual=True)
    order.data["items"][0]["net_kg"] = kg
    order.data["details"]["gross_kg"] = kg + 17
    monkeypatch.setattr(doc, "approve_on_desktop", lambda *_args, **_kwargs: True)
    order.call("confirm-actuals")
    review = order.call("review", ("pi", "ci"))
    assert [review["documents"][kind]["amount"] for kind in ("pi", "ci")] == [total] * 2
    outcome = order.call("formal", ("pi", "ci"), review_token=review["review_token"])
    for kind, amount_col in (("pi", 15), ("ci", 17)):
        record = outcome["documents"][kind]["file"]
        assert record["status"] == "formal"
        source = Path(record["path"])
        with_formula = load_workbook(source)
        sheet = with_formula.active
        letter = get_column_letter(amount_col)
        total_row = next(cell.row for cell in sheet["A" if kind == "pi" else "C"]
                         if cell.value == "TOTAL:")
        sum_formula = re.fullmatch(r"=SUM\(([A-Z]+)(\d+):([A-Z]+)(\d+)\)",
                                   sheet.cell(total_row, amount_col).value)
        assert sum_formula and sum_formula[1] == letter and sum_formula[3] == letter
        amounts = []
        for row_number in range(int(sum_formula[2]), int(sum_formula[4]) + 1):
            formula = sheet.cell(row_number, amount_col).value
            if formula is None:
                continue
            match = re.fullmatch(r"=ROUND\(([A-Z]+\d+)(?:/(\d+))?\*([A-Z]+\d+),2\)", formula)
            assert match, formula
            amount = Decimal(str(sheet[match[1]].value)) / int(match[2] or 1)
            amount *= Decimal(str(sheet[match[3]].value))
            amounts.append(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        assert len(amounts) == 1 and float(sum(amounts)) == pytest.approx(total)
        assert sheet.cell(total_row, amount_col - 1).value == currency
        if kind == "ci":
            assert f"SAY: {currency} {words} ONLY." in [cell.value for cell in sheet["A"]]
        with_formula.close()


@pytest.mark.parametrize("basis,currency,needle", [
    ("EUR/KG", "EUR", "缺少计价净重 (kg)"),
    ("USD/MT", "USD", "缺少计价净重 (kg)"),
    ("EUR/KG", "USD", "不一致"),
    ("USD/BOX", "USD", "无法识别"),
])
def test_unresolved_pricing_never_gets_formal_approval(order, basis, currency, needle):
    order.data["details"].update(currency=currency, price_unit=basis)
    order.write_terms_source()
    book = load_workbook(order.source)
    book.active["G1"] = f"Unit Price ({basis})"
    book.save(order.source)
    book.close()
    review = order.call("review", ("pi",))
    assert not review["documents"]["pi"]["can_issue"]
    assert needle in " ".join(review["documents"]["pi"]["missing"])
    assert "review_token" not in review


def test_pricing_upgrade_does_not_deliver_or_reuse_old_workbook(order, monkeypatch):
    monkeypatch.setattr(doc, "approve_on_desktop", lambda _: True)
    revision = doc.PRICING_REVISION
    monkeypatch.setattr(doc, "PRICING_REVISION", "OLD")
    review = order.call("review", ("pi",))
    old = order.call("formal", ("pi",), review_token=review["review_token"])
    old_file = old["documents"]["pi"]["file"]
    old_bytes = Path(old_file["path"]).read_bytes()
    monkeypatch.setattr(doc, "PRICING_REVISION", revision)
    assert order.status()["blocked_documents"] == ["pi"]
    assert Path(old_file["path"]).read_bytes() == old_bytes
    with pytest.raises(doc.DocumentError, match="重新核对"):
        order.call("formal", ("pi",), review_token=review["review_token"])
    review = order.call("review", ("pi",))
    new = order.call("formal", ("pi",), review_token=review["review_token"])
    assert new["documents"]["pi"]["file"]["version"] == old_file["version"] + 1


@pytest.mark.parametrize("header,expected", [
    ("Gross Weight (kg)", None),
    ("Net Weight (lb)", None),
    ("Net Weight", None),
    ("Net Weight (kg)", 200),
])
def test_pi_weight_must_match_the_quoted_product_and_header(order, header, expected):
    order.data["details"].update(currency="EUR", price_unit="EUR/KG")
    order.write_terms_source()
    item = order.data["items"][0]
    item.update(unit_price=.8, quoted_weight_kg=250)
    order.data["items"] = [item]
    order.data["evidence"] = {
        key: entry for key, entry in order.data["evidence"].items()
        if key.startswith(("details.", "items.1."))
    }
    order.data["evidence"]["items.1.quoted_weight_kg"] = ["source", "Quote!H2"]
    book = load_workbook(order.source)
    book.active["G1"] = "Unit Price (EUR/KG)"
    book.active["G2"] = .8
    book.active["H1"] = header
    book.active["H2"] = 250
    book.save(order.source)
    book.close()
    review = order.call("review", ("pi",))
    assert review["documents"]["pi"]["amount"] == expected
    assert review["documents"]["pi"]["can_issue"] == (expected is not None)
    assert ("review_token" in review) == (expected is not None)


def test_currency_conflict_blocks_pi_and_ci_but_leaves_pl_ready(order):
    order.actual()
    order.data["details"]["payment"] = "Payment in USD"
    order.write_terms_source()
    review = order.call("review", ALL)
    assert all(not review["documents"][kind]["can_issue"] for kind in ("pi", "ci"))
    assert all("币种 USD 与计价币种 CNY 不一致" in " ".join(review["documents"][kind]["missing"])
               for kind in ("pi", "ci"))
    assert review["documents"]["pl"]["can_issue"]


@pytest.mark.parametrize("header,reference", [
    ("Unit Price (EUR/KG)", "Quotation!H18"),
    ("Unit Price (EUR/PC)", "Quotation!H19"),
    ("Unit Price", "Quotation!H18"),
    ("Unit Price (EUR/KG) (EUR/PC)", "Quotation!H18"),
    ("Historical Price (EUR/PC)", "Quotation!H18"),
])
def test_price_basis_source_must_prove_the_claim(order, header, reference):
    book = load_workbook(order.source)
    book.active.title = "Quotation"
    book.active["H18"] = header
    book.save(order.source)
    book.close()
    order.data["details"].update(currency="EUR", price_unit="EUR/PCS")
    order.write_terms_source()
    order.data["evidence"]["details.price_unit"] = ["source", reference]
    order.actual()
    review = order.call("review", ("pi", "ci"))
    assert "details.price_unit" in review["unverified_actuals"]
    assert "review_token" not in review
    assert all(not invoice["can_issue"] and invoice["amount"] is None
               for invoice in review["documents"].values())


@pytest.mark.parametrize("header,basis,total", [
    ("Unit Price (CNY per 1,000 PCS)", "CNY/MPCS", 10),
    ("USD/公吨", "USD/TON", 2.5),
    ("Unit Price EUR/KG", "EUR/KGS", 2500),
    ("Unit Price（USD/MT）", "USD/TON", 2.5),
])
def test_source_price_basis_aliases_are_equal(order, header, basis, total):
    book = load_workbook(order.source)
    book.active["G1"] = header
    book.active["H1"] = "Net Weight (kg)"
    book.active["H2"] = 250
    book.save(order.source)
    book.close()
    order.data["details"].update(currency=basis[:3], price_unit=basis)
    order.write_terms_source()
    order.data["items"] = order.data["items"][:1]
    order.data["evidence"] = {
        key: value for key, value in order.data["evidence"].items()
        if key.startswith(("details.", "items.1."))
    }
    order.data["items"][0]["quoted_weight_kg"] = 250
    order.data["evidence"]["items.1.quoted_weight_kg"] = ["source", "Quote!H2"]
    review = order.call("review", ("pi",))
    assert review["documents"]["pi"]["can_issue"]
    assert review["documents"]["pi"]["amount"] == total
    assert not review["unverified_actuals"]
    assert "review_token" in review


def test_explicit_price_change_requires_its_own_confirmation_and_new_review(order, monkeypatch):
    order.data["details"].update(currency="EUR", price_unit="EUR/KG")
    order.write_terms_source()
    book = load_workbook(order.source)
    book.active["G1"] = "Unit Price (EUR/KG)"
    book.active["H1"] = "Net Weight (kg)"
    for index, item in enumerate(order.data["items"], 2):
        book.active[f"H{index}"] = item["quoted_weight_kg"] = 250
        order.data["evidence"][f"items.{index - 1}.quoted_weight_kg"] = ["source", f"Quote!H{index}"]
    book.save(order.source)
    book.close()
    old = order.call("review", ("pi",))["review_token"]
    order.data["details"]["price_unit"] = "EUR/PC"
    order.data["evidence"]["details.price_unit"] = ["confirmed", "User requested EUR per piece"]
    pending = order.call("review", ("pi",))
    assert pending["manual_verification_pending"]
    assert "details.price_unit" in pending["unverified_actuals"]
    assert "review_token" not in pending and not pending["documents"]["pi"]["can_issue"]
    seen = []

    def confirm(message, *, verifying_actuals=False):
        seen.append((verifying_actuals, message))
        return True

    monkeypatch.setattr(doc, "approve_on_desktop", confirm)
    assert order.call("confirm-actuals")["status"] == "actuals_verified"
    assert seen[0][0] and "计价单位：EUR/PC" in seen[0][1]
    updated = order.call("review", ("pi",))
    assert updated["documents"]["pi"]["can_issue"]
    assert updated["documents"]["pi"]["amount"] == 910000
    assert updated["review_token"] != old
    with pytest.raises(doc.DocumentError, match="重新核对"):
        order.call("formal", ("pi",), review_token=old)
    assert len(seen) == 1
    issued = order.call("formal", ("pi",), review_token=updated["review_token"])
    assert issued["documents"]["pi"]["file"]["status"] == "formal"
    assert len(seen) == 2 and not seen[1][0]


@pytest.mark.parametrize("field,value,changed_amount", [
    ("unit_price", .82, 2050),
    ("description", "Other fictional part", 1800),
    ("spec", "M12", 1800),
    ("price_unit", "EUR/MPCS", 1.8),
])
def test_manual_pricing_attestation_binds_displayed_terms(order, monkeypatch, field, value, changed_amount):
    order.data["details"].update(currency="EUR", price_unit="EUR/PCS")
    order.write_terms_source()
    order.data["items"] = order.data["items"][:1]
    order.data["items"][0].update(quantity=2500, unit_price=.72)
    order.data["evidence"] = {
        key: entry for key, entry in order.data["evidence"].items()
        if key.startswith(("details.", "items.1."))
    }
    order.data["evidence"]["details.price_unit"] = ["confirmed", "Synthetic repricing"]
    for key in order.data["items"][0]:
        order.data["evidence"][f"items.1.{key}"] = ["confirmed", "Fictional user amendment"]
    # An RC3 record contained the basis and product context but omitted the price.
    legacy_facts = doc.manual_facts(order.data)
    del legacy_facts["fields"]["items.1.unit_price"]
    doc.OrderStore(order.root, order.order).confirm_manual(doc.digest(doc.json_bytes(legacy_facts)))
    assert "review_token" not in order.call("review", ("pi",))

    prompts = []

    def confirm(message, *, verifying_actuals=False):
        assert verifying_actuals
        prompts.append(message)
        return True

    monkeypatch.setattr(doc, "approve_on_desktop", confirm)
    order.call("confirm-actuals")
    assert all(e in prompts[0] for e in ("Demo part 1", "M3", "Steel", "Zinc", "EUR/PCS", "报价单价：0.72"))
    original = order.call("review", ("pi",))
    assert original["documents"]["pi"]["amount"] == 1800
    target = order.data["details"] if field == "price_unit" else order.data["items"][0]
    target[field] = value
    pending = order.call("review", ("pi",))
    assert pending["manual_verification_pending"]
    assert not pending["documents"]["pi"]["can_issue"] and "review_token" not in pending
    order.call("confirm-actuals")
    assert len(prompts) == 2 and str(value) in prompts[1]
    revised = order.call("review", ("pi",))
    assert revised["documents"]["pi"]["amount"] == changed_amount
    assert revised["review_token"] != original["review_token"]
    with pytest.raises(doc.DocumentError, match="重新核对"):
        order.call("formal", ("pi",), review_token=original["review_token"])


def test_manual_price_change_without_changing_source_basis_is_gated(order, monkeypatch):
    order.data["items"][0]["unit_price"] = .72
    order.data["evidence"]["items.1.unit_price"] = ["confirmed", "User amended the quoted price"]
    review = order.call("review", ("pi",))
    assert "items.1.unit_price" in review["unverified_actuals"]
    assert "review_token" not in review
    prompts = []
    monkeypatch.setattr(doc, "approve_on_desktop", lambda message, **_: prompts.append(message) or True)
    order.call("confirm-actuals")
    assert all(e in prompts[0] for e in ("Demo part 1", "计价单位：CNY/MPCS", "报价单价：0.72"))
    assert "review_token" in order.call("review", ("pi",))
    order.data["items"][0]["unit_price"] = .82
    assert "review_token" not in order.call("review", ("pi",))


@pytest.mark.parametrize("unit,quantity,kg,payment,delivery,issue", [
    ("kgs", 250, 200, "Payment in EUR", "FOB Qingdao", False),
    ("mt", .25, 250, "Payment in EUR", "CIF Rotterdam", True),
    ("公吨", .25, 200, "Payment in EUR", "FOB Qingdao", False),
    ("pcs", 2500, 250, "30% T/T advance, 70% before shipment", "FOB Qingdao", True),
    ("公斤", 250, 250.0, "L/C 30 days", "FOB Qingdao", True),
    ("kg", 250, 250, "30% T/T in USD", "FOB Qingdao", False),
    ("kg", 250, 250, "L/C in USD", "FOB Qingdao", False),
    ("kg", 250, 250, "Payment before shipment", "FOB Qingdao (USD)", False),
    ("kg", 250, 250, "美元结算", "FOB Qingdao", False),
])
def test_weight_and_terms_control_pi_ci_review(order, unit, quantity, kg, payment, delivery, issue):
    order.data["details"].update(currency="EUR", price_unit="EUR/KG", payment=payment,
                                 delivery=delivery)
    order.write_terms_source()
    row = order.data["items"][0]
    row.update(unit=unit, quantity=quantity, quoted_weight_kg=kg, unit_price=.8)
    order.data["items"] = [row]
    order.data["evidence"] = {k: v for k, v in order.data["evidence"].items()
                              if k.startswith(("details.", "items.1."))}
    order.data["evidence"]["items.1.quoted_weight_kg"] = ["source", "Quote!H2"]
    quote = load_workbook(order.source)
    for cell, value in {"G1": "Unit Price (EUR/KG)", "H1": "Net Weight (kg)", "E2": quantity,
                        "F2": unit, "G2": .8, "H2": kg}.items():
        quote.active[cell] = value
    quote.save(order.source)
    quote.close()
    order.actual()
    row["net_kg"] = kg
    order.data["details"]["gross_kg"] = kg + 10
    shipment = load_workbook(order.sources[1])
    shipment.active["B2"] = kg + 10
    shipment.active["D5"] = kg
    shipment.save(order.sources[1])
    shipment.close()
    review = order.call("review", ("pi", "ci"))
    assert not review["unverified_actuals"]
    assert ("review_token" in review) == issue
    for result in review["documents"].values():
        assert result["can_issue"] == issue
        assert result["amount"] == (200 if issue else None)
        if not issue:
            assert "不一致" in " ".join(result["missing"])


def test_pl_preserves_verified_line_gross_weights(order, tmp_path):
    order.actual()
    shipment = order.sources[-1]
    book = load_workbook(shipment)
    sheet = book.active
    sheet["F4"] = "Gross Weight (kg)"
    for i, gross in enumerate([5, 10, 14, 18, 23, 27.5], 1):
        sheet.cell(i + 4, 6, gross)
        order.data["items"][i - 1]["line_gross_kg"] = gross
        order.data["evidence"][f"items.{i}.line_gross_kg"] = ["source", f"Shipment!F{i + 4}"]
    book.save(shipment)
    book.close()
    review = order.call("review", ("pl",))
    assert review["documents"]["pl"]["can_issue"]
    out = tmp_path / "rendered-pl.xlsx"
    doc.write_formal(out, order.data, order.order, "pl", 1)
    book = load_workbook(out)
    rows = list(book.active.values)
    book.close()
    assert [r[6] for r in rows if isinstance(r[0], int)] == [5, 10, 14, 18, 23, 27.5]
    assert next(r[6] for r in rows if "TOTAL:" in r) == 97.5

    # Skipping a populated source cell or referring to the next SKU must block issuance.
    evidence = order.data["evidence"]
    for ref in ("Shipment!F6", None):
        if ref:
            evidence["items.1.line_gross_kg"] = ["source", ref]
        else:
            del evidence["items.1.line_gross_kg"], order.data["items"][0]["line_gross_kg"]
        blocked = order.call("review", ("pl",))
        assert "items.1.line_gross_kg" in blocked["unverified_actuals"]
        assert "review_token" not in blocked


@pytest.mark.parametrize("pallets,expected", [
    (None, []), (0, []), (1, ["PACKED IN 1 PALLET ONLY."]), (2, ["PACKED IN 2 PALLETS ONLY."]),
])
def test_formal_pl_pallet_statement(order, tmp_path, pallets, expected):
    order.actual()
    if pallets is not None:
        source = order.sources[-1]
        book = load_workbook(source)
        sheet = book.active
        sheet.append(["pallets", pallets])
        reference = f"Shipment!B{sheet.max_row}"
        book.save(source)
        book.close()
        order.data["details"]["pallets"] = pallets
        order.data["evidence"]["details.pallets"] = ["source", reference]
    assert order.call("review", ("pl",))["documents"]["pl"]["can_issue"]
    out = tmp_path / "packing-list.xlsx"
    doc.write_formal(out, order.data, order.order, "pl", 1)
    wb = load_workbook(out, read_only=True)
    try:
        footer = [r[0] for r in wb.active.values if isinstance(r[0], str)]
        assert [text for text in footer if text.startswith("PACKED IN ")] == expected
        assert "PACKING: Verified cartons" in footer
    finally:
        wb.close()


def two_line_packing(order, gross_weights, total):
    """Supply the verified M8/M12 packing record, with independently optional gross weights."""
    order.data["items"] = order.data["items"][:2]
    order.data["evidence"] = {k: v for k, v in order.data["evidence"].items()
                              if k.startswith(("details.", "items.1.", "items.2."))}
    quote = load_workbook(order.source)
    for i, (row, sku) in enumerate(zip(order.data["items"], ("M8", "M12"), strict=True), 2):
        row["description"] = f"TEST-{sku}"
        row["spec"] = sku
        quote.active[f"A{i}"] = row["description"]
        quote.active[f"B{i}"] = sku
    quote.save(order.source)
    quote.close()
    order.actual()
    shipment = order.sources[-1]
    book = load_workbook(shipment)
    sheet = book.active
    sheet["F4"] = "Gross Weight (kg)"
    sheet["B2"] = order.data["details"]["gross_kg"] = total
    for i, (row, qty, net, cartons, gross) in enumerate(zip(
        order.data["items"], (1200, 800), (24, 32), (3, 2), gross_weights, strict=True
    ), 1):
        row.update(shipped_quantity=qty, net_kg=net, cartons=cartons)
        sheet[f"B{i+4}"], sheet[f"D{i+4}"], sheet[f"E{i+4}"] = qty, net, cartons
        if gross is not None:
            sheet[f"F{i+4}"] = row["line_gross_kg"] = gross
            order.data["evidence"][f"items.{i}.line_gross_kg"] = ["source", f"Shipment!F{i+4}"]
    book.save(shipment)
    book.close()


def test_mixed_packing_lower_bound_rejects_before_confirmation(order, monkeypatch):
    two_line_packing(order, (50, None), 82)
    order.call("draft", ("pl",))
    monkeypatch.setattr(doc, "approve_on_desktop", lambda _: True)  # seed a prior formal test file
    token = order.call("review", ("pl",))["review_token"]
    order.call("formal", ("pl",), review_token=token)
    previous_review = order.call("review", ("pl",))["review_token"]
    order_dir = order.root / ".workbuddy-orders" / order.order

    def committed_bytes():
        return {p.relative_to(order_dir): p.read_bytes() for p in order_dir.rglob("*") if p.is_file()}

    before = committed_bytes()
    assert any(p.suffix == ".xlsx" for p in before)
    shipment = order.sources[-1]
    book = load_workbook(shipment)
    book.active["B2"] = order.data["details"]["gross_kg"] = 62
    book.save(shipment)
    book.close()
    monkeypatch.setattr(doc, "approve_on_desktop", lambda *_: pytest.fail("unexpected confirmation"))
    for action in ("check", "review"):
        result = order.call(action, ("pl",))
        assert not result["unverified_actuals"]
        assert not result["documents"]["pl"]["can_issue"]
        assert "review_token" not in result
        assert any("82" in msg for msg in result["documents"]["pl"]["missing"])
    with pytest.raises(doc.DocumentError, match="没有可正式出单"):
        order.call("formal", ("pl",), review_token=previous_review)
    assert committed_bytes() == before


@pytest.mark.parametrize("weights,total", [
    ((27.6, 34.4), 62), ((50, None), 82), ((50, None), 84), ((None, None), 62),
])
def test_formal_packing_lower_bound_does_not_fill_blank_weights(order, monkeypatch, weights, total):
    two_line_packing(order, weights, total)
    review = order.call("review", ("pl",))
    assert review["documents"]["pl"]["can_issue"]
    monkeypatch.setattr(doc, "approve_on_desktop", lambda _: True)  # test-only desktop decision
    issued = order.call("formal", ("pl",), review_token=review["review_token"])
    assert issued["documents"]["pl"]["file"]["status"] == "formal"
    assert order.files() == ["pl.xlsx"]
    rows = order.sheet("pl")
    assert [row[2:7] for row in rows if isinstance(row[0], int)] == [
        (3, 8, 1200, 24, weights[0]), (2, 16, 800, 32, weights[1]),
    ]
    assert next(row[2:7] for row in rows if row[1] == "TOTAL:") == (5, None, 2000, 56, total)
