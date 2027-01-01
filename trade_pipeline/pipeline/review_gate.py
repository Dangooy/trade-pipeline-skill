"""Review decisions live in the operator's trusted store, outside customer input."""

import hashlib
import json
from datetime import datetime, timezone

from ..models.amounts import PricingError
from ..understanding.rfq_parts import require


def _unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "确认记录存在重复字段")
    return result


def decision(root, record):
    source = record["source_sha256"]
    directory = root / "decisions"
    path = directory / (source + ".json")
    require(
        not any(p.is_symlink() for p in (root, directory, path)),
        "不接受链接确认记录",
    )
    cells = record.get("confirmed_exclusions", [])
    if not path.exists():
        require(not cells, "空量排除缺少独立确认记录")
        return None
    require(path.is_file() and path.stat().st_size <= 65536, "确认记录文件异常")
    raw = path.read_bytes()
    try:
        data = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(data, dict):
            raise ValueError
        if data.get("decision") in ("HOLD", "CONFLICT"):
            raise PricingError("原件存在未解决冲突，暂停报价")
        timestamp = datetime.fromisoformat(data["confirmed_at"])
        if timestamp.tzinfo is None or timestamp > datetime.now(timezone.utc):
            raise ValueError
    except PricingError:
        raise
    except (KeyError, ValueError, TypeError, RecursionError) as exc:
        raise PricingError("确认记录格式或时间异常") from exc
    expected = {
        "source_sha256": source,
        "plan_sha256": record["plan_sha256"],
        "sheet": record["preview"]["sheet"],
        "cells": cells,
        "decision": "EXCLUDE_BLANKS" if cells else "RESOLVED",
    }
    require(
        set(data) == set(expected) | {"reviewer", "confirmed_at", "evidence_ref"}
        and all(data[k] == v for k, v in expected.items())
        and all(type(data[k]) is str and data[k].strip() for k in ("reviewer", "evidence_ref")),
        "确认记录与原件、映射或排除范围不符",
    )
    return hashlib.sha256(raw).hexdigest()


def recheck(root, record):
    require(record.get("review_schema") == "sections-v2", "映射校验规则已更新，请重新核对")
    require(
        "decision_sha256" in record and record["decision_sha256"] == decision(root, record),
        "核对版本或确认记录变更，请重新核对",
    )
