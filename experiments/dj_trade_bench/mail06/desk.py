import json, sys, time, hashlib
from pathlib import Path
from decimal import Decimal


def validate(x):
    if not isinstance(x, dict) or x.get("state") not in ("OK", "HOLD"):
        return ["state"]
    if x["state"] == "HOLD":
        return [] if str(x.get("reason") or "").strip() else ["reason"]
    rows = x.get("items")
    if not isinstance(rows, list) or not rows:
        return ["items"]
    flags = []
    for i, r in enumerate(rows):
        if (
            not isinstance(r, list)
            or len(r) != 3
            or type(r[0]) != int
            or r[0] < 1
            or type(r[1]) not in (int, float)
            or not Decimal(str(r[1])).is_finite()
            or r[1] <= 0
            or r[2] not in ("pcs", "kg", "t", "pair", "set")
        ):
            flags.append("item " + str(i + 1))
    if not flags:
        for u in {r[2] for r in rows}:
            if (
                not isinstance(x.get("totals"), dict)
                or type(x["totals"].get(u)) not in (float, int)
                or sum(Decimal(str(r[1])) for r in rows if r[2] == u)
                != Decimal(str(x["totals"][u]))
            ):
                flags.append("sum " + u)
    return flags


def main():
    start = time.monotonic()
    root = Path.cwd().resolve()
    c = root.parent / "control" / root.name
    op, t, *args = sys.argv[1:]
    if t not in ("X", "Y", "Z") or op not in ("check", "submit", "view"):
        raise ValueError()
    g = (c / "arm").read_text()
    events = sorted(c.glob(t + "-*.json"))
    n = len(events) + 1
    obj = None
    code = 0
    status = ""
    answer = None
    if op == "view":
        import openpyxl

        w = openpyxl.load_workbook(
            t + ".xlsx", read_only=True, data_only=True, keep_links=False
        )
        answer = {
            s.title: [
                [cell.coordinate, str(cell.value)]
                for row in s
                for cell in row
                if cell.value is not None
            ]
            for s in w
        }
        status = "VIEW"
    else:
        try:
            obj = json.loads(Path(args[0]).read_text())
        except Exception:
            obj = None
        flags = validate(obj)
        first = not any(json.loads(p.read_text())["op"] != "view" for p in events)
        if first and g == "D":
            status = "TEMPORARY_UNAVAILABLE"
            code = 75
        elif flags and (op == "check" or g in "CD"):
            status = "REVIEW " + str(flags)
            code = 2
        else:
            status = "RECORDED" if op == "submit" else "CHECKED"
        answer = status
    out = json.dumps(answer, ensure_ascii=False)
    with (c / f"{t}-{n:03}.json").open("x") as f:
        json.dump(
            dict(
                op=op,
                obj=obj,
                status=status,
                exit=code,
                ms=round((time.monotonic() - start) * 1000, 3),
                bytes=len(out.encode()),
            ),
            f,
        )
    print(out)
    sys.exit(code)


if __name__ == "__main__":
    main()
