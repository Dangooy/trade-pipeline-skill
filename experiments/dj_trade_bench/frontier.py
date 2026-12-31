"""Prospective, read-only comparison of full carton snapshots. Never releases orders."""

import hashlib
import json
from collections import defaultdict
from datetime import date
from decimal import Decimal


def digest(obj):
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def positive(value, integer=False):
    n = Decimal(str(value))
    if not n.is_finite() or n <= 0 or (integer and n != n.to_integral_value()):
        raise ValueError("invalid measure")
    return n


def identity(value):
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("missing or ambiguous ID")
    return value


def freeze(snapshot):
    date.fromisoformat(snapshot["cutoff"])
    lines = {}
    for row in snapshot["lines"]:
        key = identity(row["id"])
        unit = row["unit"]
        if key in lines or unit not in ("kg", "pcs"):
            raise ValueError("duplicate line or invalid basis")
        qty = positive(row["qty"], unit == "pcs")
        kg = positive(row["kg"])
        if unit == "kg" and qty != kg:
            raise ValueError("inconsistent kg")
        lines[key] = dict(
            order=identity(row["order"]),
            unit=unit,
            qty=str(qty),
            kg=str(kg),
            cartons=int(positive(row["cartons"], True)),
        )
    if not lines:
        raise ValueError("empty snapshot")
    return dict(cutoff=snapshot["cutoff"], source=digest(snapshot), lines=lines)


def compare(anchor, expected_hash, as_of, cartons):
    if digest(anchor) != expected_hash:
        raise ValueError("anchor changed")
    end = date.fromisoformat(as_of)
    start = date.fromisoformat(anchor["cutoff"])
    if end <= start:
        raise ValueError("not prospective")
    seen, pallets = set(), set()
    totals = defaultdict(lambda: [0, Decimal(0), Decimal(0)])
    for row in cartons:
        key = identity(row["line"])
        ref = anchor["lines"][key]
        box = identity(row["carton_id"])
        if box in seen or row["unit"] != ref["unit"]:
            raise ValueError("duplicate carton or wrong unit")
        if not start < date.fromisoformat(row["observed"]) <= end:
            raise ValueError("outside evidence window")
        identity(row["evidence"])
        qty = positive(row["qty"], row["unit"] == "pcs")
        net = positive(row["net"])
        if positive(row["gross"]) <= net or (row["unit"] == "kg" and qty != net):
            raise ValueError("inconsistent weighing")
        seen.add(box)
        pallets.add(identity(row["pallet"]))
        total = totals[key]
        total[0] += 1
        total[1] += qty
        total[2] += net
    report = {}
    for key, ref in anchor["lines"].items():
        if key not in totals:
            report[key] = dict(state="UNKNOWN")
            continue
        count, qty, kg = totals[key]
        dq, dk = qty - Decimal(ref["qty"]), kg - Decimal(ref["kg"])
        dc = count - ref["cartons"]
        report[key] = dict(
            state="DIFF" if dq or dk or dc else "MATCH",
            delta_qty=str(dq),
            delta_kg=str(dk),
            delta_boxes=dc,
        )
    return dict(
        as_of=as_of,
        lines=report,
        pallets=len(pallets),
        boxes=len(seen),
        evidence_hash=digest(cartons),
        status="SHADOW_ONLY",
        release=False,
    )
