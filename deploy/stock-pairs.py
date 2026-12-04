#!/usr/bin/env python3
"""Operator-only configuration of explicitly approved SKU pairs.
No iiko writes; validates current snapshot and preserves unrelated settings.
Run from the repo root with PYTHONPATH=. and the agent's active iiko env.
"""
import argparse
import fcntl
import json
import os
import shutil
import stat
import tempfile
from pathlib import Path
from contextlib import closing
from datetime import datetime, timezone

from ops_agent.iiko_analytics import open_readonly, latest, load_audit_config
from ops_agent.iiko_discrepancies import audit_discrepancies, _products
from ops_agent.stock_policy import controlled, catalog_config

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--pair",action="append",default=[],metavar="ALIAS_ID=MAIN_ID")
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    if not args.pair:parser.error("At least one explicitly approved pair required")
    if os.geteuid()!=0:raise SystemExit("Run as VPS operator (root)")
    org=os.environ["HJOPS_IIKO_ORGANIZATION"]
    path=Path(os.environ.get("HJOPS_IIKO_AUDIT_CONFIG","/var/lib/hi-jack-ops-iiko-test/audit.json"))
    dbpath=os.environ.get("HJOPS_IIKO_DATABASE","/var/lib/hi-jack-ops-iiko-test/inventory.sqlite")
    with closing(open_readonly(dbpath)) as db:
        catalog,cat_at,_=latest(db,org,"catalog")
        stock,at,_=latest(db,org,"stock")
    if not cat_at or not at:raise SystemExit("Missing catalog or stock snapshot")
    products=_products(catalog["products"])
    if path.is_symlink() or not path.parent.is_dir():raise SystemExit("Invalid audit file location")
    with open(path.parent/(path.name+".operator.lock"),"a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        config=load_audit_config(path)
        pairs=dict(config.get("approved_pairs",{}))
        proposed={}
        for value in args.pair:
            alias,sep,main_id=value.partition("=")
            if not sep or alias in proposed or not alias or not main_id:raise SystemExit("Invalid or duplicate pair")
            if alias in pairs and pairs[alias]!=main_id:raise SystemExit("Existing approval conflicts; review manually")
            if alias in config.get("standalone_ids",[]):raise SystemExit("SKU already configured standalone; review manually")
            if alias not in products or main_id not in products:raise SystemExit("SKU missing/inactive")
            proposed[alias]=main_id
        pairs.update(proposed)
        policy=catalog_config(catalog["products"],config)
        for alias,main_id in proposed.items():
            a,b=products[alias],products[main_id]
            if not controlled(a,policy) or not controlled(b,policy):raise SystemExit("Pair outside controlled physical catalog")
            if a.get("parentGroupId")!=b.get("parentGroupId"):raise SystemExit("Different catalog groups; manual review required")
            print(f"{a['name']} ({alias}) -> {b['name']} ({main_id})")
        audit_discrepancies(catalog["products"],catalog["stores"],stock["stock"],pairs,org,standalone_ids=config.get("standalone_ids",[]))
        print("Pair mappings validated against catalog",cat_at)
        if not args.apply:
            print("DRY RUN ONLY")
            return
        config["approved_pairs"]=pairs
        if path.exists():
            st=path.stat()
            if not stat.S_ISREG(st.st_mode):raise SystemExit("Not a regular audit file")
            backup_dir=Path("/root/hjops-backups")
            backup_dir.mkdir(mode=0o700,exist_ok=True)
            backup=backup_dir/("audit-"+datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")+".json")
            shutil.copy2(path,backup)
            os.chmod(backup,0o600)
            print("Backup:",backup)
            uid,gid,mode=st.st_uid,st.st_gid,stat.S_IMODE(st.st_mode)
        else:
            import pwd
            account=pwd.getpwnam("hjops")
            uid,gid,mode=account.pw_uid,account.pw_gid,0o600
        fd,tmp=tempfile.mkstemp(prefix=".audit-",dir=path.parent)
        try:
            with os.fdopen(fd,"w",encoding="utf-8") as file:
                json.dump(config,file,ensure_ascii=False,indent=2,sort_keys=True)
                file.write("\n");file.flush();os.fsync(file.fileno())
                os.fchown(file.fileno(),uid,gid)
                os.fchmod(file.fileno(),mode)
            os.replace(tmp,path)
        finally:
            if os.path.exists(tmp):os.unlink(tmp)
        print("Approved pair configuration saved. No iiko write.")
if __name__=="__main__":
    main()
