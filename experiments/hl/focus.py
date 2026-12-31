"""Post-freeze experiment. Only group evidence can be added. No business writes."""

import argparse
import json
import os
import re
import tempfile
from copy import deepcopy
from pathlib import Path

from headers4 import extended
from openpyxl import load_workbook
from policy import propose
from run import evaluate, sha
from trade_pipeline.understanding.rfq_mapping import execute


def require(ok, why):
    if not ok:
        raise ValueError(why)


def encoded(value):
    return json.dumps(
        value,
        allow_nan=False,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()


def key(items):
    return sha(encoded(items))


def packet(source, plan, b):
    """Expose only the category and source coordinates. No labels, prices or candidate numbers."""
    reason = b.get("stop", "")
    items = b.get("items", [])
    issue = "unmapped"
    cells = []
    if b.get("ready"):
        issue = "none"
    elif items:
        if "空量规格" in reason:
            issue = "scope"
            cells = [
                v["quantity_cell"]
                for v in execute(source, plan).get("blank_quantities", [])
            ]
        elif reason == "mixed" or any(i.get("unit_inferred") for i in items):
            issue = "unit"
            cells = [i["quantity_cell"] for i in items]
        elif "分组必须" in reason:
            issue = "group"
            cells = [
                x["context"]
                for x in json.loads(plan.read_bytes())["blocks"]
                if "context" in x
            ]
        elif "未解释行" in reason:
            issue = "unexplained"
            cells = ["row:" + n for n in re.findall(r"\d+", reason)]
        else:
            issue = "review"
    else:
        cells = re.findall(r"\b[A-Z]{1,3}[1-9][0-9]*\b", reason)
    return dict(
        issue=issue,
        locations=cells,
        choices=["hold", "adjacent", "parent"] if issue == "group" else ["hold"],
    )


def augment(src, m, action):
    """Never accept externally supplied rows, fields or patches."""
    require(
        type(action) is str and action in ("adjacent", "parent"),
        "invalid repair request",
    )
    new = deepcopy(m)
    book = load_workbook(src, keep_links=False)
    try:
        ws = book[m["sheet"]]
        for b in new["blocks"]:
            n = b["rows"][0][0] - 1
            d = b["description"]
            require(
                n > b["header"]
                and b.get("context") == d + str(n)
                and "groups" not in b
                and "schedule_total" not in b,
                "context mismatch",
            )
            rows = [n]
            if (
                action == "parent"
                and n - 1 > b["header"]
                and re.fullmatch(
                    r"DIN\s*\d+\s+[^\d]+",
                    str(ws[d + str(n - 1)].value).strip(),
                    re.IGNORECASE,
                )
            ):
                rows.insert(0, n - 1)
            b["groups"] = rows
    finally:
        book.close()
    return new


def decide(a, b, seal=None):
    if seal == "HOLD":
        return "original_hold"
    if a.get("items") and b.get("items") and key(a["items"]) != key(b["items"]):
        return "ambiguous"
    if not a.get("items"):
        return "model_hold"
    return "no_disagreement_detected"


def disputes(a, b):
    left, right = a.get("items", []), b.get("items", [])
    if not left or not right:
        return []
    differences = []
    for j in range(max(len(left), len(right))):
        x = left[j] if j < len(left) else {}
        y = right[j] if j < len(right) else {}
        if key(x) == key(y):
            continue
        fields = sorted(
            n for n in set(x) | set(y) if encoded(x.get(n)) != encoded(y.get(n))
        )
        refs = sorted(
            set(
                v[k]
                for v in (x, y)
                for k in ("description_cell", "quantity_cell")
                if k in v
            )
        )
        differences.append(dict(position=j + 1, fields=fields, locations=refs))
    return differences


def focus(src, record, folder, requested=None, question_only=False):
    """Recompute B, then compare it to the sealed B evidence. Never union item lists."""
    folder.mkdir(exist_ok=False, parents=True)
    digest = sha(src.read_bytes())
    require(digest == record.get("sha", record.get("input")), "wrong workbook")
    m = propose(src)
    p = folder / "original.json"
    if m:
        p.write_text(json.dumps(m, sort_keys=True, ensure_ascii=False))
    b = evaluate(src, p if m else None)
    require(encoded(b) == encoded(record["B"]), "frozen B differs")
    ticket = packet(src, p, b)
    a = record["A"]
    verdict = decide(a, b, record.get("source_status"))
    ticket["disputes"] = disputes(a, b)
    ticket["prior"] = verdict
    if verdict != "no_disagreement_detected":
        if ticket["issue"] == "none":
            ticket["issue"] = "disagreement" if ticket["disputes"] else "prior_hold"
        ticket["choices"] = ["hold"]
    evidence = key(b.get("items", []))
    token = key([digest, evidence, key(record), ticket])
    ticket["ticket"] = token
    (folder / "question.json").write_bytes(encoded(ticket))
    if question_only:
        require(requested is None, "question mode cannot accept responses")
        return ticket, b
    if requested is not None:
        require(
            type(requested) is dict
            and set(requested) == {"ticket", "action"}
            and requested["ticket"] == token,
            "wrong ticket",
        )
        a = requested["action"]
        require(type(a) is str and a in ticket["choices"], "forbidden action")
        choices = [] if a == "hold" else [a]
    else:
        choices = ticket["choices"][1:]
    result = dict(
        source=digest,
        evidence=evidence,
        question=ticket,
        attempts=[],
        selected="original",
        status=verdict,
        release=False,
    )
    seen = {key(m)}
    for action in choices:
        try:
            trial = augment(src, m, action)
            if key(trial) in seen:
                continue
            seen.add(key(trial))
            path = folder / (action + ".json")
            path.write_bytes(encoded(trial))
            with extended():
                r = evaluate(src, path)
            require(
                r.get("ready") and key(r["items"]) == evidence,
                "repair rejected or protected evidence changed",
            )
        except (ValueError, KeyError, IndexError) as e:
            result["attempts"].append(
                dict(action=action, accepted=False, reason=str(e)[:200])
            )
            continue
        result["attempts"].append(dict(action=action, accepted=True))
        result["selected"] = action
        b = r
        break
    require(sha(src.read_bytes()) == digest, "workbook changed")
    if (
        requested is not None
        and requested["action"] == "hold"
        and result["status"] == "no_disagreement_detected"
    ):
        result["status"] = "reviewer_hold"
    result["technical_ready"] = bool(b.get("ready"))
    result["needs_review"] = (
        not result["technical_ready"] or result["status"] != "no_disagreement_detected"
    )
    result["preview_count"] = len(b.get("items", []))
    (folder / "review.json").write_bytes(encoded(result))
    return result, b


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for field in ("source", "report", "digest", "output"):
        parser.add_argument(field)
    parser.add_argument("--response")
    parser.add_argument("--question-only", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    raw = Path(args.report).read_bytes()
    require(sha(raw) == args.digest, "report mismatch")
    rec = json.loads(raw)
    require(
        rec.get("release") is False and rec.get("source_status") in ("HOLD", "MAPPED"),
        "unsealed",
    )
    with tempfile.TemporaryDirectory() as home:
        os.environ["HOME"] = home
        answer = json.loads(Path(args.response).read_bytes()) if args.response else None
        require(not args.response or isinstance(answer, dict), "invalid response")
        result, _ = focus(
            Path(args.source), rec, Path(args.output), answer, args.question_only
        )
        print(key(result))
