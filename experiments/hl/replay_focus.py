"""Trusted private regression replay. Run on a frozen report before consulting labels."""

import json
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path

from focus import encoded, focus, require, sha


def run(root, prior, out):
    raw = (prior / "frozen.json").read_bytes()
    require(sha(raw) == (prior / "sha256").read_text().strip(), "wrong predictions")
    data = json.loads(raw)
    out.mkdir(parents=True)
    scores = {}
    with tempfile.TemporaryDirectory() as home:
        os.environ["HOME"] = home
        for src in sorted((root / "input").glob("*.xlsx")):
            k = src.stem
            rec = data[k]
            result, b = focus(src, rec, out / k)
            scores[k] = {"review": result, "prediction": b}
    require(set(scores) == set(data), "missing input")
    frozen = encoded(scores)
    (out / "decisions.json").write_bytes(frozen)
    (out / "digest").write_text(sha(frozen))
    for field in ("selected", "technical_ready", "status", "needs_review"):
        print(field, Counter(r["review"][field] for r in scores.values()))
    print(Counter(r["review"]["question"]["issue"] for r in scores.values()))


if __name__ == "__main__":
    run(*map(Path, sys.argv[1:]))
