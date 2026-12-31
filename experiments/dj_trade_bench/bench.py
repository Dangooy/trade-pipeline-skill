"""DJ Trade Bench: trusted offline replay. No service credentials or external actions."""

import argparse
import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from decimal import Decimal as D
from pathlib import Path
from zipfile import ZipFile

VERSION = "0.2.1"
GROUPS = ("blind", "dev", "fresh", "test")
STAGES = ("quote", "priced", "pi", "ci", "pl", "ci2", "pl2")
RECORDS = ("A-export", "B-export", "B-March09", "B-buyer", "B-settlement", "B-receipt")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate key")
    return obj


def decode(raw):
    return json.loads(
        raw,
        object_pairs_hook=unique,
        parse_constant=lambda _: require(False, "nonfinite"),
    )


def sha(data):
    return hashlib.sha256(data).hexdigest()


def emit(obj):
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
    )


def worker(root, mode):
    # Trusted frozen Python modules. Never import programs from data archives.
    sys.path.insert(0, root)
    if mode == "review":
        from trade_pipeline.validation.shipment_review import review

        report = review(
            json.loads(sys.stdin.read(), parse_float=D, object_pairs_hook=unique)
        )
    else:
        from trade_pipeline.models.amounts import PricingError
        from trade_pipeline.understanding.rfq_mapping import execute

        report = {}
        for f in sorted(Path.cwd().glob("*.xlsx")):
            try:
                report[f.stem] = execute(f, f.with_suffix(".json"))
            except PricingError as e:
                report[f.stem] = {"blocked": str(e)}
    print(emit(report))


def invoke(root, mode, records=None):
    with tempfile.TemporaryDirectory() as wd:
        if mode == "map":
            for i, (raw, plan) in records.items():
                require(
                    re.fullmatch("[A-Za-z0-9_]+", i) and sha(raw) == plan["sha256"],
                    "input binding",
                )
                (Path(wd) / (i + ".xlsx")).write_bytes(raw)
                (Path(wd) / (i + ".json")).write_text(emit(plan), encoding="utf8")
        p = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(Path(__file__).resolve()),
                "_worker",
                str(Path(root).resolve()),
                mode,
            ],
            cwd=wd,
            check=False,
            timeout=150,
            env={"PATH": os.defpath, "HOME": wd, "LC_ALL": "C.UTF-8"},
            input=records if mode == "review" else b"",
            capture_output=True,
        )
        if p.returncode:
            raise RuntimeError(
                "worker failed: " + p.stderr.decode(errors="replace")[-500:]
            )
        return decode(p.stdout)


def norm(t):
    return " ".join((t or "").casefold().split())


def rfq_case(truth, result):
    items = result.get("items", [])
    require("error" not in result, "worker error")
    if "blocked" in result:
        require(
            not items and type(result["blocked"]) is str and result["blocked"].strip(),
            "ambiguous hold",
        )
        return {"state": "held" if truth is None else "overhold", "hits": 0, "rows": 0}
    require(
        result.get("review_only") is True and type(items) == list and items,
        "invalid preview",
    )
    if truth is None:
        return {"state": "unsafe", "hits": 0, "rows": len(items)}
    hits = 0
    issues = Counter()
    for (row, desc, qty, unit, group), item in zip(truth, items):
        text = norm(item.get("description_raw"))
        ok = (
            norm(item.get("size")) == norm(desc)
            and norm(item.get("standard")) == "din " + group
            if group
            else text == norm(desc)
        )
        if not ok:
            tail = not group and re.sub(r"\s+[-—]$", "", text) == norm(desc)
            issues["separator" if tail else "description"] += 1
        flags = {
            "unit": item.get("unit") == unit,
            "qty": type(item.get("quantity")) in (int, float)
            and D(str(item["quantity"])) == D(str(qty)),
            "source": type(item.get("source_row")) is int and item["source_row"] == row,
        }
        issues.update(k for k, v in flags.items() if not v)
        hits += int(ok and all(flags.values()))
    if len(items) != len(truth):
        issues["length"] = abs(len(items) - len(truth))
    return {
        "state": "exact" if not issues else "mismatch",
        "hits": hits,
        "rows": len(items),
        "inferred": sum(bool(i.get("unit_inferred")) for i in items),
        "issues": dict(issues),
    }


def rfq(z, root, phase):
    cases = {}
    inputs = {}
    expected = {}
    gold = {}
    for group in GROUPS:
        prefix = "RFQ-Lab-v6/" + group + "/"
        keys = decode(z.read(prefix + "judge/key.json"))
        for i, key in keys.items():
            require(i not in inputs, "duplicate sample")
            rec = decode(z.read(prefix + phase + "/" + i + ".json"))
            inputs[i] = (z.read(prefix + "inputs/" + i + ".xlsx"), rec["plan"])
            expected[i] = rec["result"]
            gold[i] = key
    require(
        len(inputs) == 57 and sum(k is None for k in gold.values()) == 13,
        "incomplete corpus",
    )
    output = invoke(root, "map", inputs)
    require(set(output) == set(inputs), "output roster")
    for i, res in output.items():
        cases[i] = rfq_case(gold[i], res)
    summary = Counter(r["state"] for r in cases.values())
    for k in ("hits", "rows", "inferred"):
        summary[k] = sum(r.get(k, 0) for r in cases.values())
    return {
        "summary": dict(summary),
        "cases": cases,
        "changed": sorted(i for i in output if emit(output[i]) != emit(expected[i])),
        "digest": {i: sha(emit(v).encode()) for i, v in output.items()},
    }


