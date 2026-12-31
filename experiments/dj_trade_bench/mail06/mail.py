"""Stage one frozen, independently qualified xlsx for the private shadow trial."""

import hashlib, sys, zipfile, random, shutil, json
from pathlib import Path


def stage(src, digest, parent):
    raw = src.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("wrong source")
    with zipfile.ZipFile(src) as z:
        if (
            len(z.infolist()) > 5000
            or sum(v.file_size for v in z.infolist()) > 50000000
            or any(
                "vbaproject" in n.lower()
                or "externallinks/" in n.lower()
                or "embeddings/" in n.lower()
                for n in z.namelist()
            )
        ):
            raise ValueError("quarantine")
        if "xl/workbook.xml" not in z.namelist():
            raise ValueError("not xlsx")
    parent.mkdir()
    seed = int(digest[:16], 16)
    r = random.Random(seed)
    for b in range(3):
        arms = list("ABCD")
        r.shuffle(arms)
        for i, g in enumerate(arms):
            p = parent / f"s{4 * b + i + 1:02}"
            c = parent / "control" / p.name
            p.mkdir()
            c.mkdir(parents=True)
            (c / "arm").write_text(g)
            (c / "order").write_text(json.dumps([str(src)]))
            (p / "X.xlsx").write_bytes(raw)
            (p / "X.xlsx").chmod(0o444)
            for f in ["TASK", "ENV"]:
                shutil.copyfile("v06/" + f, p / f)
            if g != "A":
                shutil.copyfile("lab1/SKILL.md", p / "SKILL.md")
            (p / "desk").write_text(
                "import runpy;runpy.run_path('../../v06/desk.py',run_name='__main__')"
            )


if __name__ == "__main__":
    stage(Path("input.xlsx"), sys.argv[1], Path("sessions"))
