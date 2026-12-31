"""
pipeline/price_updater.py — 报价单单价回写（item_uuid 锚点定位）

禁止使用行号/header offset 方式回写。
通过扫描隐藏列的 item_uuid 定位每行，再读取对应单价列。
"""
import math
import re
from unicodedata import normalize

from openpyxl import load_workbook

from trade_pipeline.models.amounts import PricingError, parse_price_unit

UUID_COL_HEADER = "__item_uuid__"


class PriceUpdateError(Exception):
    """价格回写过程中的致命错误"""
    pass


def _find_anchor(ws) -> tuple[int, int]:
    anchors = [(cell.row, cell.column)
               for row in ws.iter_rows(max_row=min(ws.max_row, 20)) for cell in row
               if str(cell.value or "").strip() == UUID_COL_HEADER]
    if len(anchors) != 1:
        raise PriceUpdateError(f"报价单需要唯一的 UUID 隐藏列表头（{UUID_COL_HEADER}）。")
    return anchors[0]


def _find_price_column(ws, header_row, model) -> int:
    """Only recognize the writer's exact Unit Price label, never a substring."""
    candidates = []
    for cell in ws[header_row]:
        label = " ".join(normalize("NFKC", str(cell.value or "")).split())
        match = re.fullmatch(r"(?:Unit Price|本次单价)\s*(?:\(([^()]*)\))?", label, re.I)
        if match:
            candidates.append((cell, match.group(1)))
    if len(candidates) != 1:
        found = ", ".join(cell.coordinate for cell, _ in candidates) or "无"
        raise PriceUpdateError(f"需要唯一的本次单价列，候选：{found}。")
    cell, raw_basis = candidates[0]
    try:
        expected = parse_price_unit(model.order.price_unit, currency=model.order.currency)
        if raw_basis is None:
            raise PricingError("表头缺少明确的币种和计价单位")
        if parse_price_unit(raw_basis, currency=expected.currency) != expected:
            raise PricingError("表头计价单位与订单不一致")
    except PricingError as exc:
        raise PriceUpdateError(f"单价列表头 {cell.coordinate}：{exc}") from exc
    return cell.column


def update_prices(model, quotation_path: str) -> dict:
    """
    从已填单价的报价单 Excel 读取单价，通过 item_uuid 锚点定位回写到 OrderModel。

    参数:
        model: OrderModel 实例
        quotation_path: 报价单 Excel 路径

    返回:
        {"updated": N, "errors": [...], "warnings": [...]}

    保证:
        即使报价单中插入分组标题行、调整顺序、插入空行，也不会导致单价错位回写。
    """
    with_workbook = load_workbook(quotation_path, data_only=True)
    try:
        return _update_from_sheet(model, with_workbook.active)
    finally:
        with_workbook.close()


def _update_from_sheet(model, ws):
    header_row, uuid_col = _find_anchor(ws)
    price_col = _find_price_column(ws, header_row, model)

    # 构建 uuid → Excel 行号映射
    uuid_to_row: dict[str, int] = {}
    for row in range(header_row + 1, ws.max_row + 1):
        cell_val = ws.cell(row, uuid_col).value
        if cell_val and str(cell_val).strip() and str(cell_val).strip() != UUID_COL_HEADER:
            uid = str(cell_val).strip()
            if uid in uuid_to_row:
                raise PriceUpdateError(f"uuid 重复: '{uid}' 出现在行 {uuid_to_row[uid]} 和 {row}")
            uuid_to_row[uid] = row

    # 构建 uuid → model item 映射
    uuid_to_item: dict[str, object] = {}
    for item in model.items:
        if item.item_uuid in uuid_to_item:
            raise PriceUpdateError(f"模型中 uuid 重复: '{item.item_uuid}'")
        uuid_to_item[item.item_uuid] = item

    # 交叉校验
    errors = []
    warnings = []
    model_uuids = set(uuid_to_item.keys())
    excel_uuids = set(uuid_to_row.keys())

    orphan_model = model_uuids - excel_uuids
    orphan_excel = excel_uuids - model_uuids

    if orphan_model:
        errors.append(
            f"模型中 {len(orphan_model)} 个 item 在 Excel 中未找到: "
            f"{sorted(orphan_model)}"
        )
    if orphan_excel:
        warnings.append(
            f"Excel 中 {len(orphan_excel)} 个 uuid 不在模型中（可能已删除）: "
            f"{sorted(orphan_excel)}"
        )

    meta = getattr(model, "meta", None)
    if getattr(meta, "rfq_evidence", None) is not None or getattr(meta, "parser_model", None) == "verified_mapping_v1":
        from .review_quote import check_mapped_rows
        try:
            check_mapped_rows(model, ws, uuid_to_row)
        except (ValueError, KeyError, TypeError) as exc:
            raise PriceUpdateError(f"映射报价复核失败：{exc}") from exc

    # 读取单价并回写到 model
    pending = []
    for uid, row_num in uuid_to_row.items():
        if uid not in uuid_to_item:
            continue
        price = ws.cell(row_num, price_col).value
        if price is None or str(price).strip() == "":
            if uuid_to_item[uid].unit_price is not None:
                errors.append(f"item {uid} (行{row_num}) 本次单价为空，不沿用旧价")
            else:
                warnings.append(f"item {uid} (行{row_num}) 单价为空，跳过")
            continue
        try:
            if isinstance(price, bool):
                raise ValueError("boolean price")
            price_val = float(price)
        except (ValueError, TypeError):
            errors.append(f"item {uid} (行{row_num}) 单价格式非法: '{price}'")
            continue
        if not math.isfinite(price_val) or price_val < 0:
            errors.append(f"item {uid} (行{row_num}) 单价须为有限非负数: {price_val}")
            continue

        pending.append((uid, price_val))

    if not errors:
        for uid, price_val in pending:
            uuid_to_item[uid].unit_price = price_val
    return {"updated": len(pending) if not errors else 0, "errors": errors, "warnings": warnings}
