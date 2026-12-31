import json, sys
from pathlib import Path
import pytest
from desk import validate, main
from summary6 import norm


@pytest.mark.parametrize("bad", [0, -1, True, "1", None, float("inf")])
def test_invalid(bad):
    assert validate(dict(state="OK", items=[[1, bad, "kg"]], totals={"kg": bad}))


def test_decimal():
    assert not validate(
        dict(state="OK", items=[[1, 0.1, "kg"], [2, 0.2, "kg"]], totals={"kg": 0.3})
    )


def test_hold():
    assert validate(dict(state="HOLD"))
    assert norm(dict(state="HOLD", reason="unknown")) == "HOLD"


@pytest.mark.parametrize("arm", list("ABCD"))
def test_gate(tmp_path, monkeypatch, arm):
    c = tmp_path / "control" / "s"
    c.mkdir(parents=True)
    p = tmp_path / "s"
    p.mkdir()
    (c / "arm").write_text(arm)
    monkeypatch.chdir(p)
    Path("a").write_text("{}")
    monkeypatch.setattr(sys, "argv", ["desk", "submit", "X", "a"])
    for i in range(2):
        with pytest.raises(SystemExit) as e:
            main()
        assert e.value.code == (75 if arm == "D" and not i else 2 if arm in "CD" else 0)
    assert len(list(c.glob("*.json"))) == 2
