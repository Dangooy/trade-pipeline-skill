"""Offline evidence-only recovery. No labels, authorization or document side effects."""

import hashlib
import json
from pathlib import Path

from trade_pipeline.understanding.rfq_parts import require


def feedback(event):
    message = event.get("error", "")
    if event["stage"] in {"preview", "prepare"} and message.startswith(
        ("分组", "未映射的可能数量", "有未解释行")
    ):
        return message
    if event["stage"] == "preview" and "的证据缺失、隐藏或为公式" in message:
        return message
    return None


def canonical(value):
    return json.dumps(value, sort_keys=True, allow_nan=False)


def fixed(plan):
    return {
        **plan,
        "blocks": [
            {k: v for k, v in b.items() if k not in ("groups", "schedule_total")}
            for b in plan["blocks"]
        ],
    }


def admit(source, history, event, proposal):
    """Read only frozen, private attempts and trusted validator events."""
    require(1 <= len(history) <= 2 and feedback(event), "不允许重试")
    original = history[0]
    digest = hashlib.sha256(Path(source).read_bytes()).hexdigest()
    require(digest == original["sha256"] == event["source"], "原件已变更")
    require(
        all("pause" not in b and "op" not in b for b in original["blocks"]),
        "不得解除暂停或修改提取方式",
    )
    require(canonical(fixed(original)) == canonical(fixed(proposal)), "修订改变明细或原件范围")
    require(canonical(proposal) not in {canonical(p) for p in history}, "重复映射")
    for old, new in zip(history[-1]["blocks"], proposal["blocks"], strict=True):
        if "schedule_total" in old:
            require(new == old, "不能替换已有合计依据")
        if old.get("groups") and "schedule_total" not in new:
            require(set(old["groups"]) <= set(new.get("groups", [])), "不能移除分组")
        if new != old:
            require(
                "context" in old and ("schedule_total" in new or "groups" in new),
                "只准补充标题依据",
            )
    return proposal


def unchanged(before, after):
    """Revalidation may add normalized size/standard fields but never change line facts."""
    keys = (
        "source_row",
        "description_cell",
        "description_raw",
        "quantity_cell",
        "quantity",
        "unit",
        "group",
    )

    def facts(items):
        return [tuple(i.get(k) for k in keys) for i in items]

    require(facts(before) == facts(after), "预览明细发生漂移")


def loop(source, initial, validate, respond):
    """Drive at most two evidence edits. validate never writes business documents.

    validate(source, plan) returns a validator event with stage, source digest,
    optional error and optional preview items. respond only receives the source,
    current plan and public error. A None reply is an explicit stop.
    """
    from copy import deepcopy

    history = []
    events = []
    plan = deepcopy(initial)
    for i in range(3):
        history.append(plan)
        event = validate(source, deepcopy(plan))
        require(
            event["source"]
            == initial["sha256"]
            == hashlib.sha256(Path(source).read_bytes()).hexdigest(),
            "原件已变更",
        )
        if "items" in event:
            for earlier in events:
                if "items" in earlier:
                    unchanged(earlier["items"], event["items"])
        events.append(event)
        error = feedback(event)
        if i == 2 or not error or any("pause" in b or "op" in b for b in plan["blocks"]):
            break
        reply = respond(source, deepcopy(plan), error)
        if reply is None:
            break
        plan = deepcopy(admit(source, history, event, reply))
    return history, events
