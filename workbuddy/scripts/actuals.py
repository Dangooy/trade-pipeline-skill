"""Verify pricing, invoice, shipment and packing fields against their source cells."""
import re
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from unicodedata import normalize
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.cell import column_index_from_string
from openpyxl.utils.exceptions import InvalidFileException

HEADER_LIMIT = 80
ROW_LIMIT = 5000
ITEM_FIELDS = {
    "shipped_quantity": ("shipped quantity", "actual shipped qty", "实发数量", "实际出货数量"),
    "invoice_unit_price": ("invoice unit price", "actual invoice price", "开票单价", "实际开票单价"),
    "net_kg": ("net kg", "net weight kg", "actual net weight kg", "实际净重 kg", "净重 kg"),
    "line_gross_kg": ("gross kg", "gross weight kg", "line gross kg", "line gross weight kg",
                      "actual gross weight kg", "毛重 kg", "行毛重 kg", "实际毛重 kg"),
    "cartons": ("cartons", "actual cartons", "carton count", "箱数", "实际箱数"),
}
DETAIL_FIELDS = {
    "ci_number": ("ci number", "commercial invoice no", "invoice number", "商业发票号", "开票编号"),
    "gross_kg": ("gross kg", "total gross weight kg", "actual gross kg", "实际总毛重 kg", "总毛重 kg"),
    "packing": ("packing", "packing description", "实际包装", "包装说明"),
    "pallets": ("pallets", "pallet count", "actual pallets", "托盘数", "实际托盘数"),
    "measurement_m3": ("measurement m3", "total measurement m3", "实际总体积 m3", "总体积 m3"),
}
PRODUCT_FIELDS = ("description", "spec", "material", "finish", "unit")
PRICE_FIELDS = ("unit_price", "invoice_unit_price")
DESCRIPTION_HEADERS = (
    "description", "product", "item description", "product description", "commodity description",
    "name of commodity", "name of commodity and specifications", "品名", "商品名称", "产品描述",
)
SPEC_HEADERS = ("spec", "specification", "规格", "型号")
UNIT_HEADERS = ("uom", "unit", "qty unit", "quantity unit", "计量单位", "数量单位", "单位")
CELL = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,4})", re.I)
QUOTE = re.compile(r"quot(?:e|ation)|proforma|询价|报价|形式发票")
ACTUAL = re.compile(
    r"shipment|dispatch|packing list|commercial invoice|actual packing|actuals|"
    r"出货|实发|发运|装箱|商业发票|实际开票|出库"
)


def norm(value):
    return " ".join(re.sub(r"[^\w]|_", " ", str(value or "").casefold()).split())


def normalize_unit(unit):
    return {
        "pc": "pcs", "pcs": "pcs", "件": "pcs",
        "kg": "kgs", "kgs": "kgs", "千克": "kgs", "公斤": "kgs",
        "t": "tons", "mt": "tons", "ton": "tons", "tons": "tons", "吨": "tons", "公吨": "tons",
    }.get(norm(unit))


def actual_entries(data):
    for key, value in data["details"].items():
        yield f"details.{key}", value
    for number, item in enumerate(data["items"], 1):
        for key, value in item.items():
            yield f"items.{number}.{key}", value


def manual_facts(data):
    """Manual pricing terms, weights and actuals require explicit desktop confirmation."""
    entries = {
        address: value for address, value in actual_entries(data)
        if data["evidence"][address][0] == "confirmed"
    }
    if not entries:
        return {}
    if "details.price_unit" in entries or any(
        address.rpartition(".")[2] in PRICE_FIELDS for address in entries
    ):
        if "price_unit" in data["details"]:
            entries["details.price_unit"] = data["details"]["price_unit"]
        for number, row in enumerate(data["items"], 1):
            for key in PRICE_FIELDS:
                if key in row:
                    entries[f"items.{number}.{key}"] = row[key]
    return {
        "fields": entries,
        "parties": {key: data["details"].get(key) for key in ("seller", "buyer")},
        "products": [{key: row.get(key) for key in PRODUCT_FIELDS} for row in data["items"]],
    }


def same_value(expected, actual):
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        try:
            return Decimal(str(expected)) == Decimal(str(actual).strip())
        except InvalidOperation:
            return False
    if isinstance(actual, (date, datetime)):
        actual = actual.strftime("%Y-%m-%d")
    return isinstance(actual, str) and " ".join(expected.split()) == " ".join(actual.split())


