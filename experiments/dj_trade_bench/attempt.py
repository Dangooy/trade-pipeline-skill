"""Score one frozen mapping. Only public validation errors belong in retries."""

from hashlib import sha256
from pathlib import Path

from trade_pipeline.understanding.rfq_mapping import execute
from trade_pipeline.pipeline.review_quote import prepare
from bench import rfq_case


def attempt(source, plan, truth):
    record = {
        "sha": sha256(Path(plan).read_bytes()).hexdigest(),
        "source_sha": sha256(Path(source).read_bytes()).hexdigest(),
    }
    try:
        preview = execute(source, plan)
    except ValueError as error:
        preview = {"blocked": str(error)}
    if preview.get("items"):
        units = {x["unit"] for x in preview["items"]}
        unit = next(iter(units)) if len(units) == 1 else None
        record["unit"] = unit
        try:
            record["key"] = prepare(source, plan, unit)["review_id"]
        except ValueError as error:
            record["stop"] = str(error)
    record["reason"] = preview.get("blocked", "")
    record.update(rfq_case(truth, preview))
    return record
