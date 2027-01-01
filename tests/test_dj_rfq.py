import errno
import json
from unittest.mock import Mock
from openpyxl import Workbook
import pytest
from trade_pipeline.pipeline import rfq_assist as tool


def book(tmp_path, rows):
    f = tmp_path / "request.xlsx"
    w = Workbook()
    for row in rows:
        w.active.append(row)
    w.save(f)
    return f


def test_never_creates_review(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    f = book(tmp_path, [["Item", "Qty pcs"], ["Metal", 15]])
    contents = set(tmp_path.iterdir())
    before = f.read_bytes()
    r = tool.review(f)
    assert r["status"] == "REVIEW" and r["review_only"]
    assert r["preview"]["items"][0]["quantity"] == 15
    assert set(tmp_path.iterdir()) == contents and f.read_bytes() == before


@pytest.mark.parametrize("err", [errno.ETIMEDOUT, errno.EAGAIN, errno.EINTR])
def test_one_transient_read(tmp_path, monkeypatch, err):
    f = book(tmp_path, [["Item", "Qty pcs"], ["Metal", 15]])
    original = tool.propose
    mock = Mock(side_effect=[OSError(err, "temporary"), original(f)])
    monkeypatch.setattr(tool, "propose", mock)
    assert tool.review(f)["read_attempts"] == mock.call_count == 2


@pytest.mark.parametrize("err,limit", [(errno.EAGAIN, 2), (errno.EACCES, 1), (errno.ENOENT, 1)])
def test_closed_failure(monkeypatch, err, limit):
    mock = Mock(side_effect=OSError(err, "read error"))
    monkeypatch.setattr(tool, "propose", mock)
    with pytest.raises(OSError):
        tool.review("input.xlsx")
    assert mock.call_count == limit


def test_hold_not_retry(tmp_path, capsys):
    f = book(tmp_path, [["Item", "Qty pcs", "Weight kg/pc.", "QTT, kgs"], ["Metal", 5, 3, 7]])
    with pytest.raises(SystemExit) as exc:
        tool.main([str(f)])
    data = json.loads(capsys.readouterr().out)
    assert exc.value.code == 2 and data["read_attempts"] == 1 and data["status"] == "HOLD"
    assert data["preview"]["weight_conflicts"]


def test_multiple_sheets(tmp_path):
    f = tmp_path / "request.xlsx"
    w = Workbook()
    w.create_sheet()
    w.save(f)
    assert tool.review(f)["status"] == "HOLD"
