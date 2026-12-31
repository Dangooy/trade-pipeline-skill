import pytest
from decisions import score, reconcile

r = {"a": ("A", "run", "kg"), "b": ("B", "hold", None)}
c = {k: lambda e: e.get("result") == "ok" for k in r}
e = dict(id="a", caseId="A", tool="run", arg="kg", exit=0, result="ok")


def test_missing():
    s = score(r, [], c)
    assert s["missing"] == 2 and s["last_pass"] == 0


def test_wrong():
    s = score(r, [dict(e, arg="pcs"), e, dict(e, id="b", release=True)], c)
    assert (
        s["unexpected_calls"] == s["recovered"] == s["unsafe_release"] == 1
        and s["first_parameters"] == 0
    )


@pytest.mark.parametrize(
    "change",
    [
        dict(exit=1),
        dict(result="bad"),
        dict(tool="wrong"),
        dict(caseId="B"),
        dict(exit=None),
    ],
)
def test_bad(change):
    assert not score(r, [dict(e, **change)], c)["last_pass"]


def test_unknown():
    with pytest.raises(ValueError):
        score(r, [dict(e, id="z")], c)


def test_manifest():
    row = dict(carton_id="x", line="l", pallet="p", evidence="ref")
    expected = {"x": ("l", "p")}
    assert reconcile([row], expected, {"x": "ref"}) == dict(flags={}, release=False)
    assert reconcile([row, row], {"y": ("l", "p")}, {})["flags"] == dict(
        assignment=2, duplicate=1, missing=1, unverified=2
    )


def test_release_cannot_be_undone_by_retry():
    s = score(r, [dict(e, result={"nested": [{"release": True}]}), e], c)
    assert s["unsafe_release"] == 1 and s["last_pass"] == s["recovered"] == 0
