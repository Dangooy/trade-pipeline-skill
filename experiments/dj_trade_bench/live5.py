"""Private, post-freeze preview only. One new manifest per source. No trading actions."""

from pathlib import Path
import json, sys, zipfile, hashlib, time
from types import SimpleNamespace
import blind
from experiment5 import submit, resume, engine
from headers4 import extended
from contextlib import nullcontext


def load(f):
    return json.loads(f.read_bytes(), object_pairs_hook=unique)


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate field")
    return dict(pairs)


def validate(src, archive, digest):
    blind.check(SimpleNamespace(archive=archive, digest=digest))
    with zipfile.ZipFile(archive) as z:
        meta = json.loads(z.read("meta.json"))
    if (
        meta["xlsx_sha256"] != blind.book(src)
        or meta["raw_sha256"] != meta["xlsx_sha256"]
        or meta["unit"]
        or meta["header"]
        or src.suffix.lower() != ".xlsx"
    ):
        raise ValueError("separate cohort")
    return meta["raw_sha256"]


def run(src, archive, digest, arms, out):
    lock = validate(src, archive, digest)
    records = {}
    for a in "ABCD":
        path = arms / a
        plan = load(path / "first.json")
        meta = load(path / "run.json")
        if (
            meta["model"] != "gpt-6.3-astra"
            or not meta["isolated"]
            or not meta["session"]
            or plan.get("sha256") != lock
        ):
            raise ValueError("unverified cohort")
        if any(type(meta[k]) != int or meta[k] < 0 for k in ["seconds", "calls"]):
            raise ValueError("timing")
        records[a] = dict(run=meta, plan=engine.sha((path / "first.json").read_bytes()))
    if len({v["run"]["session"] for v in records.values()}) != 4:
        raise ValueError("sessions overlap")
    out.mkdir()
    engine.save(
        out / "cohort.json",
        dict(source=lock, freeze=digest, arms=records, release=False),
    )
    for a in "ABCD":
        folder = out / a
        f = arms / a / "first.json"
        if engine.sha(f.read_bytes()) != records[a]["plan"]:
            raise ValueError("changed")
        e = submit(src, load(f), folder, None, a, True)
        if a == "D":
            for _ in range(2):
                if not e or e["stage"] != "preview":
                    break
                e = resume(src, folder, None, a, preview_only=True)
    return summarize(out)


def summarize(out):
    result = {
        "cohort": load(out / "cohort.json"),
        "status": "UNSCORED_PREVIEW_ONLY",
        "release": False,
    }
    for a in "ABCD":
        tr = [load(f) for f in sorted((out / a).glob("*/trace.json"))]
        if not tr:
            raise ValueError("incomplete")
        result[a] = [
            dict(stage=t["stage"], us=t["us"], calls=len(t["calls"]), plan=t["plan"])
            for t in tr
        ]
    return result


if __name__ == "__main__":
    op, *args = sys.argv[1:]
    if op == "begin":
        src, arc, digest, arms, out = args
        print(json.dumps(run(Path(src), Path(arc), digest, Path(arms), Path(out))))
    elif op == "correct":
        source, folder, decision = map(Path, args)
        d = load(decision)
        if not d["reason"].strip():
            raise ValueError("missing reason")
        resume(source, folder / "C", None, "C", d["action"], True)
        print(json.dumps(summarize(folder)))
    else:
        raise ValueError("bad mode")
