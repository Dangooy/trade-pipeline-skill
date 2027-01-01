"""Local, explicit handoff from a verified workbook mapping to a blank-price quote.

Trust the operator's private home directory, never a customer-provided review file.
A digest identifies exact reviewed content, not a signature or business authorization.
"""

import hashlib
import json
import os
import re
import tempfile
from contextlib import ExitStack
from decimal import Decimal
from pathlib import Path

import yaml

from ..models.amounts import parse_price_unit
from ..understanding.assembler import assemble, resolve_entities
from ..understanding.rfq_mapping import snapshot, verified_mapping
from ..understanding.rfq_parts import require
from ..validation.engine import validate_order
from ..writers.quote_writer import QuoteWriter
from .review_gate import decision, recheck


def _store():
    return Path.home() / ".trade-pipeline" / "rfq-v1"


def _encode(record):
    return json.dumps(record, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()


def check_scope(record, confirmed_blanks=None):
    review = record["preview"]
    require(not review["other_sheets"], "有其他工作表，整单范围待核对")
    blank_cells = [v["quantity_cell"] for v in review.get("blank_quantities", [])]
    if blank_cells or confirmed_blanks is not None:
        require(
            blank_cells and confirmed_blanks == ",".join(blank_cells),
            f"空量规格需独立确认排除范围：{','.join(blank_cells)}",
        )
        record["confirmed_exclusions"] = blank_cells
    covered = set(review["reserved_and_total_rows"] + review["verified_weight_totals"])
    if review.get("schedule_total"):
        # The schedule verifier has classified all rows, including dimensions and blanks.
        covered.update(review["skipped_rows"])
    covered.update(v["row"] for v in review.get("verified_preamble", []))
    for b in record["blocks"]:
        covered.add(b.get("header"))
        groups = b.get("groups", [])
        if (groups or "context" in b) and "schedule_total" not in b:
            require(
                groups
                and b.get("context") == b["description"] + str(groups[-1])
                and groups[-1] + 1 == b["rows"][0][0],
                "分组必须逐块对应已核对的标题和首条明细",
            )
        covered.update(groups)
    unexplained = sorted(set(review["skipped_rows"]) - covered)
    require(not unexplained, f"有未解释行，暂停报价：{unexplained[:20]}")
    require(
        not review.get("weight_conflicts"),
        f"件重冲突，暂停报价：{review.get('weight_conflicts', [])[:3]}",
    )
    for field in ("currencies", "modes"):
        values = {v for entry in record["pricing_headers"] for v in entry[field]}
        require(len(values) <= 1, "计价表头冲突，暂停报价")
    record["review_schema"] = "sections-v2"
    record["decision_sha256"] = decision(_store(), record)


def prepare(source, plan, unit, header=None, *, confirmed_blanks=None):
    require(unit in ("pcs", "kgs", "tons"), "需明确件、公斤或吨，不能用件替代对")
    record = verified_mapping(source, plan, expected_unit=unit, expected_header=header)
    check_scope(record, confirmed_blanks)
    raw = _encode(record)
    key = hashlib.sha256(raw).hexdigest()
    root = _store()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not root.is_symlink(), "快照目录不安全")
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as handle:
        tmp = Path(handle.name)
        handle.write(raw)
    try:
        os.replace(tmp, root / key)
    finally:
        tmp.unlink(missing_ok=True)
    return dict(review_id=key, **record)


def _load(source, key):
    require(re.fullmatch("[0-9a-f]{64}", key), "需要本机核对返回的完整摘要")
    path = _store() / key
    require(
        not path.parent.is_symlink() and not path.is_symlink() and path.is_file(),
        "本机无此核对快照",
    )
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == key, "快照已变更，请重新核对")
    record = json.loads(raw)
    require(snapshot(source)[1] == record["source_sha256"], "原件已变更，请重新核对")
    recheck(_store(), record)
    return record


def _line(row):
    qty = Decimal(str(row["quantity"]))
    unit = row["unit"]
    desc = row["description_raw"]
    require(desc.strip() and not desc.lstrip().startswith(("=", "+", "-", "@")), "品名需人工核对")
    require(
        0 < qty < 10**15 and len(qty.normalize().as_tuple().digits) <= 15, "数量超出 Excel 精度"
    )
    weight = None
    if unit == "pcs":
        require(qty == qty.to_integral_value(), "件数须为整数")
    else:
        weight = float(qty * (1000 if unit == "tons" else 1))
    group = row.get("group", "")
    # Retain contextual labels (e.g. a size alone is not a product).
    display = re.sub(r"\s+[-—–]$", "", desc) if "span" in row else desc
    in_desc = " ".join(group.upper().split()) in " ".join(display.upper().split())
    title = display if in_desc else f"{group} / {display}"
    require(
        len(title) <= 32767 and not title.lstrip().startswith(("=", "+", "-", "@")),
        "品名或分组需核对",
    )
    return dict(
        description_raw=desc,
        description=title,
        group_key=group,
        standard=row.get("standard"),
        quantity=row["quantity"],
        unit=unit,
        weight_kg=weight,
    )


