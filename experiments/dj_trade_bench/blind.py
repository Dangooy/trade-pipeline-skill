"""Private RFQ blind runs. No network, mail API, writes to the input, or order output."""
import argparse, hashlib, json, os, zipfile
from pathlib import Path
from datetime import datetime, timezone
from trade_pipeline.understanding.rfq_mapping import outline, window, execute

ENGINE = 'bff0d8ba38ea01bf9bf65d0f5fe127cb980b3be9'
def sha(b):
    return hashlib.sha256(b).hexdigest()
def stamp():
    return datetime.now(timezone.utc).isoformat()
def enc(d):
    return json.dumps(d,ensure_ascii=False,sort_keys=True,allow_nan=False,default=str).encode()
def require(ok, msg):
    if not ok:
        raise SystemExit(msg)
def put(p, data):
    with p.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
def book(p):
    require(p.stat().st_size <= 20*1024**2, "oversize")
    with zipfile.ZipFile(p) as z:
        require(len(z.infolist())<=5000 and sum(i.file_size for i in z.infolist())<=100*1024**2, "oversize zip")
        require(not any(i.lower().endswith("vbaproject.bin") for i in z.namelist()), "macro")
    return sha(p.read_bytes())
def chain(files):
    prev = None
    meta = json.loads(files["meta.json"])
    require(meta["engine"]==ENGINE,"engine")
    rows=[]
    for n in range(1,4):
        key=f"plan{n}.json"
        if key not in files: break
        work=json.loads(files[f"start{n}.json"])
        done=json.loads(files[f"result{n}.json"])
        require(work["plan"]==sha(files[key]) and work["previous"]==prev and
                done["start"]==sha(files[f"start{n}.json"]) and work["meta"]==sha(files["meta.json"]), "broken history")
        rows.append(done)
        prev=sha(files[f"result{n}.json"])
    require(len(files)==1+3*len(rows),"incomplete attempt: preserve and quarantine")
    return rows
def validate(files):
    rows=chain(files)
    require(rows,"no attempt")
    return rows
def trial(a):
    d=a.log
    d.mkdir(mode=0o700,exist_ok=True)
    require(not (d/"seal.json").exists(),"already sealed")
    src=book(a.xlsx)
    raw=a.original or a.xlsx
    meta=enc(dict(engine=ENGINE,model=a.model,raw_sha256=sha(raw.read_bytes()),xlsx_sha256=src,
                  unit=a.unit,header=a.header))
    if not (d/"meta.json").exists(): put(d/"meta.json",meta)
    require((d/"meta.json").read_bytes()==meta,"source, model or task changed")
    files={p.name:p.read_bytes() for p in d.iterdir()}
    n=len(chain(files))+1
    require(n<=3 and (n==1 or a.reason.strip()),"retry budget or missing reason")
    data=a.plan.read_bytes()
    require(len(data)<=256000 and data not in [files[f"plan{i}.json"] for i in range(1,n)],"oversize or repeated mapping")
    plan=d/f"plan{n}.json"
    put(plan,data)
    start=enc(dict(at=stamp(),plan=sha(data),meta=sha(meta),reason=a.reason,
                   previous=sha(files[f"result{n-1}.json"]) if n>1 else None))
    put(d/f"start{n}.json",start)
    try:
        out=execute(a.xlsx,plan,expected_unit=a.unit,expected_header=a.header)
        flags=[k for k in ("other_sheets","blank_quantities") if out.get(k)]
        if any(i.get("unit_inferred") for i in out["items"]): flags.append("unit_inferred")
        if not out["items"]: flags.append("empty")
        result=dict(validation="REVIEW" if flags else "VALIDATED",flags=flags,count=len(out["items"]),preview_digest=sha(enc(out)))
    except Exception as e:
        out=dict(error=type(e).__name__,detail=str(e))
        result=dict(validation="STOP",error=type(e).__name__,error_digest=sha(enc(out)))
    require(book(a.xlsx)==src and plan.read_bytes()==data,"input changed")
    result.update(at=stamp(),start=sha(start))
    put(d/f"result{n}.json",enc(result))
    print(enc([result,out]).decode())
def freeze(a):
    d=a.log
    files={p.name:p.read_bytes() for p in d.iterdir() if p.name!="seal.json"}
    rows=validate(files)
    require(a.note.strip() and (a.status=="HOLD" or rows[-1]["validation"]=="VALIDATED"),"unresolved, use HOLD")
    seal=dict(first=rows[0]["validation"],attempts=len(rows),status=a.status,note=a.note,
              digests={k:sha(v) for k,v in files.items()})
    p=d/"seal.json"
    if not p.exists(): put(p,enc(dict(at=stamp(),**seal)))
    v=json.loads(p.read_bytes())
    v.pop("at")
    require(v==seal, "sealed record mismatch")
    with zipfile.ZipFile(a.archive,"x",zipfile.ZIP_DEFLATED) as z:
        for k,b in files.items(): z.writestr(k,b)
        z.writestr("seal.json",p.read_bytes())
    print(sha(a.archive.read_bytes()))
def check(a):
    require(sha(a.archive.read_bytes())==a.digest,"archive mismatch")
    with zipfile.ZipFile(a.archive) as z:
        require(len(set(z.namelist()))==len(z.namelist()),"duplicate")
        s=json.loads(z.read("seal.json"))
        files={k:z.read(k) for k in z.namelist() if k!="seal.json"}
    require(s["digests"]=={k:sha(b) for k,b in files.items()},"file mismatch")
    rows=validate(files)
    require(s["first"]==rows[0]["validation"] and len(rows)==s["attempts"] and
            (s["status"]=="HOLD" or (s["status"]=="MAPPED" and rows[-1]["validation"]=="VALIDATED")),"seal")
    print(enc(s).decode())
if __name__=="__main__":
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    commands=parser.add_subparsers(required=True)
    p=commands.add_parser("view")
    p.add_argument("xlsx",type=Path)
    p.add_argument("selection",nargs="?")
    def view(a):
        book(a.xlsx)
        print(enc(window(a.xlsx,a.selection) if a.selection else outline(a.xlsx)).decode())
    p.set_defaults(run=view)
    p=commands.add_parser("try")
    for k in ("xlsx","plan","log"): p.add_argument(k,type=Path)
    p.add_argument("--model",required=True)
    p.add_argument("--original",type=Path)
    p.add_argument("--reason",default="")
    p.add_argument("--unit")
    p.add_argument("--header")
    p.set_defaults(run=trial)
    p=commands.add_parser("freeze")
    p.add_argument("log",type=Path)
    p.add_argument("archive",type=Path)
    p.add_argument("status",choices=["HOLD","MAPPED"])
    p.add_argument("note")
    p.set_defaults(run=freeze)
    p=commands.add_parser("check")
    p.add_argument("archive",type=Path)
    p.add_argument("digest")
    p.set_defaults(run=check)
    a=parser.parse_args()
    a.run(a)