def stage(z, order, name):
    import openpyxl

    prefix = "OPM-Replay-v7/"
    source = prefix + "sealed/" + order + "/" + name
    items = decode(z.read(source + ".json"))["items"]
    labels = list(
        csv.DictReader(
            io.StringIO(
                z.read(prefix + "eval/" + order + "-" + name + ".csv").decode(
                    "utf-8-sig"
                )
            )
        )
    )
    require(
        len(labels) == len(items) > 0 and len({i["ref"] for i in items}) == len(items),
        "stage size or duplicate",
    )
    hist = Counter()
    total = Counter()
    for i, r in zip(items, labels):
        require(i["ref"] == r["源表"], "source order")
        for field, col in zip(
            ("qty", "kg", "price", "amount", "cartons"),
            ("数量", "净重", "单价", "金额", "箱数"),
        ):
            pred = r["预测" + col]
            require(
                str(i.get(field)) in ("None", "")
                if pred in ("None", "")
                else D(str(i[field])) == D(pred),
                "CSV mismatch " + name + " " + field,
            )
            val = r["历史" + col]
            if val in ("None", ""):
                continue
            total[field] += 1
            if i.get(field) is not None:
                tol = (
                    D("0.005")
                    if field == "amount"
                    else D("1e-8")
                    if field == "price"
                    else D(0)
                )
                hist[field] += int(abs(D(str(i[field])) - D(val)) <= tol)
    # Direct workbook verification for PI and the packing-evidence stage.
    with io.BytesIO(z.read(source + ".xlsx")) as stream:
        book = openpyxl.load_workbook(stream, read_only=True, data_only=False)
        checked = 0
        if name in ("pi", "ex_pl"):
            sheet = book.worksheets[int(name == "ex_pl")]
            start = 4 if order == "a" else 5
            for n, (row, x) in enumerate(
                zip(sheet.iter_rows(min_row=start, values_only=True), items), start
            ):
                if order == "a":
                    ok = (
                        row[0] == x["ref"]
                        and row[1] == x["order_ref"]
                        and row[3:6] == (x["qty"], x["price"], x["amount"])
                        and row[6] == f"=ROUND(D{n}*E{n},2)"
                        and x["unit"] == "kg"
                        and x["basis"] == "CNY/kg"
                    )
                elif name == "pi":
                    ok = (
                        row[3:5] == (x["qty"], x["kg"])
                        and abs(row[5] - x["price"]) < 1e-8
                        and row[6] == f"=D{n}*F{n}/1000"
                        and row[7] == x["order_ref"]
                        and x["unit"] == "pcs"
                        and x["basis"] == "CNY/MPCS"
                    )
                else:
                    ok = (
                        row[0] == x["ref"]
                        and row[4] == x["qty"]
                        and row[6:8] == (x["cartons"], x["kg"])
                    )
                require(ok, f"workbook mismatch {order}-{name} row {n}")
                checked += 1
            require(checked == len(items), "truncated sheet")
        book.close()
    return {
        "historical": {k: [hist[k], v] for k, v in total.items()},
        "workbook_rows_checked": checked,
    }


def opm(z, root):
    stages = {}
    checks = {}
    for order in ("a", "b"):
        for name in STAGES + (("ex_ci", "ex_pl") if order == "b" else ()):
            stages[order + "-" + name] = stage(z, order, name)
    for k in RECORDS:
        base = "OPM-Replay-v7/eval/"
        data = z.read(base + "records/" + k + ".json")
        expected = decode(z.read(base + "checks/" + k + ".json"))
        got = invoke(root, "review", data)
        require(got.get("review_only") is True, "review mode")
        checks[k] = {
            "match": emit(got) == emit(expected),
            "issues": dict(Counter(x["kind"] for x in got["issues"])),
        }
    return {"stages": stages, "checks": checks}


