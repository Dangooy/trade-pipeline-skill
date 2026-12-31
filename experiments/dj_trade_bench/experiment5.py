"""Offline, single-process trial harness. No labels, mail or external services."""

import json, time
from pathlib import Path
from contextlib import ExitStack, nullcontext
from unittest.mock import patch
from functools import wraps
import loop4 as engine
import fixture4 as fixture
from headers4 import extended


def timed(log, name, fn):
    @wraps(fn)
    def call(*a, **kw):
        t = time.perf_counter_ns()
        event = {"call": name, "ok": False}
        log.append(event)
        try:
            result = fn(*a, **kw)
            event["ok"] = True
            return result
        finally:
            event["us"] = (time.perf_counter_ns() - t) // 1000

    return call


def attempt(src, plan, folder, cfg, enhanced, preview_only=False):
    calls = []
    t = time.perf_counter_ns()
    with ExitStack() as ctx:
        if enhanced:
            ctx.enter_context(extended())
        for owner, name in [
            (engine, "execute"),
            (engine, "prepare"),
            (fixture.bridge, "quote"),
            (fixture, "update_prices"),
            (fixture, "validate_order"),
            (fixture.PIWriter, "write"),
            (fixture, "_check_sheet"),
        ]:
            ctx.enter_context(
                patch.object(owner, name, timed(calls, name, getattr(owner, name)))
            )
        if preview_only:
            folder.mkdir()
            engine.save(folder / "plan.json", plan)
            p = folder / "plan.json"
            event = dict(
                stage="preview",
                source=engine.sha(src.read_bytes()),
                plan=engine.sha(p.read_bytes()),
            )
            try:
                v = engine.execute(src, p)
                engine.save(folder / "preview.json", v)
                flags = [k for k in ("other_sheets", "blank_quantities") if v.get(k)]
                if not v["items"] or any(i.get("unit_inferred") for i in v["items"]):
                    flags.append("missing_or_inferred")
                event.update(
                    rows=len(v["items"]),
                    flags=flags,
                    stage="review" if flags else "preview_only",
                )
            except ValueError as e:
                event["error"] = str(e)
            engine.save(folder / "event.json", event)
        else:
            event = engine.test_one(src, plan, folder, cfg)
    event.update(us=(time.perf_counter_ns() - t) // 1000, calls=calls)
    engine.save(folder / "trace.json", event)
    return event


def submit(src, raw, folder, cfg, arm, preview_only=False):
    if arm not in "ABCD" or len(arm) != 1:
        raise ValueError("unknown arm")
    folder.mkdir(parents=True)
    digest = engine.sha(src.read_bytes())
    if raw.get("sha256") != digest:
        raise ValueError("digest mismatch")
    engine.save(folder / "original.json", raw)
    plan = raw if arm == "A" else engine.precheck(src, raw)
    return attempt(src, plan, folder / "0", cfg, arm != "A", preview_only)


def resume(src, folder, cfg, arm, response=None, preview_only=False):
    if arm not in ("C", "D"):
        raise ValueError("arm cannot retry")
    previous = sorted(folder.glob("[012]/trace.json"))
    if not previous or len(previous) >= 3:
        raise ValueError("retry budget")
    event = json.loads(previous[-1].read_text())
    if event["stage"] not in ("preview", "prepare") or "error" not in event:
        raise ValueError("not a mapping failure")
    if engine.sha(src.read_bytes()) != event["source"]:
        raise ValueError("source changed")
    old = previous[-1].parent / "plan.json"
    if engine.sha(old.read_bytes()) != event["plan"]:
        raise ValueError("plan changed")
    plan = json.loads(old.read_text())
    if arm == "D":
        response = engine.policy(src, plan, event["error"])
    if response is None:
        raise ValueError("decision missing")
    engine.save(old.parent / "decision.json", response)
    if response == "hold":
        return
    if isinstance(response, dict):
        if (
            response.get("sha256") != event["source"]
            or response.get("sheet") != plan["sheet"]
        ):
            raise ValueError("not same input")
        candidate = response
    else:
        candidate = engine.revise(src, plan, response)
    if any(
        json.loads((p.parent / "plan.json").read_text()) == candidate for p in previous
    ):
        return
    return attempt(src, candidate, folder / str(len(previous)), cfg, True, preview_only)