def to_order(source, key, config, order, buyer, price_unit):
    record = _load(source, key)
    basis = parse_price_unit(price_unit)
    require("pricing_headers" in record, "旧快照缺少计价核对，须重新验证")
    for entry in record["pricing_headers"]:
        require(
            entry["currencies"] == [basis.currency]
            and (not entry["modes"] or entry["modes"] == [basis.mode.label]),
            f"{entry['cell']} 计价表头与 {basis.label} 不一致，需核对本次报价范围",
        )
    unit = record["expected_unit"]
    require(basis.mode.by_weight == (unit in ("kgs", "tons")), "计价方式与已核对的采购单位不匹配")
    require(buyer in config.get("buyers", {}), "客户 ID 未配置")
    defaults = config.get("format_defaults", {})
    profile = defaults.get("standard_" + basis.currency.lower(), defaults.get("standard", {}))
    require(
        profile.get("currency") == basis.currency and profile.get("terms_id"),
        f"请核实 {basis.currency} 对应的销售主体、币种及条款配置",
    )
    rows = record["preview"]["items"]
    rfq = dict(
        format="standard",
        currency=basis.currency,
        price_unit=basis.label,
        source_file=Path(source).name,
        _parser_model="verified_mapping_v1",
        has_weight=basis.mode.by_weight,
        items=[_line(row) for row in rows],
    )
    model = resolve_entities(assemble(rfq, config, order, hint_buyer_id=buyer), config)
    require(model.refs.buyer_id == buyer, "客户与指定 ID 不一致")
    # Preserve the verified rows separately from the mutable commercial fields.
    model.meta.rfq_evidence = dict(
        review_id=key,
        record=record,
        item_uuids=[i.item_uuid for i in model.items],
        price_unit=basis.label,
    )
    return model


def check_mapped_rows(model, ws, positions):
    """Reconcile by UUID even when a user sorted the quotation before pricing."""
    evidence = model.meta.rfq_evidence
    require(isinstance(evidence, dict), "缺少映射依据")
    record = evidence["record"]
    require(hashlib.sha256(_encode(record)).hexdigest() == evidence["review_id"], "映射依据已修改")
    recheck(_store(), record)
    require(evidence["price_unit"] == model.order.price_unit, "映射报价计价口径已修改")
    originals = dict(zip(evidence["item_uuids"], record["preview"]["items"], strict=True))
    require(
        len(originals) == len(model.items) and originals.keys() == positions.keys(),
        "映射报价明细增删或编号异常",
    )
    for item in model.items:
        i = positions[item.item_uuid]
        line = _line(originals[item.item_uuid])
        fields = ("description_raw", "description", "unit", "quantity", "group_key")
        if line["weight_kg"] is not None:
            fields += ("weight_kg",)
            require(ws.cell(i, 7).value == line["weight_kg"], f"报价第 {i} 行计价重量改变")
        require(
            all(getattr(item, f) == line[f] for f in fields), f"第 {item.no} 项模型与核对依据不符"
        )
        require(
            all(
                ws.cell(i, col).value == line[f]
                for col, f in enumerate(("description", "unit", "quantity"), 3)
            ),
            f"报价第 {i} 行品名、单位或数量改变",
        )


def quote(source, key, config, order, buyer, price_unit, output):
    from .main import _commit_files, _lock_output

    require(re.fullmatch(r"[\w-][\w.-]{0,99}", order) and not order.endswith("."), "订单号不合法")
    model = to_order(source, key, config, order, buyer, price_unit)
    report = validate_order(model)
    # Only the blank price itself is expected at this stage.
    blocking = [r.message for r in report.errors if r.rule_id != "R005"]
    require(not blocking, "；".join(blocking))
    root = Path(output)
    root.mkdir(parents=True, exist_ok=True)
    names = {"model_json": f"{order}_model.json", "quotation_xlsx": f"{order}_quotation.xlsx"}
    with ExitStack() as stack:
        _lock_output(stack, root)
        for name in [*names.values(), *(f"{order}_{x}.xlsx" for x in ("pi", "ci", "pl"))]:
            require(not os.path.lexists(root / name), f"{name} 已存在，请使用独立目录")
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=root)))
        model.to_json(tmp / names["model_json"])
        QuoteWriter(model, config).write(tmp / names["quotation_xlsx"])
        _commit_files([(tmp / n, root / n) for n in names.values()])
    return dict(
        outputs={k: str(root / v) for k, v in names.items()},
        review_id=key,
        lines=len(model.items),
        price_unit=model.order.price_unit,
        pending=[r.message for r in report.errors + report.warnings],
    )


def dispatch(args, parser):
    from .main import config_path

    preparing = args.prepare_quote is not None
    required = (
        {"input", "prepare_quote", "expected_unit"}
        if preparing
        else {
            "input",
            "quote_from_review",
            "buyer",
            "order",
            "price_unit",
            "output_dir",
            "quote_only",
        }
    )
    allowed = required | (
        {"expected_header", "confirmed_blank_cells"} if preparing else {"config_file"}
    )
    supplied = {k for k, v in vars(args).items() if v is not None and v is not False}
    if supplied - allowed or not all(getattr(args, k) for k in required):
        parser.error(
            "映射报价参数缺失或混用，必填 "
            + " ".join("--" + k.replace("_", "-") for k in sorted(required))
        )
    if preparing:
        return prepare(
            args.input,
            args.prepare_quote,
            args.expected_unit,
            args.expected_header,
            confirmed_blanks=args.confirmed_blank_cells,
        )
    # No demo configuration fallback in a confirmed handoff.
    with open(args.config_file or config_path(), encoding="utf-8") as f:
        config = yaml.safe_load(f)
    return quote(
        args.input,
        args.quote_from_review,
        config,
        args.order,
        args.buyer,
        args.price_unit,
        args.output_dir,
    )
