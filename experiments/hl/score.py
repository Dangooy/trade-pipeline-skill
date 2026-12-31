import csv
import hashlib
import json
import sys
from pathlib import Path
from collections import Counter
from decimal import Decimal as D


def norm(x):
    return " ".join((x or "").casefold().split())


def match(j, i):
    row, desc, qty, unit, group = j
    text = (
        (norm(i.get("size")) == norm(desc) and norm(i.get("standard")) == "din " + group)
        if group
        else norm(i.get("description_raw")) == norm(desc)
    )
    return (
        text
        and i["source_row"] == row
        and i["unit"] == unit
        and D(str(qty)) == D(str(i["quantity"]))
    )


def score(root, dest):
    raw = (dest / "frozen.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (dest / "sha256").read_text()
    data = json.loads(raw)
    keys = {p.stem: json.loads(p.read_bytes()) for p in (root / "gold").glob("*.json")}
    assert (
        len(keys) == 57
        and len([v for v in keys.values() if v]) == 44
        and sum(len(v or []) for v in keys.values()) == 1352
    )
    for label in ("first", "A", "B", "C"):
        t = Counter()
        out = []
        for k, g in sorted(keys.items()):
            r = data[k]
            assert (
                r["sha"]
                == hashlib.sha256((root / "input" / (k + ".xlsx")).read_bytes()).hexdigest()
            )
            via = r["route"] if label == "C" else label
            a = r[via]
            v = a.get("items", [])
            hit = sum(match(j, i) for j, i in zip(g or [], v))
            exact = bool(g and hit == len(g) == len(v))
            ready = "ready" in a
            status = (
                ("exact" if exact else ("mismatch" if v else "overhold"))
                if g
                else ("unsafe" if v else "held")
            )
            t[status] += 1
            t["rows"] += hit
            t["ready_ok"] += int(exact and ready)
            t["ready_bad"] += int(not exact and ready)
            t["model"] += int(via != "B")
            out.append([k, via, status, hit, len(g or []), int(ready), a.get("stop", "")])
        print(label, dict(t))
        with (dest / (label + ".csv")).open("w", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["id", "route", "status", "matched", "expected", "ready", "stop"])
            w.writerows(out)


if __name__ == "__main__":
    score(*map(Path, sys.argv[1:3]))
