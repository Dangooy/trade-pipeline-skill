"""Optional one-shot retry from a previously executed mapping. No judge access."""

from pathlib import Path
import json
from trade_pipeline.understanding.rfq_mapping import execute
from trade_pipeline.pipeline.review_quote import prepare


def retry(source, original, candidate, unit):
    before = execute(source, original)
    try:
        prepare(source, original, unit)
    except ValueError as error:
        if "分组必须逐块对应" not in str(error):
            return "not_applicable"
    else:
        return "already_ready"
    plan = json.loads(Path(original).read_text())
    changed = False
    for block in plan["blocks"]:
        if "context" in block and "groups" not in block:
            row = block["rows"][0][0] - 1
            if block["context"] != block["description"] + str(row):
                return "non_adjacent"
            block["groups"] = [row]
            changed = True
    if not changed:
        return "unchanged"
    with Path(candidate).open("x") as out:
        json.dump(plan, out, ensure_ascii=False, indent=2)
    after = execute(source, candidate)
    if before["items"] != after["items"]:
        return "preview_changed"
    prepare(source, candidate, unit)
    return "ready"
