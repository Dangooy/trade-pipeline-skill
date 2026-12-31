"""v0.5.1 offline desk simulation. Strict types. Does not authorize business output."""

from blind import delta


def evaluate(group, action, answer, reference, attempt, first_fault=None):
    if (
        group not in ("A", "B", "C", "D")
        or action not in ("check", "submit")
        or type(attempt) != int
        or attempt < 1
        or not reference
    ):
        raise ValueError("invalid trial")
    if group == "D" and attempt == 1 and first_fault:
        return first_fault, [], 75
    if action == "check" or group in ("C", "D"):
        flags = delta(answer, reference)
        if flags:
            return "REVIEW", flags, 2
    return ("CHECKED" if action == "check" else "RECORDED"), [], 0
