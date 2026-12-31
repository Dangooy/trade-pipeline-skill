"""Freeze all routes before opening labels. Run with PYTHONPATH pointing at pinned trade_pipeline."""

import json
import os
import sys
import time
import hashlib
from pathlib import Path
from policy import propose
from guard import check
from trade_pipeline.understanding.rfq_mapping import execute
from trade_pipeline.pipeline.review_quote import prepare
from tempfile import TemporaryDirectory


def sha(b):
    return hashlib.sha256(b).hexdigest()


def evaluate(f, p):
    if p is None:
        return {"stop": "no proposal"}
    r = {"plan": sha(p.read_bytes())}
    try:
        out = execute(f, p)
        check(f, out)
        r["items"] = out["items"]
        units = {i["unit"] for i in out["items"]}
        if len(units) != 1:
            r["stop"] = "mixed"
        else:
            r["ready"] = prepare(f, p, next(iter(units)))["review_id"]
    except ValueError as e:
        r["stop"] = str(e)
    return r


def trial(root, dest):
    dest.mkdir(parents=True, exist_ok=False)
    records = {}
    with TemporaryDirectory() as home:
        os.environ["HOME"] = home
        for f in sorted((root / "input").glob("*.xlsx")):
            k = f.stem
            start = time.perf_counter()
            m = propose(f)
            p = dest / (k + ".json")
            if m:
                p.write_text(json.dumps(m, sort_keys=True, ensure_ascii=False))
            b = evaluate(f, p if m else None)
            elapsed = (time.perf_counter() - start) * 1000
            route = "B" if "ready" in b else "A"
            first = evaluate(f, root / "first" / p.name)
            last = evaluate(f, root / "last" / p.name)
            records[k] = dict(
                sha=sha(f.read_bytes()), first=first, A=last, B=b, route=route, ms=round(elapsed, 2)
            )
    raw = json.dumps(records, sort_keys=True, ensure_ascii=False).encode()
    (dest / "frozen.json").write_bytes(raw)
    (dest / "sha256").write_text(sha(raw))
    print("frozen", len(records), sha(raw))


if __name__ == "__main__":
    trial(Path(sys.argv[1]), Path(sys.argv[2]))
