"""File transport for an external decision maker. The judge stays outside."""

import json

from loop4 import sha


def packet(src, attempt, folder):
    event = json.loads((attempt / "event.json").read_text())
    if event["stage"] not in ("preview", "prepare"):
        raise ValueError("not repairable")
    raw = src.read_bytes()
    plan = (attempt / "plan.json").read_bytes()
    if sha(raw) != event["source"] or sha(plan) != event["plan"]:
        raise ValueError("changed input")
    folder.mkdir(parents=True)
    (folder / "source.xlsx").write_bytes(raw)
    (folder / "plan.json").write_bytes(plan)
    (folder / "error.txt").write_text(event["error"])


def decision(directory):
    answers = json.loads((directory / "actions.json").read_text())
    expected = {p.name for p in directory.iterdir() if p.is_dir() and p.name.isdigit()}
    if set(answers) != expected:
        raise ValueError("missing or unexpected responses")
    table = {}
    for name, row in answers.items():
        p = directory / name
        if (
            row["action"] not in ("parents", "schedule", "hold")
            or not row["reason"].strip()
        ):
            raise ValueError("invalid decision")
        key = (
            sha((p / "source.xlsx").read_bytes()),
            (p / "error.txt").read_text(),
            json.dumps(json.loads((p / "plan.json").read_text()), sort_keys=True),
        )
        if key in table:
            raise ValueError("duplicate packet")
        table[key] = row["action"]

    def respond(src, plan, error):
        key = (sha(src.read_bytes()), error, json.dumps(plan, sort_keys=True))
        if key not in table:
            raise ValueError("unbound response")
        return table.pop(key)

    return respond, table
