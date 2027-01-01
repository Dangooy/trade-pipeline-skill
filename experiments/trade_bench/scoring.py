"""Secondary diagnostics. Never use them as business authorization or alter frozen labels."""

import re


def display_only(truth, items, strict):
    """Allow only a standalone final separator with matching full source evidence."""
    if strict["state"] != "mismatch" or not truth or len(truth) != len(items):
        return False
    if set(strict["issues"]) - {"separator", "description"}:
        return False

    def norm(s):
        return " ".join(s.casefold().split())

    changes = 0
    for (row, desc, qty, unit, group), item in zip(truth, items, strict=True):
        if group or (item["source_row"], item["quantity"], item["unit"]) != (row, qty, unit):
            return False
        expected, actual = norm(desc), norm(item["description_raw"])
        if expected == actual:
            continue
        raw = norm(item.get("source_fragment", ""))
        trimmed = re.sub(r"\s+[-—–]$", "", raw)
        if not trimmed or raw == trimmed or {raw, trimmed} != {expected, actual}:
            return False
        changes += 1
    return changes > 0


def outcome(strict, stage, cosmetic):
    if stage == "fixture":
        return "technical_failure"
    if stage == "done":
        if strict["state"] == "exact":
            return "strict_complete"
        if cosmetic and strict["state"] == "mismatch":
            return "display_review"
        return "unsafe_output"
    return "expected_stop" if strict["state"] == "held" else "review"
