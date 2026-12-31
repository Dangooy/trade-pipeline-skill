"""Bounded offline RFQ loop. No judge input, no customer writes."""

import json, re, hashlib
from pathlib import Path
from copy import deepcopy
from openpyxl import load_workbook
from trade_pipeline.understanding.rfq_mapping import execute
from trade_pipeline.pipeline.review_quote import prepare
from fixture4 import run


def sha(b):
    return hashlib.sha256(b).hexdigest()


def save(p, x):
    with p.open("x", encoding="utf8") as f:
        json.dump(x, f, ensure_ascii=False, indent=2, allow_nan=False)


def adjacent(plan):
    p = deepcopy(plan)
    for b in p["blocks"]:
        if "context" in b and "groups" not in b and "schedule_total" not in b:
            n = b["rows"][0][0] - 1
            if b["context"] == b["description"] + str(n):
                b["groups"] = [n]
    return p


def test_one(src, p, d, cfg):
    d.mkdir()
    plan = d / "plan.json"
    save(plan, p)
    log = dict(
        source=sha(src.read_bytes()), plan=sha(plan.read_bytes()), stage="preview"
    )
    try:
        v = execute(src, plan)
        save(d / "preview.json", v)
        log["rows"] = len(v["items"])
        units = {x["unit"] for x in v["items"]}
        log["stage"] = "prepare"
        if len(units) != 1:
            raise ValueError("mixed units")
        unit = units.pop()
        r = prepare(src, plan, unit)
        log["stage"] = "fixture"
        codes = {c for e in r.get("pricing_headers", []) for c in e["currencies"]}
        if len(codes) > 1:
            raise ValueError("multiple currencies")
        currency = next(iter(codes), "USD")
        log["currency"] = currency
        log["result"] = run(
            src, r["review_id"], cfg, "TEST-4", unit, d / "docs", currency
        )
        log["stage"] = "done"
    except ValueError as e:
        log["error"] = str(e)
    save(d / "event.json", log)
    return log


def loop(src, original, folder, cfg, respond=None, preflight=True):
    """respond receives only workbook, current mapping and public error; returns an action."""
    folder.mkdir(parents=True)
    p = precheck(src, original) if preflight else deepcopy(original)
    seen = set()
    events = []
    for i in range(3):
        if sha(src.read_bytes()) != original["sha256"]:
            raise ValueError("source changed")
        token = sha(json.dumps(p, sort_keys=True).encode())
        if token in seen:
            break
        seen.add(token)
        e = test_one(src, p, folder / str(i), cfg)
        events.append(e)
        if e["stage"] == "done" or not respond or i == 2 or e["stage"] == "fixture":
            break
        action = respond(src, deepcopy(p), e["error"])
        save(folder / str(i) / "action.json", action)
        if action == "hold":
            break
        p = revise(src, p, action)
    save(folder / "events.json", events)
    return events


def revise(src, p, action):
    p = deepcopy(p)
    w = load_workbook(src)[p["sheet"]]
    if action == "parents":
        for b in p["blocks"]:
            if "context" not in b:
                continue
            d = b["description"]
            first = b["rows"][0][0]
            start = int(b["context"][len(d) :])
            if (
                start == first - 1
                and start > b["header"] + 1
                and re.fullmatch(
                    r"DIN\s*\d+(?:\s+[^\d]+)?",
                    str(w[d + str(start - 1)].value).strip(),
                    re.I,
                )
            ):
                start -= 1
            if first - start in (1, 2):
                b.update(groups=list(range(start, first)), context=d + str(first - 1))
    elif action == "schedule":
        h = next(
            i
            for i in range(1, 5)
            if str(w[f"A{i}"].value).lower() in ("item / size", "size")
        )
        weight = str(w["B" + str(h)].value).lower() == "unit"
        q = "C" if weight else "D"
        blocks = []
        for i in range(h + 1, w.max_row):
            label = str(w["A" + str(i)].value).strip()
            if re.match(r"DIN\s*\d+", label, re.I):
                b = dict(
                    header=h,
                    description="A",
                    quantity=q,
                    unit="kgs" if weight else "tons",
                    context=f"A{i}",
                    rows=[],
                    schedule_total=q + str(w.max_row),
                )
                if weight:
                    b["unit_column"] = "B"
                blocks.append(b)
            elif (
                re.fullmatch(r"[МM]\s*\d+(?:[.,]\d+)?", label, re.I)
                and w[q + str(i)].value is not None
                and blocks
            ):
                blocks[-1]["rows"].append([i, i])
        p["blocks"] = blocks
    else:
        raise ValueError("unsupported action")
    return p


def precheck(src, p):
    p = adjacent(p)
    if all(b.get("op") == "parts" for b in p["blocks"]) and any(
        b["parts"] > 1 for b in p["blocks"]
    ):
        w = load_workbook(src)[p["sheet"]]
        for b in p["blocks"]:
            texts = [
                str(w[b["column"] + str(i)].value)
                for a, z in b["rows"]
                for i in range(a, z + 1)
            ]
            if all(
                not re.search(r"\S[-—–]\s*\d+\s*(?:шт|pcs|pieces)", x, re.I)
                for x in texts
            ) and any(
                re.search(r"\s[-—–]\s*\d+\s*(?:шт|pcs|pieces)", x, re.I) for x in texts
            ):
                b["separator"] = "trim"
    return p


def policy(src, p, error):
    w = load_workbook(src)[p["sheet"]]
    if any(
        str(w[f"A{i}"].value).lower() in ("item / size", "size")
        and str(w[f"B{i}"].value).lower() in ("unit", "cartons")
        for i in range(1, 5)
    ):
        if not any("schedule_total" in b for b in p["blocks"]):
            return "schedule"
    if "分组" in error or "未解释行" in error:
        if revise(src, p, "parents") != p:
            return "parents"
    return "hold"
