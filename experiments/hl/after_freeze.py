"""Private, retrospective shadow comparison. Only after the original kit's successful check."""

import argparse
import os
import json
import tempfile
import zipfile
from pathlib import Path
from run import sha, evaluate
from policy import propose


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def run(a):
    require(sha(a.archive.read_bytes()) == a.digest, "unexpected archive")
    with tempfile.TemporaryDirectory() as wd, zipfile.ZipFile(a.archive) as z:
        os.environ["HOME"] = wd
        require(
            len(z.namelist()) == len(set(z.namelist()))
            and sum(i.file_size for i in z.infolist()) < 5000000,
            "archive limits",
        )
        seal = json.loads(z.read("seal.json"))
        require(set(z.namelist()) == set(seal["digests"]) | {"seal.json"}, "unexpected files")
        for name, h in seal["digests"].items():
            require(sha(z.read(name)) == h, "seal broken")
        meta = json.loads(z.read("meta.json"))
        n = seal["attempts"]
        require(n in [1, 2, 3] and seal["status"] in ("HOLD", "MAPPED"), "unknown seal")
        require(meta["xlsx_sha256"] == sha(a.xlsx.read_bytes()), "wrong inspection bytes")
        require(meta["raw_sha256"] == sha((a.original or a.xlsx).read_bytes()), "wrong original")
        require(
            not meta.get("unit") and not meta.get("header"),
            "separate externally constrained cohort",
        )
        # The proposal receives only workbook bytes, no model answer or gold.
        m = propose(a.xlsx)
        plan = Path(wd) / "B.json"
        if m:
            plan.write_text(json.dumps(m, sort_keys=True, ensure_ascii=False))
        b = evaluate(a.xlsx, plan if m else None)
        route = "B" if "ready" in b else "A"
        report = dict(
            raw=meta["raw_sha256"],
            input=meta["xlsx_sha256"],
            archive=a.digest,
            source_status=seal["status"],
            source_model=meta["model"],
            converted=bool(a.original),
            B=b,
            proposal=m,
            route=route,
            truth="unverified",
            release=False,
        )
        for label, i in [("first", 1), ("A", n)]:
            p = Path(wd) / (label + ".json")
            p.write_bytes(z.read(f"plan{i}.json"))
            r = evaluate(a.xlsx, p)
            if (label == "A" and seal["status"] == "HOLD") or json.loads(z.read(f"result{i}.json"))[
                "validation"
            ] != "VALIDATED":
                r.pop("ready", None)
                r["stop"] = "original hold"
            report[label] = r
        report["C"] = report[route]
        require(meta["xlsx_sha256"] == sha(a.xlsx.read_bytes()), "input changed")
        data = json.dumps(report, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
        with a.output.open("xb") as dest:
            dest.write(data)
        print(sha(data))


if __name__ == "__main__":
    os.umask(0o077)
    p = argparse.ArgumentParser()
    p.add_argument("xlsx", type=Path)
    p.add_argument("archive", type=Path)
    p.add_argument("digest")
    p.add_argument("output", type=Path)
    p.add_argument("--original", type=Path)
    run(p.parse_args())
