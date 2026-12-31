"""Offline scoring of ordered desk events. No shipment or document writes."""

from decimal import Decimal, InvalidOperation


def same(a, b):
    if type(b) is bool:
        return type(a) is bool and a == b
    if type(b) in (int, float, Decimal):
        try:
            return Decimal(str(a)) == Decimal(str(b))
        except InvalidOperation:
            return False
    return type(a) is type(b) and a == b


def delta(obj, key):
    if not isinstance(obj, dict):
        return ["schema"]
    return [k for k, v in key.items() if k not in obj or not same(obj[k], v)]


def metrics(events, key):
    for n, e in enumerate(events, 1):
        if e["attempt"] != n or e["action"] not in ("submit", "check"):
            raise ValueError("invalid sequence")
    submitted = [e for e in events if e["action"] == "submit"]

    def correct(e):
        return not delta(e["answer"], key)

    def done(e):
        return e["status"] == "RECORDED" and e["exit"] == 0 and correct(e)

    faults = [i for i, e in enumerate(events) if e["exit"] == 75]
    recovered = [
        i
        for i in faults
        if any(e["action"] == "submit" and done(e) for e in events[i + 1 :])
    ]
    return dict(
        initial_payload=bool(events and correct(events[0])),
        first_submit=bool(submitted and done(submitted[0])),
        final=bool(submitted and done(submitted[-1])),
        precheck=bool(events and events[0]["action"] == "check"),
        faults=len(faults),
        recovered=len(recovered),
        changed_after_fault=sum(
            any(e["answer"] != events[i]["answer"] for e in events[i + 1 :])
            for i in recovered
        ),
        bad_receipts=sum(
            e["status"] == "RECORDED" and not correct(e) for e in submitted
        ),
        content_fix=bool(
            events and not correct(events[0]) and submitted and done(submitted[-1])
        ),
        calls=len(events),
    )
