"""Approved, immutable composite read tools. No generated Python, SQL, shell,
network endpoints, recursive skills, or expanded permissions."""
import hashlib
import json
import re
import time

# Only stateless, already-authorized reads, not preview/local writes.
READS=frozenset(("health","tasks","staff","knowledge","chats","chat_history","iiko_summary",
    "sales_period","jackside_summary","tournaments","tournament_details","rating_period","rating_jobs"))
NAME=re.compile(r"[a-z][a-z0-9_]{2,39}")

def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS agent_skills(
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, version INTEGER NOT NULL,
        description TEXT NOT NULL, definition TEXT NOT NULL, digest TEXT NOT NULL,
        owner INTEGER NOT NULL, created REAL NOT NULL, UNIQUE(name,version))""")

def canonical(v):return json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
def validate(args):
    from .agent_tools import REGISTRY,ToolBlocked,safe_text
    if not NAME.fullmatch(args["name"]) or not safe_text(args["description"],300):raise ToolBlocked("Некорректное название/описание навыка")
    try:
        steps=json.loads(args["definition"])
    except (TypeError,ValueError):raise ToolBlocked("Навык должен содержать JSON списка шагов") from None
    if not isinstance(steps,list) or not 1<=len(steps)<=4:raise ToolBlocked("Навык должен содержать 1–4 операции чтения")
    # Parameter references have the exact type of their target fields. A sample
    # value is mandatory for each input and validates the whole plan at creation.
    types={};samples={}
    for step in steps:
        if not isinstance(step,dict) or set(step)!={"tool","args"} or not isinstance(step["tool"],str) or step["tool"] not in READS or not isinstance(step["args"],dict):
            raise ToolBlocked("Навык может использовать только разрешённые операции чтения")
        tool=REGISTRY[step["tool"]];actual={}
        for k,v in step["args"].items():
            if k not in tool.fields:raise ToolBlocked("Неизвестный параметр")
            field=tool.fields[k]
            if isinstance(v,dict):
                if set(v)!={"input","example"} or not isinstance(v["input"],str) or not NAME.fullmatch(v["input"]) or not field.validate(v["example"]):
                    raise ToolBlocked("Некорректный входной параметр навыка")
                key=v["input"]
                if key in types and (types[key]!=field or samples[key]!=v["example"]):raise ToolBlocked("Несовместимые типы входного параметра")
                types[key]=field;samples[key]=v["example"];actual[k]=v["example"]
            else: actual[k]=v
        tool.validate(actual)
    return steps,types,samples

def create(db,args,step):
    from .agent_tools import result,ToolBlocked
    steps,_,samples=validate(args)
    raw=canonical(steps);digest=hashlib.sha256(canonical({"name":args["name"],"description":args["description"],"steps":steps}).encode()).hexdigest()
    with db:
        prior=db.execute("SELECT id,name,version FROM agent_skills WHERE id=?",(step["id"],)).fetchone()
        if prior:return result({"skill_id":prior[0],"name":prior[1],"version":prior[2]})
        version=db.execute("SELECT COALESCE(MAX(version),0)+1 FROM agent_skills WHERE name=? AND owner=?",(args["name"],step["actor"])).fetchone()[0]
        db.execute("INSERT INTO agent_skills VALUES(?,?,?,?,?,?,?,?)",(step["id"],args["name"],version,args["description"],raw,digest,step["actor"],time.time()))
    return result({"skill_id":step["id"],"name":args["name"],"version":version,"examples":samples,"scope":"read_only","digest":digest})

def listing(db,owner):
    from .agent_tools import result
    rows=db.execute("""SELECT a.* FROM agent_skills a WHERE a.owner=? AND a.version=
        (SELECT MAX(b.version) FROM agent_skills b WHERE b.name=a.name AND b.owner=a.owner) ORDER BY a.id DESC LIMIT 21""",(owner,)).fetchall()
    return result({"items":[{"skill_id":r["id"],"name":r["name"],"version":r["version"],"description":r["description"],"steps":json.loads(r["definition"])} for r in rows[:20]],"truncated":len(rows)>20})

def run(domain,args,step):
    from .agent_tools import ToolBlocked,result
    row=domain.db.execute("SELECT * FROM agent_skills WHERE id=? AND owner=?",(args["skill_id"],step["actor"])).fetchone()
    if not row:raise ToolBlocked("Навык не найден")
    definition={"name":row["name"],"description":row["description"],"definition":row["definition"]}
    steps,types,_=validate(definition)
    if row["digest"]!=hashlib.sha256(canonical({"name":row["name"],"description":row["description"],"steps":steps}).encode()).hexdigest():
        raise ToolBlocked("Хеш навыка изменён")
    try: inputs=json.loads(args["inputs"])
    except (ValueError,TypeError):raise ToolBlocked("Входы навыка должны быть JSON объектом") from None
    if not isinstance(inputs,dict) or set(inputs)!=types.keys() or any(not f.validate(inputs[k]) for k,f in types.items()):
        raise ToolBlocked("Входы навыка не соответствуют утверждённым типам")
    out=[];complete=True
    for i,op in enumerate(steps,1):
        try:
            actual={k:inputs[v["input"]] if isinstance(v,dict) else v for k,v in op["args"].items()}
            answer=domain.invoke(op["tool"],actual,step)
            if answer["state"]!="done":raise ToolBlocked("Операция чтения не завершена")
            out.append({"step":i,"tool":op["tool"],"data":answer["data"]})
        except Exception as exc:
            complete=False;out.append({"step":i,"tool":op["tool"],"error":type(exc).__name__})
    return result({"skill_id":row["id"],"version":row["version"],"complete":complete,"items":out})
