import json, pytest, hashlib, subprocess, sys
from openpyxl import Workbook
from pathlib import Path
from experiment5 import submit, resume, engine
from live5 import run, validate


def setup(tmp_path):
    f = tmp_path / "input.xlsx"
    w = Workbook()
    w.active.append(["Item", "Qty pcs"])
    w.active.append(["Nut M10", 123])
    w.save(f)
    p = dict(
        version=2,
        sha256=engine.sha(f.read_bytes()),
        sheet="Sheet",
        blocks=[
            dict(description="A", quantity="B", unit="pcs", header=1, rows=[[2, 2]])
        ],
    )
    return f, p


def test_packets(tmp_path):
    f, p = setup(tmp_path)
    for a in "ABCD":
        d = tmp_path / a
        d.mkdir()
        engine.save(d / "first.json", p)
        engine.save(
            d / "run.json",
            dict(model="gpt-6.3-astra", session=a, seconds=1, calls=2, isolated=True),
        )
    cmd = [sys.executable, str(Path(__file__).with_name("blind.py"))]
    subprocess.run(
        cmd + ["try", "input.xlsx", "A/first.json", "log", "--model", "fixture"],
        cwd=tmp_path,
        check=True,
    )
    subprocess.run(
        cmd + ["freeze", "log", "frozen.zip", "HOLD", "test"], cwd=tmp_path, check=True
    )
    z = tmp_path / "frozen.zip"
    h = engine.sha(z.read_bytes())
    result = run(f, z, h, tmp_path, tmp_path / "test")
    assert not result["release"] and all(
        result[k][0]["stage"] == "preview_only" for k in "ABCD"
    )
    assert not list((tmp_path / "test").rglob("*.xlsx"))
    with pytest.raises(SystemExit):
        validate(f, z, "bad")
    f.write_bytes(f.read_bytes() + b" ")
    with pytest.raises(ValueError):
        validate(f, z, h)


def test_repair(tmp_path):
    f, p = setup(tmp_path)
    r = tmp_path / "r"
    e = submit(f, dict(p, blocks=[dict(pause="missing")]), r, None, "C", True)
    assert e["stage"] == "preview" and not e["calls"][0]["ok"]
    assert resume(f, r, None, "C", p, True)["stage"] == "preview_only"
    with pytest.raises(ValueError):
        resume(f, r, None, "C", p, True)


@pytest.mark.parametrize("arm", ["A", "B"])
def test_no_retries(tmp_path, arm):
    f, p = setup(tmp_path)
    with pytest.raises(ValueError):
        resume(f, tmp_path, None, arm, p, True)
