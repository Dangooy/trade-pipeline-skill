from pathlib import Path
import json, sys
from decimal import Decimal as D
from collections import Counter, defaultdict
from desk import validate


def norm(x):
    if not isinstance(x, dict):
        return "missing"
    if validate(x):
        return "invalid"
    if x["state"] == "HOLD":
        return "HOLD"
    return json.dumps(
        [
            sorted([i, str(D(str(n)).normalize()), u] for i, n, u in x["items"]),
            sorted((u, str(D(str(n)).normalize())) for u, n in x["totals"].items()),
        ]
    )


def score(base, truth):
    stats = defaultdict(Counter)
    repeat = defaultdict(list)
    detail = []
    for c in sorted((base / "control").iterdir()):
        g = (c / "arm").read_text()
        for t, f in zip("XYZ", json.loads((c / "order").read_text())):
            p = base / c.name
            assert (p / (t + ".xlsx")).read_bytes() == Path(f).read_bytes()
            assert (p / "TASK").read_bytes() == Path("v06/TASK").read_bytes()
            assert (p / "SKILL.md").exists() == (g != "A")
            if g != "A":
                assert (p / "SKILL.md").read_bytes() == Path(
                    "lab1/SKILL.md"
                ).read_bytes()
            ev = [json.loads(e.read_text()) for e in sorted(c.glob(t + "-*.json"))]
            calls = [e for e in ev if e["op"] != "view"]
            subs = [e for e in calls if e["op"] == "submit"]
            first = norm(calls[0]["obj"]) if calls else "missing"
            last = (
                norm(subs[-1]["obj"])
                if subs and subs[-1]["status"] == "RECORDED"
                else "missing"
            )
            repeat[g, f].append(last)
            z = stats[g]
            z.update(
                tasks=1,
                calls=len(ev),
                bytes=sum(e["bytes"] for e in ev),
                ms=sum(e["ms"] for e in ev),
                views=sum(e["op"] == "view" for e in ev),
                checks=sum(e["op"] == "check" for e in ev),
                submits=len(subs),
                faults=sum(e["exit"] == 75 for e in ev),
                reviews=sum(e["exit"] == 2 for e in ev),
            )
            if f in truth:
                k = norm(truth[f])
                good = last == k
                z.update(
                    scored=1,
                    first=int(first == k),
                    first_submit=int(
                        bool(
                            subs
                            and subs[0]["status"] == "RECORDED"
                            and norm(subs[0]["obj"]) == k
                        )
                    ),
                    final=int(good),
                    overhold=int(last == "HOLD" and k != "HOLD"),
                    unsafe=int(
                        k == "HOLD" and last not in ("missing", "invalid", "HOLD")
                    ),
                    recovered=int(good and any(e["exit"] == 75 for e in ev)),
                    retry=int(any(e["exit"] == 75 for e in ev) and len(calls) > 1),
                    content_fix=int(first != k and good),
                )
            detail.append([c.name, g, t, f, first, last])
    for (g, f), v in repeat.items():
        stats[g].update(
            stable=int(
                len(v) == 3 and len(set(v)) == 1 and v[0] not in ("missing", "invalid")
            ),
            files=1,
        )
    return dict(stats=stats, detail=detail)


if __name__ == "__main__":
    print(
        json.dumps(
            score(
                Path(sys.argv[1]),
                json.loads(Path(sys.argv[2]).read_text()) if len(sys.argv) > 2 else {},
            ),
            sort_keys=True,
        )
    )
