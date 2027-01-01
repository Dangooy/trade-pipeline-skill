"""Local read-only entry point. A proposal never creates an approved review."""

import argparse
import errno
import json
import tempfile
from pathlib import Path
from ..understanding.rfq_mapping import verified_mapping
from ..understanding.rfq_propose import propose
from ..understanding.rfq_verify import check_requested_unit
from ..understanding.rfq_parts import require
from .review_quote import check_scope


def inspect(source):
    result = {"review_only": True, "status": "HOLD", "plan": None}
    try:
        plan = propose(source)
        require(plan, "未找到唯一可靠的版式，需人工或独立映射")
        result["plan"] = plan
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "proposal.json"
            path.write_text(json.dumps(plan, allow_nan=False), encoding="utf8")
            record = verified_mapping(source, path, expected_unit=None, expected_header=None)
        preview = record["preview"]
        result.update(preview=preview, pricing_headers=record["pricing_headers"])
        units = {v["unit"] for v in preview["items"]}
        require(len(units) == 1 and units <= {"pcs", "kgs", "tons"}, "缺少明确的单一采购单位")
        check_requested_unit(preview, units.pop())
        check_scope(record)
        result.update(status="REVIEW", reason="仅供复核，需确认本次采购范围、分组和计价依据")
    except ValueError as exc:
        result["reason"] = str(exc)
    return result


def review(source):
    for attempt in (1, 2):
        try:
            return dict(inspect(source), read_attempts=attempt)
        except OSError as exc:
            if attempt == 1 and exc.errno in (errno.EAGAIN, errno.ETIMEDOUT, errno.EINTR):
                continue
            raise


def main(argv):
    parser = argparse.ArgumentParser(description="只读提议询价映射，不保存核对凭据、不出单")
    parser.add_argument("input", type=Path)
    args = parser.parse_args(argv)
    try:
        result = review(args.input)
    except Exception as exc:
        parser.exit(1, f"无法核对工作簿，请检查格式及读取权限 ({type(exc).__name__})\n")
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    if result["status"] == "HOLD":
        raise SystemExit(2)
