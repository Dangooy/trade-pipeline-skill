"""Matched dry run in temporary directories only. No model or business writes."""

import sys, json, tempfile, subprocess
from pathlib import Path
from summary6 import norm
from collections import Counter


def run(base, key):
    stats = Counter()
    for c in sorted((base / "control").iterdir()):
        arm = (c / "arm").read_text()
        if arm not in ("C", "D"):
            continue
        for t, f in zip("XYZ", json.loads((c / "order").read_text())):
            events = [json.loads(x.read_text()) for x in sorted(c.glob(t + "-*.json"))]
            candidates = [e["obj"] for e in events if e["op"] != "view"]
            if not candidates:
                raise ValueError("no first payload")
            x = candidates[0]
            stats["original"] += len(events)
            with tempfile.TemporaryDirectory() as root:
                p = Path(root) / "case"
                p.mkdir()
                d = p.parent / "control" / "case"
                d.mkdir(parents=True)
                (d / "arm").write_text(arm)

                def submit(obj):
                    (p / "a").write_text(json.dumps(obj))
                    return subprocess.run(
                        [
                            sys.executable,
                            str(Path(__file__).with_name("desk.py").resolve()),
                            "submit",
                            t,
                            "a",
                        ],
                        cwd=p,
                        capture_output=True,
                    ).returncode

                code = submit(x)
                stats["calls"] += 1
                if code == 75:
                    code = submit(x)
                    stats["calls"] += 1
                stats["good"] += int(code == 0 and norm(x) == norm(key[f]))
                bad = dict(x)
                if x["state"] == "OK":
                    bad["totals"] = {}
                else:
                    bad["reason"] = ""
                stats["rejected"] += int(submit(bad) == 2)
    return dict(stats)


if __name__ == "__main__":
    print(run(Path(sys.argv[1]), json.loads(Path(sys.argv[2]).read_text())))
