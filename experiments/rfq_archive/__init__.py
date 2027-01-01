"""Read-only compatibility with frozen v0.5 archives. ENGINE identifies the archive format."""

import hashlib
import json
import zipfile

ENGINE = "bff0d8ba38ea01bf9bf65d0f5fe127cb980b3be9"


def sha(b):
    return hashlib.sha256(b).hexdigest()


def enc(d):
    return json.dumps(d, ensure_ascii=False, sort_keys=True, allow_nan=False, default=str).encode()


def require(ok, msg):
    if not ok:
        raise SystemExit(msg)


def book(p):
    require(p.stat().st_size <= 20 * 1024**2, "oversize")
    with zipfile.ZipFile(p) as z:
        require(
            len(z.infolist()) <= 5000 and sum(i.file_size for i in z.infolist()) <= 100 * 1024**2,
            "oversize zip",
        )
        require(not any(i.lower().endswith("vbaproject.bin") for i in z.namelist()), "macro")
    return sha(p.read_bytes())


def chain(files):
    prev = None
    meta = json.loads(files["meta.json"])
    require(meta["engine"] == ENGINE, "engine")
    rows = []
    for n in range(1, 4):
        key = f"plan{n}.json"
        if key not in files:
            break
        work = json.loads(files[f"start{n}.json"])
        done = json.loads(files[f"result{n}.json"])
        require(
            work["plan"] == sha(files[key])
            and work["previous"] == prev
            and done["start"] == sha(files[f"start{n}.json"])
            and work["meta"] == sha(files["meta.json"]),
            "broken history",
        )
        rows.append(done)
        prev = sha(files[f"result{n}.json"])
    require(len(files) == 1 + 3 * len(rows), "incomplete attempt: preserve and quarantine")
    return rows


def validate(files):
    rows = chain(files)
    require(rows, "no attempt")
    return rows


def check(a):
    book(a.archive)
    require(sha(a.archive.read_bytes()) == a.digest, "archive mismatch")
    with zipfile.ZipFile(a.archive) as z:
        require(len(set(z.namelist())) == len(z.namelist()), "duplicate")
        s = json.loads(z.read("seal.json"))
        files = {k: z.read(k) for k in z.namelist() if k != "seal.json"}
    require(s["digests"] == {k: sha(b) for k, b in files.items()}, "file mismatch")
    rows = validate(files)
    require(
        s["first"] == rows[0]["validation"]
        and len(rows) == s["attempts"]
        and (
            s["status"] == "HOLD"
            or (s["status"] == "MAPPED" and rows[-1]["validation"] == "VALIDATED")
        ),
        "seal",
    )
    print(enc(s).decode())
