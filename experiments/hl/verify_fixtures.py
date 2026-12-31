"""Offline synthetic PI only. Needs fixture4 and synthetic SAMPLE_CONFIG from the separate test suite."""

import json
import os
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path

from conftest import SAMPLE_CONFIG
from fixture4 import run
from focus import encoded, extended, key, require, sha
from trade_pipeline.pipeline.review_quote import prepare


def verify(root, directory):
    raw = (directory / "decisions.json").read_bytes()
    require(sha(raw) == (directory / "digest").read_text(), "decision mismatch")
    checks = {}
    with tempfile.TemporaryDirectory() as home:
        os.environ["HOME"] = home
        for name, row in json.loads(raw).items():
            r = row["review"]
            if not r["technical_ready"]:
                continue
            src = root / "input" / (name + ".xlsx")
            plan = directory / name / (r["selected"] + ".json")
            require(
                sha(src.read_bytes()) == r["source"]
                and sha(plan.read_bytes()) == row["prediction"]["plan"],
                "changed source or plan",
            )
            unit = row["prediction"]["items"][0]["unit"]
            try:
                with extended() if r["selected"] != "original" else nullcontext():
                    data = prepare(src, plan, unit)
                require(
                    data["review_id"] == row["prediction"]["ready"]
                    and key(data["preview"]["items"]) == r["evidence"],
                    "snapshot mismatch",
                )
                codes = {
                    c for e in data.get("pricing_headers", []) for c in e["currencies"]
                }
                require(len(codes) < 2, "currency dispute")
                result = run(
                    src,
                    data["review_id"],
                    SAMPLE_CONFIG,
                    "INTERNAL-SYNTHETIC",
                    unit,
                    Path(home) / name,
                    next(iter(codes), "USD"),
                )
                checks[name] = {
                    "rows": result["synthetic"]["rows"],
                    "hold": r["needs_review"],
                    "release": False,
                }
            except ValueError as e:
                checks[name] = {"error": str(e)[:150], "release": False}
    with (directory / "test-results.json").open("xb") as file:
        file.write(encoded(checks))
    print(
        "cases",
        len(checks),
        "errors",
        [(k, v) for k, v in checks.items() if "error" in v],
    )


if __name__ == "__main__":
    verify(Path(sys.argv[1]), Path(sys.argv[2]))
