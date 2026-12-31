"""Additional independent lexical guard for experimental prepare. Never edits a plan."""

import re
from openpyxl import load_workbook


def check(source, preview):
    items = [r for r in preview["items"] if "quantity_span" in r]
    if not items:
        return
    wb = load_workbook(source, keep_links=False, data_only=False)
    try:
        for item in items:
            addr = item["quantity_cell"]
            text = str(wb[preview["sheet"]][addr].value).strip()
            start, end = item["quantity_span"]
            if not re.search(r"\s", text[start:end]):
                continue
            # A grouped integer needs an independent boundary before its first digit.
            # In particular do not annex the suffix of a standard or a part number.
            if not re.search(
                r"(?:\d\s*(?:mm|cm|毫米)|(?:qty|quantity)\s*[:=]?|\s[-–—])\s+$", text[:start], re.I
            ):
                raise ValueError(f"{addr} 千位分隔缺少独立边界，可能吞入型号或标准号")
    finally:
        wb.close()