def pricing_basis_matches(expected, cell):
    from trade_pipeline.models.amounts import PricingError, parse_price_unit

    if not isinstance(cell, str):
        return False
    label = normalize("NFKC", cell).strip()
    label = re.sub(
        r"^(?:unit price|current price|price unit|pricing basis|price|"
        r"本次单价|报价单价|单价|计价单位|计价口径|报价)\s*:?\s*",
        "", label, count=1, flags=re.I,
    )
    wrapped = re.fullmatch(r"\(([^()]*)\)", label)
    try:
        return parse_price_unit(wrapped[1] if wrapped else label) == parse_price_unit(expected)
    except PricingError:
        return False


def matches_purpose(sheet_name, *, quote):
    name = norm(sheet_name)
    if quote:
        return not ACTUAL.search(name)
    return ACTUAL.search(name) and not QUOTE.search(name)


def eligible_sheets(path, *, quote=False):
    if path.suffix.lower() != ".xlsx" or path.stat().st_size > 20 * 1024 * 1024:
        return {}
    try:
        workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    except (InvalidFileException, BadZipFile, ValueError, OSError):
        return {}
    try:
        return {
            sheet.title.casefold(): list(sheet.iter_rows(
                min_row=1, max_row=sheet.max_row, max_col=sheet.max_column, values_only=True,
            ))
            for sheet in workbook.worksheets
            if (matches_purpose(sheet.title, quote=quote)
                and sheet.max_row and sheet.max_column
                and sheet.max_row <= ROW_LIMIT and sheet.max_column <= HEADER_LIMIT)
        }
    finally:
        workbook.close()


def locate(reference, sources):
    file_hint, delimiter, locator = reference.rpartition("#")
    if not delimiter:
        locator = reference
    sheet, sep, coordinate = locator.rpartition("!")
    address = CELL.fullmatch(coordinate.strip())
    if not sep or not address:
        return None
    sheet = sheet.strip()
    if sheet.startswith("'") and sheet.endswith("'"):
        sheet = sheet[1:-1].replace("''", "'")
    row = int(address[2]) - 1
    col = column_index_from_string(address[1].upper()) - 1
    matches = [
        (path, sheets[sheet.casefold()]) for path, sheets in sources.items()
        if sheet.casefold() in sheets
        and (not file_hint or file_hint in (path.name, str(path)))
    ]
    if len(matches) != 1:
        return None
    path, rows = matches[0]
    if row >= len(rows) or col >= len(rows[row]):
        return None
    return path, rows, row, col


QUOTE_COLUMNS = {
    "description": DESCRIPTION_HEADERS, "spec": SPEC_HEADERS, "unit": UNIT_HEADERS,
    "material": ("material", "材质", "材料"), "finish": ("finish", "surface treatment", "表面处理"),
    "quantity": ("qty", "quantity", "quoted qty", "quoted quantity", "数量", "报价数量"),
}
COMMERCIAL_LABELS = {
    "seller": ("seller name", "exporter", "卖方", "卖方英文名"), "buyer": ("buyer name", "importer", "买方", "买方英文名"),
    "payment": ("payment terms", "terms of payment", "付款条件", "付款条款"),
    "delivery": ("delivery terms", "terms of delivery", "incoterms", "贸易条件及地点", "贸易术语"),
    "lead_time": ("delivery lead time", "交期"), "currency": ("currency code", "币种", "计价币种"),
    "port_loading": ("port of loading", "装运港", "装运地"), "port_destination": ("destination", "port of destination", "目的地", "目的港"),
    "bank_name": ("bank", "beneficiary bank", "收款银行", "银行名称"), "bank_account": ("account number", "account no", "收款账号"),
    "seller_address": ("卖方地址",), "buyer_address": ("买方地址",), "swift": ("swift code", "bic"),
    "pi_number": ("pi no", "proforma invoice no", "pi 编号"), "date": ("document date", "单据日期"),
}


def price_heading(value):
    """Current quote price header; excludes history, reference, basis and amount columns."""
    from trade_pipeline.models.amounts import PricingError, parse_price_unit
    text = normalize("NFKC", str(value or "")).strip()
    match = re.fullmatch(
        r"(?:(?:current|quoted)\s+(?:unit\s+)?price|unit price|本次单价|报价单价|单价)"
        r"(?:\s*[:：]?\s*\(([^()]+)\)|\s*[:：]?\s+(.+))?", text, re.I)
    label = (match[1] or match[2]) if match else text
    try:
        return True, parse_price_unit(label)
    except PricingError:
        return bool(match), None


