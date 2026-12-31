"""Read-only reconciliation of staged trade records. No approval or file writes."""

from decimal import Decimal, InvalidOperation
from trade_pipeline.models.currencies import currency_spec
import argparse
import json
from pathlib import Path


def _value(x, *, integral=False):
    try:
        d = Decimal(str(x))
    except (ValueError, InvalidOperation) as e:
        raise ValueError("缺少可验证的数字") from e
    if not d.is_finite() or d <= 0 or d > 10**15 or (integral and d != d.to_integral_value()):
        raise ValueError("数量、净重或金额无效")
    return d


def _text(row, key):
    v = row.get(key)
    if not isinstance(v, str) or not v.strip():
        raise ValueError(f"缺少 {key}")
    return v.strip()


def _read(doc, role, unit, order, currency, issues):
    if (doc.get("order"), doc.get("unit")) != (order, unit):
        raise ValueError("订单或数量单位不一致")
    if role != "pl" and doc.get("currency") != currency:
        raise ValueError("币种不一致")
    lines = doc.get("lines")
    if not isinstance(lines, list) or not lines:
        raise ValueError("缺少明细")
    result = {}
    refs = set()
    amount = Decimal(0)
    rounded_lines = Decimal(0)
    money = currency_spec(currency).money
    for row in lines:
        sku = _text(row, "sku")
        ref = _text(row, "ref")
        if ref in refs or (role != "pl" and sku in result):
            raise ValueError(f"{role} 重复坐标或非唯一行键 {ref}")
        refs.add(ref)
        slot = result.setdefault(sku, dict(qty=Decimal(0), kg=Decimal(0), refs=[]))
        slot["refs"].append(ref)
        qty = _value(row.get("qty"), integral=unit == "pcs")
        kg = _value(row.get("kg"))
        if unit == "kg" and kg != qty:
            raise ValueError(f"{ref} 计重数量与净重不符")
        slot["qty"] += qty
        slot["kg"] += kg
        if role != "pl":
            price = _value(row.get("price"))
            basis = _text(row, "basis")
            divisor = {"pcs": {"PC": 1, "MPCS": 1000}, "kg": {"KG": 1, "TON": 1000}}[unit].get(
                basis
            )
            if divisor is None:
                raise ValueError(f"{ref} 计价基数与单位冲突")
            slot.update(price=price / divisor)
            stated = _value(row.get("amount"))
            computed = qty * price / divisor
            if money(stated) != money(computed):
                issues.append(
                    dict(
                        kind="line_amount",
                        doc=role,
                        sku=sku,
                        ref=ref,
                        calculated=str(computed),
                        shown=str(stated),
                    )
                )
            amount += stated
            rounded_lines += money(stated)
    if role != "pl" and rounded_lines != money(amount):
        issues.append(dict(kind="rounding_policy", doc=role, by_line=str(rounded_lines),
                           by_total=str(money(amount))))
    if role != "pl" and money(amount) != money(_value(doc.get("total"))):
        issues.append(
            dict(
                kind="total_amount",
                doc=role,
                calculated=str(money(amount)),
                shown=str(doc["total"]),
            )
        )
    for field in ("qty", "kg"):
        total = sum(v[field] for v in result.values())
        if total != _value(doc.get(field), integral=field == "qty" and unit == "pcs"):
            issues.append(
                dict(kind="total_" + field, doc=role, calculated=str(total), shown=str(doc[field]))
            )
    return result


def _receipts(records, docs, issues):
    """Compare only the explicitly evidenced subset. Never infer delivery from an invoice."""
    if not isinstance(records, list) or not records:
        raise ValueError("收货复核需提供明细")
    seen = set()
    for row in records:
        sku = _text(row, "sku")
        ref = _text(row, "ref")
        if sku in seen or sku not in docs["ci"] or sku not in docs["pi"]:
            raise ValueError("验收行键重复或无法对应 PI 和 CI")
        seen.add(sku)
        ordered = docs["pi"][sku]["qty"]
        billed = docs["ci"][sku]["qty"]
        received = _count(row.get("received"))
        pending = _count(row.get("pending"))
        short = _count(row.get("short"))
        if received + short != billed or billed + pending != ordered:
            issues.append(
                dict(
                    kind="receipt_split",
                    sku=sku,
                    ref=ref,
                    ordered=str(ordered),
                    billed=str(billed),
                    received=str(received),
                    proposed_pending=str(pending),
                    proposed_short=str(short),
                    excess_vs_order=str(received + short + pending - ordered),
                )
            )


def _count(value):
    if value == 0 and not isinstance(value, bool):
        return Decimal(0)
    return _value(value, integral=True)


def review(data):
    """Compare stage-specific records without netting substitutions or presenting a release."""
    issues = []
    order = _text(data, "order")
    unit = _text(data, "unit")
    currency = _text(data, "currency")
    if unit not in ("pcs", "kg"):
        raise ValueError("未支持的数量单位")
    docs = {k: _read(data[k], k, unit, order, currency, issues) for k in ("pi", "ci", "pl")}
    for left, right, fields in (("pi", "ci", ("qty", "price")), ("ci", "pl", ("qty", "kg"))):
        a, b = docs[left], docs[right]
        for sku in sorted(a.keys() | b.keys()):
            if sku not in a or sku not in b:
                issues.append(dict(kind="missing", sku=sku, doc=left if sku not in a else right))
                continue
            for key in fields:
                x, y = a[sku][key], b[sku][key]
                if x != y:
                    issues.append(
                        dict(
                            kind=f"{left}_{right}_{key}",
                            sku=sku,
                            before=str(x),
                            after=str(y),
                            delta=str(y - x),
                            sources=[a[sku]["refs"], b[sku]["refs"]],
                        )
                    )
    if "receipts" in data:
        if unit != "pcs":
            raise ValueError("验收拆分目前只核对件数")
        _receipts(data["receipts"], docs, issues)
    return dict(
        receipt_rows=len(data.get("receipts", [])),
        review_only=True,
        order=order,
        unit=unit,
        currency=currency,
        counts={k: len(v) for k, v in docs.items()},
        issues=issues,
    )


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"重复字段 {key}")
        out[key] = value
    return out


def main():
    parser = argparse.ArgumentParser(description="逐规格复核 PI、CI 和 PL 的中间记录，仅供核对")
    parser.add_argument("records", type=Path)
    args = parser.parse_args()
    try:
        report = review(
            json.loads(
                args.records.read_text(encoding="utf-8-sig"),
                object_pairs_hook=_unique,
                parse_float=Decimal,
            )
        )
    except (OSError, KeyError, ValueError, TypeError, AttributeError, InvalidOperation) as exc:
        parser.error(f"输入无效，停止核对 {exc}")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report["issues"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
