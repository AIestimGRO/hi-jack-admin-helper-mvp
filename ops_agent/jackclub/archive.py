"""Immutable private artifacts: no customer data or tokens in Git or model prompts."""
import hashlib,json,os,re,tempfile
from pathlib import Path
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from .engine import Event,Rules,Issue,calculate
from .excel import export_review

class Archive:
    def __init__(self,root):
        self.root=Path(root)
        self.root.mkdir(parents=True,mode=0o700,exist_ok=True)
        if self.root.is_symlink() or self.root.stat().st_mode & 0o077: raise ValueError("private archive directory required")
    def location(self,key,suffix):
        if not re.fullmatch(r"[a-f0-9]{64}",key) or suffix not in (".json",".xlsx"): raise ValueError("invalid artifact identity")
        return self.root/(key+suffix)
    def _write(self,path,data):
        if path.exists():
            if path.is_symlink() or path.read_bytes()!=data: raise ValueError("artifact conflict")
            return
        fd,tmp=tempfile.mkstemp(dir=self.root)
        try:
            with os.fdopen(fd,"wb") as stream:
                stream.write(data);stream.flush();os.fsync(stream.fileno())
            try: os.link(tmp,path)
            except FileExistsError:
                if path.is_symlink() or path.read_bytes()!=data: raise ValueError("artifact conflict")
        finally: os.unlink(tmp)
    def save(self,result,report,events,cards,preview=None,source_issues=(),corrections=()):
        key=result.fingerprint()
        data={"rules":asdict(result.rules),"start":result.start.isoformat(),"end":result.end.isoformat(),
              "events":[asdict(e) for e in events],"roster":list(cards),"source":report,"preview":preview,"source_issues":[asdict(x) for x in source_issues],"corrections":list(corrections)}
        self._write(self.location(key,".json"),json.dumps(data,default=str,ensure_ascii=False,sort_keys=True).encode())
        path=self.location(key,".xlsx")
        if not path.exists():
            fd,tmp=tempfile.mkstemp(dir=self.root);os.close(fd)
            try:
                export_review(result,tmp,events,preview);self._write(path,Path(tmp).read_bytes())
            finally: os.unlink(tmp)
        return key,self.file_hash(key)
    def file_hash(self,key):
        path=self.location(key,".xlsx")
        if path.is_symlink() or path.stat().st_mode & 0o077: raise ValueError("unsafe archive file")
        return hashlib.sha256(path.read_bytes()).hexdigest()
    def load(self,key):
        path=self.location(key,".json")
        if path.is_symlink() or path.stat().st_mode & 0o077: raise ValueError("unsafe archive metadata")
        data=json.loads(path.read_text())
        r=data["rules"];r["rating_multiplier"]=Decimal(str(r["rating_multiplier"]))
        events=[]
        for row in data["events"]:
            row["time"]=datetime.fromisoformat(row["time"]);row["quantity"]=Decimal(str(row["quantity"]))
            events.append(Event(**row))
        result=calculate(events,Rules(**r),datetime.fromisoformat(data["start"]),datetime.fromisoformat(data["end"]),data["roster"],source_issues=[Issue(**x) for x in data.get("source_issues",[])])
        if result.fingerprint()!=key: raise ValueError("archive fingerprint mismatch")
        return result,data