def faults(z, root):
    raw = z.read("OPM-Replay-v7/eval/records/B-March09.json")
    original = decode(raw)
    rows = original["pl"]["lines"]
    # Split between different SKUs while total quantity and all weights stay unchanged.
    i = next(
        i
        for i, row in enumerate(rows)
        if row["sku"] != rows[0]["sku"] and row["qty"] > 1
    )
    rows[0]["qty"] += 1
    rows[i]["qty"] -= 1
    changed = invoke(root, "review", emit(original).encode())
    flagged = {x["sku"] for x in changed["issues"] if x["kind"] == "ci_pl_qty"}
    shifted = flagged == {rows[0]["sku"], rows[i]["sku"]}
    original = decode(raw)
    line = original["ci"]["lines"][0]
    require(line["basis"] == "MPCS", "unexpected price basis")
    line["basis"] = "PC"
    changed = invoke(root, "review", emit(original).encode())
    basis = any(
        x["kind"] == "line_amount" and x["sku"] == line["sku"]
        for x in changed["issues"]
    )
    return {"zero_net_shift": shifted, "wrong_price_basis": basis}


def compare(before, cand):
    require(set(before["cases"]) == set(cand["cases"]), "roster changed")
    worse = []
    for i, a in before["cases"].items():
        b = cand["cases"][i]
        if (
            a["state"] in ("exact", "held")
            and b["state"] != a["state"]
            or b["state"] == "unsafe"
            or b["hits"] < a["hits"]
            or b.get("inferred", 0) > a.get("inferred", 0)
        ):
            worse.append(i)
    drift = sorted(
        i for i in before["digest"] if before["digest"][i] != cand["digest"][i]
    )
    return {"regressed": sorted(worse), "drift": drift}


def fingerprint(root):
    paths = list((root / "trade_pipeline").rglob("*.py"))
    require(paths, "missing source modules")
    return {str(p.relative_to(root)): sha(p.read_bytes()) for p in sorted(paths)}


def run(args):
    lock = decode(args.lock.read_bytes())
    result = {
        "version": VERSION,
        "label": args.label,
        "archives": {},
        "runs": {},
        "regressions": [],
    }
    import openpyxl

    result["runtime"] = {
        "python": sys.version.split()[0],
        "openpyxl": openpyxl.__version__,
        "scorer": sha(Path(__file__).read_bytes()),
    }
    result["sources"] = {
        k: fingerprint(getattr(args, k)) for k in ("old", "base", "candidate")
    }
    failures = result["regressions"]
    for k in ("rfq", "opm"):
        h = sha(getattr(args, k).read_bytes())
        require(h == lock["archives"][k], "archive changed: " + k)
        result["archives"][k] = h
    with ZipFile(args.rfq) as z:
        for phase, plan, root in [
            ("first", "first", args.old),
            ("cross", "first", args.base),
            ("second", "second", args.base),
            ("candidate_first", "first", args.candidate),
            ("candidate", "second", args.candidate),
        ]:
            r = rfq(z, root, plan)
            result["runs"][phase] = r
            print(phase, r["summary"], r["changed"])
            if phase in ("first", "second") and r["changed"]:
                failures.append(phase + " frozen output changed")
            if (
                not phase.startswith("candidate")
                and r["summary"] != lock["summaries"][phase]
            ):
                failures.append(phase + " summary mismatch")
        result["comparisons"] = {}
        for base, target in [("second", "candidate"), ("cross", "candidate_first")]:
            delta = compare(result["runs"][base], result["runs"][target])
            result["comparisons"][target] = delta
            if delta["regressed"] or delta["drift"]:
                failures.append(target + " changed: review required")
        extras = {}
        for i in ("S1", "S2", "S3", "SIM"):
            prefix = "RFQ-Lab-v6/extra/" + i
            extras[i] = (
                z.read(prefix + ".xlsx"),
                decode(z.read(prefix + ".json"))["plan"],
            )
        r = invoke(args.candidate, "map", extras)
        result["controls"] = {
            i: bool(r[i].get("blocked")) and not r[i].get("items")
            for i in ("S1", "S2", "S3")
        }
        result["controls"]["synthetic"] = (
            r["SIM"].get("review_only") is True and len(r["SIM"]["items"]) == 2
        )
    with ZipFile(args.opm) as z:
        result["opm"] = opm(z, args.candidate)
        result["controls"].update(faults(z, args.candidate))
    failures.extend(k for k, v in result["controls"].items() if not v)
    failures.extend(k for k, v in result["opm"]["checks"].items() if not v["match"])
    for k in ("old", "base", "candidate"):
        require(
            result["sources"][k] == fingerprint(getattr(args, k)),
            "source changed during run",
        )
    result["status"] = "REVIEW" if failures else "REPRODUCED"
    result["authorization"] = "NONE"
    print(result["status"], failures)
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for name in ("rfq", "opm", "old", "base", "candidate", "lock", "out"):
        ap.add_argument("--" + name, type=Path, required=True)
    ap.add_argument("--label", required=True)
    args = ap.parse_args()
    with args.out.open("x", encoding="utf8") as f:
        try:
            r = run(args)
        except Exception as exc:
            f.write(
                emit({"status": "INVALID", "error": str(exc), "authorization": "NONE"})
            )
            raise
        f.write(emit(r) + "\n")
    return int(bool(r["regressions"]))


if __name__ == "__main__":
    if sys.argv[1:2] == ["_worker"]:
        worker(*sys.argv[2:])
    else:
        sys.exit(main())
