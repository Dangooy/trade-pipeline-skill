from experiment5 import *
from conftest import SAMPLE_CONFIG
from copy import deepcopy
import sys


def preserve(plan):
    p = deepcopy(plan)
    if all(b.get("op") == "parts" and b.get("parts") == 1 for b in p["blocks"]):
        for b in p["blocks"]:
            b["separator"] = "keep"
    return p


if __name__ == "__main__":
    for arm in sys.argv[1]:
        for src in sorted(Path("arm" + arm).glob("t*.xlsx")):
            k = src.stem
            raw = json.loads((src.parent / "first" / (k + ".json")).read_text())
            for label, group, plan in [
                ("pairedA", "A", raw),
                ("pairedB", "B", raw),
                ("pairedD", "D", raw),
                ("opt5", "D", preserve(raw)),
            ]:
                if arm != "C" and label != "opt5":
                    continue
                folder = Path(label) / arm / k
                e = submit(src, plan, folder, SAMPLE_CONFIG, group)
                if group == "D":
                    for _ in range(2):
                        if not e or e["stage"] not in ("preview", "prepare"):
                            break
                        e = resume(src, folder, SAMPLE_CONFIG, "D")