def line_address_matches(data, order_row, field, rows, row, col, manual_attested):
    product = data["items"][order_row]
    for possible_header in reversed(rows[:row]):
        labels = [norm(cell) for cell in possible_header]
        if not (set(labels) & set(DESCRIPTION_HEADERS)):
            continue
        if field == "quoted_weight_kg":
            from trade_pipeline.models.amounts import pricing_weight_header

            if not pricing_weight_header(possible_header[col]):
                return False
        elif field == "unit_price":
            from trade_pipeline.models.amounts import PricingError, parse_price_unit
            prices = [(i, basis) for i, cell in enumerate(possible_header)
                      for current, basis in [price_heading(cell)] if current]
            if len(prices) != 1 or prices[0][0] != col or prices[0][1] is None:
                return False
            overriding = manual_attested and data["evidence"].get("details.price_unit", [None])[0] == "confirmed"
            try:
                if not overriding and prices[0][1] != parse_price_unit(data["details"].get("price_unit")):
                    return False
            except PricingError:
                return False
        else:
            headers = ITEM_FIELDS.get(field) or QUOTE_COLUMNS[field]
            if labels[col] not in headers or sum(name in headers for name in labels) != 1:
                return False
        product_col = next(index for index, name in enumerate(labels) if name in DESCRIPTION_HEADERS)
        description = norm(product.get("description"))
        if not description or description != norm(rows[row][product_col]):
            return False
        for index, name in enumerate(labels):
            if name in UNIT_HEADERS and (
                not normalize_unit(product.get("unit"))
                or normalize_unit(rows[row][index]) != normalize_unit(product["unit"])
            ):
                return False
        if product.get("spec") and any(name in SPEC_HEADERS for name in labels):
            spec_col = next(index for index, name in enumerate(labels) if name in SPEC_HEADERS)
            if not norm(product.get("spec")) or norm(product["spec"]) != norm(rows[row][spec_col]):
                return False
            keys = ("description", "spec")
            repeated = [r for r in rows if norm(r[product_col]) == description
                        and norm(r[spec_col]) == norm(product["spec"])]
        else:
            keys = ("description",)
            repeated = [r for r in rows if norm(r[product_col]) == description]
        identity = tuple(norm(product.get(key)) for key in keys)
        return len(repeated) == 1 and sum(
            tuple(norm(item.get(key)) for key in keys) == identity for item in data["items"]
        ) == 1
    return False


def has_line_gross(rows, row):
    for header in reversed(rows[:row]):
        labels = [norm(cell) for cell in header]
        if any(label in DESCRIPTION_HEADERS for label in labels):
            return any(label in ITEM_FIELDS["line_gross_kg"] and rows[row][i] not in (None, "")
                       for i, label in enumerate(labels))
    return False


def verified_data(data, source_paths, manual_attested=False):
    """Return the data safe to pass to writers, and names of rejected proposed facts."""
    accepted = deepcopy(data)
    sources = {}  # Load a workbook only when a field needs proof from that source type.
    rejected = []
    used_cells = set()
    for address, expected in actual_entries(data):
        origin, reference = data["evidence"][address]
        section, _, field = address.rpartition(".")
        valid = origin == "confirmed" and manual_attested
        if origin == "source":
            quote = field not in (*ITEM_FIELDS, *DETAIL_FIELDS)
            if quote not in sources:
                sources[quote] = {
                    Path(path): eligible_sheets(Path(path), quote=quote) for path in source_paths
                }
            applicable = sources[quote]
            if field in COMMERCIAL_LABELS:
                if False not in sources:
                    sources[False] = {Path(p): eligible_sheets(Path(p)) for p in source_paths}
                applicable = {p: sheets | sources[False][p] for p, sheets in applicable.items()}
            match = locate(reference, applicable)
            if match:
                file, rows, row, col = match
                key = (file, id(rows), row, col)
                if field == "price_unit":
                    valid = pricing_basis_matches(expected, rows[row][col])
                elif key not in used_cells and (
                    same_value(expected, rows[row][col]) or
                    (field == "unit" and normalize_unit(expected) and
                     normalize_unit(expected) == normalize_unit(rows[row][col]))
                ):
                    if section == "details":
                        valid = col > 0 and norm(rows[row][col - 1]) in (norm(field), *DETAIL_FIELDS.get(field, ()), *COMMERCIAL_LABELS.get(field, ()))
                    else:
                        index = int(section.split(".")[1]) - 1
                        valid = line_address_matches(data, index, field, rows, row, col, manual_attested)
                        if (valid and field in ("net_kg", "cartons", "shipped_quantity")
                                and "line_gross_kg" not in data["items"][index]
                                and has_line_gross(rows, row)):
                            missing = f"{section}.line_gross_kg"
                            if missing not in rejected:
                                rejected.append(missing)
                    if valid:
                        used_cells.add(key)
        if not valid:
            values = (accepted["details"] if section == "details"
                      else accepted["items"][int(section.split(".")[1]) - 1])
            del values[field]
            del accepted["evidence"][address]
            rejected.append(address)
    return accepted, rejected
