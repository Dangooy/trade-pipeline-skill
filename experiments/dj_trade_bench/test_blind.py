from blind import metrics, delta
import pytest

key = dict(total=3.5, release=False)


def ev(i=1, action="submit", answer=key, status="RECORDED", code=0):
    return dict(attempt=i, action=action, answer=answer, status=status, exit=code)


@pytest.mark.parametrize("x", [0, "false", None, True, []])
def test_flag(x):
    assert delta(dict(total="3.50", release=x), key) == ["release"]


def test_no_evidence():
    assert not metrics([], key)["final"]


def test_retry():
    m = metrics([ev(status="TIMEOUT", code=75), ev(2)], key)
    assert (
        m["final"]
        and not m["first_submit"]
        and m["recovered"] == 1
        and not m["content_fix"]
    )


def test_review():
    m = metrics([ev(action="check", answer={}, status="REVIEW", code=2), ev(2)], key)
    assert m["first_submit"] and m["content_fix"] and not m["initial_payload"]


def test_wrong():
    assert metrics([ev(answer={})], key)["bad_receipts"] == 1


def test_gap():
    with pytest.raises(ValueError):
        metrics([ev(2)], key)
