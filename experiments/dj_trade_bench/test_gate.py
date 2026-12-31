from blind_gate import evaluate
import pytest


@pytest.mark.parametrize("group", list("ABCD"))
def test_comparison(group):
    for action in ("check", "submit"):
        e = evaluate(group, action, {"release": 0}, {"release": False}, 1)
        assert (e[2] == 2) == (action == "check" or group in "CD")


def test_recovery():
    assert [
        evaluate("D", "submit", {"x": True}, {"x": True}, i, "TIMEOUT")[2]
        for i in (1, 2)
    ] == [75, 0]


def test_config():
    with pytest.raises(ValueError):
        evaluate("Q", "submit", {}, {}, 1)
