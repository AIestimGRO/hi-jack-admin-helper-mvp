"""Physical inventory observations, not corrections to accounting.

One append-only observation ledger in the OPS DB. Original employee message,
catalog IDs, store, units and approval retained. A snapshot delta is only a
conditional accounting-based estimate; no purchase authority is granted here.
"""
from __future__ import annotations

import json
import hashlib
import re
from contextlib import closing
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from .stock_policy import norm, catalog_config, controlled
from .iiko_discrepancies import _parallel_name, _products, _quantity, candidate_pairs, audit_discrepancies
from .iiko_analytics import latest, open_readonly
from .iiko import MSK

Q=r"\d{1,7}(?:[.,]\d{1,3})?"
# Both natural-language phrasings map to the same typed record.
ENTRY=re.compile(
    rf"(?P<name>[^0-9\n|;]{{1,100}}?)\s+фактическ(?:ое|ий)\s+(?:количество|остаток)\s*[:=]?\s*"
    rf"(?P<actual>{Q})\s*(?:шт\.?\s*)?в\s+системе\s*[:=]?\s*(?P<system>-?{Q})\s*(?:шт\.?\s*)?"
    rf"(?:(?:количество\s+)?продано(?:\s+позиций)?|количество\s+продан{{1,2}}ых\s+позиций)\s*"
    rf"[«\"“]?\s*бш\s*[»\"”]?\s*[:=]?\s*(?P<sold>{Q})\s*(?:шт\.?)?",re.I)
FORMAT=re.compile(rf"(?P<name>[^|\n]{{1,100}})\|\s*(?P<actual>{Q})\s*\|\s*(?P<system>-?{Q})\s*\|\s*(?P<sold>{Q})")
MAX_ROWS=24

def pack(v):
    return json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(",",":"))

def report_fingerprint(row):
    """Bind an approval to the complete immutable source and current report state."""
    keys=("id","organization_id","item_id","actor","source_chat","raw_text","observed_at",
          "catalog_at","stock_at","rows_json","status","reason")
    return hashlib.sha256(pack({key:row[key] for key in keys}).encode()).hexdigest()

def looks_like_count(text):
    return bool(re.search(r"фактическ\w*\s+(?:количество|остаток)",text,re.I) and re.search(r"\d",text) or ("|" in text and all(FORMAT.fullmatch(line.strip()) for line in text.splitlines() if line.strip())))

def parse_count(text):
    """Consume every character; never silently accept a partial report."""
    if not isinstance(text,str) or not text.strip() or len(text)>4000:raise ValueError("Нужен текст отчёта до 4000 символов.")
    # Allow a compact machine-readable format when a conversational name
    # contains digits or a report could not be resolved.
    t=text.strip()
    rows=[]
    if "|" in t:
        matches=[FORMAT.fullmatch(line.strip()) for line in t.splitlines() if line.strip()]
        if any(m is None for m in matches):raise ValueError("Формат: название или ID | факт | в системе | продано БШ (по строке на товар).")
    else:
        matches=[];pos=0
        while pos<len(t):
            while pos<len(t) and t[pos] in " \r\n\t;,.":pos+=1
            if pos==len(t):break
            m=ENTRY.match(t,pos)
            if not m:raise ValueError("Не все строки удалось разобрать. Используй формат «название или ID | факт | в системе | продано БШ».")
            matches.append(m);pos=m.end()
    for m in matches:
        name=m["name"].strip(" \r\n\t.,;:—-")
        if not name or len(name)>100:raise ValueError("Не указано название товара.")
        nums={k:Decimal(m[k].replace(",",".")) for k in ("actual","system","sold")}
        rows.append({"name":name,**{k:str(v) for k,v in nums.items()}})
    if not 1<=len(rows)<=MAX_ROWS:raise ValueError("От 1 до 24 товаров в одном отчёте.")
    if len({norm(r["name"]) for r in rows})!=len(rows):raise ValueError("Повторяющиеся названия; уточни строки.")
    return rows

def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS physical_inventory_reports(
        id INTEGER PRIMARY KEY, organization_id TEXT NOT NULL, item_id INTEGER NOT NULL,
        actor INTEGER NOT NULL, source_chat INTEGER NOT NULL, raw_text TEXT NOT NULL,
        observed_at TEXT NOT NULL, catalog_at TEXT, stock_at TEXT,
        rows_json TEXT NOT NULL, status TEXT NOT NULL,
        approved_by INTEGER, approved_at TEXT, reason TEXT NOT NULL DEFAULT '')""")
    db.execute("""CREATE TABLE IF NOT EXISTS physical_inventory_counts(
        report_id INTEGER NOT NULL REFERENCES physical_inventory_reports(id),
        organization_id TEXT NOT NULL, store_id TEXT NOT NULL, product_id TEXT NOT NULL,
        unit_id TEXT NOT NULL, actual TEXT NOT NULL, system_reported TEXT NOT NULL,
        bsh_sold TEXT NOT NULL, alias_ids TEXT NOT NULL, anchor_json TEXT,
        PRIMARY KEY(report_id,store_id,product_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS physical_inventory_recovery(
        id INTEGER PRIMARY KEY AUTOINCREMENT, report_id INTEGER NOT NULL,
        actor INTEGER NOT NULL, previous_rows TEXT NOT NULL, previous_reason TEXT NOT NULL,
        new_rows TEXT NOT NULL, new_reason TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    db.execute("CREATE INDEX IF NOT EXISTS physical_inventory_lookup ON physical_inventory_counts(organization_id,store_id,product_id,report_id)")

def balances(catalog,stock,org,config):
    products=_products(catalog.get("products",[]))
    stores={s["id"]:s.get("name") or s["id"] for s in catalog.get("stores",[]) if s.get("id") and not s.get("deleted")}
    pairs=config.get("approved_pairs",{})
    standalone=config.get("standalone_ids",[])
    audit_discrepancies(catalog.get("products",[]),catalog.get("stores",[]),stock.get("stock",[]),pairs,org,standalone_ids=standalone)
    b={(r["storeId"],r["productId"]):_quantity(r["quantity"]) for r in stock.get("stock",[]) if r.get("storeId") in stores}
    return products,stores,b

def bind_rows(rows,catalog,stock,org,config,stock_at,observed_at):
    config=catalog_config(catalog.get("products",[]),config)
    products,stores,b=balances(catalog,stock,org,config)
    pairs=config.get("approved_pairs",{})
    suggested=candidate_pairs(catalog.get("products",[]),standalone_ids=config.get("standalone_ids",[]))
    mains={k:p for k,p in products.items() if controlled(p,config) and k not in pairs and _parallel_name(p.get("name")) is None and p.get("amountUnitId")}
    names=config.get("inventory_name_aliases",{})
    if not isinstance(names,dict) or any(
        not isinstance(k,str) or not k or k!=norm(k) or len(k)>100
        or not isinstance(v,str) or not v for k,v in names.items()
    ):
        raise ValueError("Некорректный справочник утверждённых названий пересчёта.")
    seen=set();resolved=[]
    for row in rows:
        wanted=norm(row["name"])
        exact=[k for k,p in mains.items() if k==row["name"] or norm(p.get("name"))==wanted]
        approved=names.get(wanted)
        if approved is not None:
            # Operator-approved wording only; never override a conflicting
            # active product or use an inactive, excluded or parallel card.
            if approved not in mains or (exact and exact!=[approved]):
                raise ValueError("Утверждённое название конфликтует с каталогом: «"+row["name"]+"».")
            ids=[approved]
        else:
            # A unique prefix is a proposal, never silently accepted identity.
            ids=exact or [k for k,p in mains.items() if norm(p.get("name")).startswith(wanted+" ")]
        if len(ids)!=1:raise ValueError("Неоднозначная позиция «"+row["name"]+"». Укажи точный ID из /stock_catalog.")
        pid=ids[0];p=mains[pid]
        aliases=sorted(k for k,v in pairs.items() if v==pid and controlled(products.get(k),config))
        candidate_aliases=sorted(c["parallel_id"] for c in suggested if c["candidate_ids"]==[pid] and c["parallel_id"] not in pairs and c["parallel_id"] not in config.get("standalone_ids",[]) and controlled(products.get(c["parallel_id"]),config))
        # Never choose a store based on a product-name guess alone.
        possible=[sid for sid in stores if (sid,pid) in b]
        equal=[sid for sid in possible if b[sid,pid]==Decimal(row["system"])]
        choices=equal or possible
        if len(choices)!=1:raise ValueError("Не удалось однозначно определить склад для «"+row["name"]+"». Нужна сверка каталога и остатков.")
        sid=choices[0]
        if (sid,pid) in seen:raise ValueError("Две строки относятся к одному товару и складу.")
        seen.add((sid,pid))
        known=set(aliases)|set(candidate_aliases)
        # Exact aliases not approved yet are visible but never used for an
        # accounting-based projection. Sold BSH is NOT a balance.
        anchor=None
        try:
            t=datetime.fromisoformat(stock_at);o=datetime.fromisoformat(observed_at)
            if t.tzinfo and o.tzinfo and timedelta(0)<=o-t<=timedelta(minutes=15) and aliases and not candidate_aliases and all((sid,k) in b for k in [pid,*aliases]) and b[sid,pid]==Decimal(row["system"]):
                # Even here it is a candidate anchor, not proof of movement.
                anchor={"stock_at":stock_at,"quantities":{k:str(b[sid,k]) for k in [pid,*aliases]}}
        except (ValueError,TypeError):
            pass
        expected=Decimal(row["system"])-Decimal(row["sold"])
        resolved.append({**row,"product_id":pid,"catalog_name":p.get("name",""),"store_id":sid,"store_name":stores[sid],
            "unit_id":p["amountUnitId"],"confirmed_alias_ids":aliases,"candidate_alias_ids":candidate_aliases,
            "alias_names":[products[k].get("name",k) for k in sorted(known)],
            "system_minus_sold":str(expected),"difference":str(Decimal(row["actual"])-expected),
            "identity":"exact" if exact else ("approved_name" if approved else "prefix_candidate"),"anchor":anchor})
    return resolved

def extracted_count(text,extraction):
    """Validate an extraction proposal against literal, non-overlapping source
    spans. No generated SKU IDs, invented values, partial reports or approval.
    This checks evidence coverage, not the semantic correctness of a model."""
    from collections import Counter
    if not isinstance(extraction,dict) or extraction.get("complete") is not True:
        raise ValueError("Не все количества однозначны; нужен уточнённый пересчёт.")
    rows=extraction.get("rows")
    if not isinstance(rows,list) or not 1<=len(rows)<=MAX_ROWS:
        raise ValueError("Не удалось получить полный пересчёт.")
    pos=0;out=[]
    separator=r"[\s.,;:—–|]*"
    numeric=re.compile(r"(?<!\d)-?\d+(?:[.,]\d+)?")
    for row in rows:
        if not isinstance(row,dict) or set(row)!={"name","actual","system","sold","source"}:
            raise ValueError("Некорректная структура разбора.")
        name,source=row["name"],row["source"]
        if not isinstance(name,str) or not 1<=len(name)<=100 or not isinstance(source,str) or not source or name not in source:
            raise ValueError("Название не подтверждено исходным текстом.")
        start=text.find(source,pos)
        if start<0 or not re.fullmatch(separator,text[pos:start]):
            raise ValueError("Не все части исходного отчёта учтены.")
        pos=start+len(source)
        values={}
        for key in ("actual","system","sold"):
            value=row[key]
            if not isinstance(value,str) or not re.fullmatch(("-?" if key=="system" else "")+Q,value):
                raise ValueError("Количество отсутствует или некорректно.")
            values[key]=str(Decimal(value.replace(",",".")))
        numbers=Counter(Decimal(x.replace(",",".")) for x in numeric.findall(source.replace(name,"",1)))
        if numbers!=Counter(Decimal(v) for v in values.values()):
            raise ValueError("Числа модели не совпали с исходными данными.")
        out.append({"name":name,**values,"extraction":"model_proposal","source_evidence":source})
    if not re.fullmatch(separator,text[pos:]) or len({norm(r["name"]) for r in out})!=len(out):
        raise ValueError("Часть отчёта не учтена или позиции повторяются.")
    return out

def parse_with_fallback(text,extractor=None):
    try:return parse_count(text)
    except ValueError:
        if not callable(extractor) or not isinstance(text,str) or not 1<=len(text)<=4000:raise
        from .api_budget import BudgetExceeded,denial_text
        try:return extracted_count(text,extractor(text))
        except BudgetExceeded as exc:
            raise ValueError(denial_text(exc.reason)+" Исходный пересчёт сохранён; можно восстановить его позже.") from None
        except ValueError:raise
        except Exception:
            raise ValueError("Смысловой разбор недоступен. Исходный отчёт сохранён.") from None

def resolve_count(text,catalog,stock,org,config,stock_at,observed_at,*,parsed=None,extractor=None):
    """Keep the original numeric evidence even when a SKU cannot be bound."""
    rows=parse_with_fallback(text,extractor) if parsed is None else parsed
    resolved=[]
    seen=set()
    for r in rows:
        try:
            bound=bind_rows([r],catalog,stock,org,config,stock_at,observed_at)[0]
            key=(bound["store_id"],bound["product_id"])
            if key in seen:raise ValueError("Повторная привязка товара и склада")
            seen.add(key)
            resolved.append(bound)
        except ValueError as exc:
            resolved.append({**r,"binding_error":str(exc)[:240]})
    failed=[r["name"] for r in resolved if "binding_error" in r]
    return resolved,("Нужно уточнить карточки iiko: "+", ".join(failed) if failed else "")

def render_rows(rows):
    return "\n".join(f"{r.get('catalog_name',r['name'])}"+(f" · {r['store_name']}" if r.get("store_name") else "")+
        f": факт {r['actual']}; система {r['system']}; продано БШ {r['sold']}"+
        (f"; отклонение от «система − продано БШ» {r['difference']}" if "difference" in r else "")+
        ("; БШ: "+", ".join(r["alias_names"]) if r.get("alias_names") else "")+
        (" (связь БШ требует отдельного подтверждения)" if r.get("candidate_alias_ids") else "")+
        (f"; SKU {r['product_id']}; ед. ID {r['unit_id']}" if r.get("product_id") else "")+
        ("; подбор по началу названия — проверь точную карточку" if r.get("identity")=="prefix_candidate" else "")+
        ("; утверждённое название: «"+r["name"]+"»" if r.get("identity")=="approved_name" else "")+
        ("; "+r["binding_error"] if r.get("binding_error") else "")+
        ("; смысловой разбор, проверь соответствие исходному тексту «"+r["source_evidence"]+"»" if r.get("extraction")=="model_proposal" else "")
        for r in rows)

def project(row,catalog,stock,org,config,stock_at):
    """Compute snapshot delta only for a reviewed, time-bounded anchor."""
    anchor=json.loads(row["anchor_json"]) if row["anchor_json"] else None
    if not anchor:return None,"нет согласованного снимка рядом с пересчётом"
    config=catalog_config(catalog.get("products",[]),config)
    products,stores,b=balances(catalog,stock,org,config)
    pid,sid=row["product_id"],row["store_id"]
    aliases=sorted(k for k,v in config.get("approved_pairs",{}).items() if v==pid)
    current=[pid,*aliases]
    if aliases!=json.loads(row["alias_ids"]) or set(current)!=set(anchor["quantities"]):
        return None,"состав связи SKU изменился"
    if sid not in stores or any(not controlled(products.get(k),config) or products[k].get("amountUnitId")!=row["unit_id"] or (sid,k) not in b for k in current):
        return None,"нет сопоставимого снимка"
    if not stock_at or datetime.fromisoformat(stock_at)<datetime.fromisoformat(anchor["stock_at"]):
        return None,"снимок старше точки отсчёта"
    value=Decimal(row["actual"])+sum((b[sid,k]-Decimal(anchor["quantities"][k]) for k in current),Decimal(0))
    if value<0:return None,"отрицательный расчётный ориентир; нужна сверка"
    return value,"по разнице учётных снимков; движения и документы не сверены"

class InventoryLedger:
    def __init__(self,settings,store,iiko):
        self.s,self.store,self.iiko=settings,store,iiko
        self.db=store.conn
        self.extractor=None
        schema(self.db)

    def inputs(self):
        if not self.iiko.enabled:raise ValueError("iiko отключена")
        with closing(open_readonly(self.iiko.path)) as db:
            catalog,cat_at,_=latest(db,self.iiko.org,"catalog")
            stock,at,_=latest(db,self.iiko.org,"stock")
        if not cat_at or not at:raise ValueError("нет снимков каталога и остатков")
        return catalog,stock,cat_at,at,self.iiko.audit_config()

    def capture(self,row,sender,text,update,chat,*,observed_at=None,recovered=False):
        if not isinstance(text,str) or not looks_like_count(text) or not self.iiko.enabled:return
        # StaffDesk has already authenticated assignment and source reply.
        if row["status"] not in (("approved","done") if recovered else ("approved",)) or row["user_id"]!=sender:return
        source=str(row["summary"] or "")+" "+str(row["source_text"] or "")
        if not re.search(r"остатк|инвентаризац|пересчит|фактическ",source,re.I):return
        if self.db.execute("SELECT 1 FROM physical_inventory_reports WHERE id=?",(update,)).fetchone():return
        observed=observed_at or datetime.now(timezone.utc).isoformat()
        cat_at=at=None;parsed=[];reason=""
        try:
            parsed=parse_with_fallback(text,self.extractor)
            catalog,stock,cat_at,at,config=self.inputs()
            parsed,reason=resolve_count(text,catalog,stock,self.iiko.org,config,at,observed,parsed=parsed)
            status="unresolved" if reason else "pending"
        except (ValueError,KeyError,TypeError,OSError) as exc:
            status="unresolved";reason=str(exc)[:240] if isinstance(exc,ValueError) else "нет подтверждённых исходных данных"
        except Exception:
            status="unresolved";reason="источник временно недоступен"
        self.db.execute("""INSERT INTO physical_inventory_reports(id,organization_id,item_id,actor,source_chat,raw_text,observed_at,catalog_at,stock_at,rows_json,status,reason)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",(update,self.iiko.org,row["id"],sender,chat,text[:4000],observed,cat_at,at,pack(parsed),status,reason))
        preview=(f"JACK • Фактический пересчёт #{update} (задача #{row['id']})\n"
                 +render_rows(parsed)+"\n"+(f"Проверь товар, склад, единицу и количество. /inventory_confirm {update} — сохранить факт; /inventory_cancel {update} — отклонить. "
                 "Это отчёт сотрудника, не исправление iiko. Ориентир по движениям возможен только при согласованном близком снимке." if status=="pending"
                 else "Отчёт сохранён, но не введён в складской реестр. "+reason+"\nНужен уточнённый отчёт с точным ID: название или ID | факт | в системе | продано БШ."))
        # A long review may not be silently truncated by Telegram outbox.
        # Fail closed for oversized approval previews; keep raw source and
        # typed rows, ask the employee to split the report.
        if len(preview)>3700 and status=="pending":
            status="unresolved";reason="Слишком много данных для одной проверяемой карточки; раздели пересчёт."
            self.db.execute("UPDATE physical_inventory_reports SET status=?,reason=? WHERE id=?",(status,reason,update))
            preview=f"Пересчёт #{update} (задача #{row['id']}) сохранён, но не введён в реестр: "+reason
        self.store.queue(f"inventory:review:{update}",self.s.owner_user_id,preview)
        if not recovered and chat!=self.s.owner_user_id:
            from html import escape
            # Existing authenticated STAFF outbox handles employee private chats.
            self.store.queue(f"r14:prompt:inventory:{update}",chat,"Пересчёт принят и сохранён. "+("Передан руководителю на сверку." if status=="pending" else "Нужны уточнения по идентификации/формату. "+escape(reason)))
        return status

    def pending_reports(self,report_id=None,limit=5):
        """Structured, privacy-minimized view of owner-reviewable physical counts."""
        limit=max(1,min(10,int(limit or 5)))
        query="SELECT * FROM physical_inventory_reports WHERE organization_id=? AND status IN ('pending','unresolved')"
        params=[self.iiko.org]
        if report_id is not None:
            query+=" AND id=?"
            params.append(report_id)
            limit=1
        query+=" ORDER BY id DESC LIMIT ?"
        params.append(limit+1)
        rows=self.db.execute(query,params).fetchall()
        truncated=len(rows)>limit
        items=[]
        for row in rows[:limit]:
            try:
                positions=json.loads(row["rows_json"])
                if not isinstance(positions,list):positions=[]
                safe_keys={"name","catalog_name","store_name","actual","system","sold","difference",
                           "alias_names","candidate_alias_ids","product_id","unit_id","identity","binding_error"}
                safe_positions=[{k:v for k,v in position.items() if k in safe_keys}
                                for position in positions if isinstance(position,dict)]
                rendered=render_rows(safe_positions)[:3000]
            except (ValueError,TypeError,KeyError):
                positions=[];rendered="Исходные строки не удалось прочитать; подтверждение запрещено."
            items.append({"report_id":row["id"],"task_id":row["item_id"],"status":row["status"],
                "observed_at":row["observed_at"],"catalog_at":row["catalog_at"],"stock_at":row["stock_at"],
                "positions_count":len(positions),"positions":rendered,"reason":row["reason"],
                "fingerprint":report_fingerprint(row),"iiko_changed":False})
        return {"items":items,"truncated":truncated,"iiko_changed":False}

    def owner_command(self,text,actor):
        cmd,_,tail=text.strip().partition(" ")
        if cmd not in {"/inventory","/inventory_confirm","/inventory_cancel","/inventory_pending","/inventory_recover"}:return None
        if actor!=self.s.owner_user_id:return "Доступно только владельцу."
        if cmd=="/inventory_pending":
            rows=self.db.execute("SELECT id,item_id,status,reason,rows_json FROM physical_inventory_reports WHERE organization_id=? AND status IN ('pending','unresolved') ORDER BY id DESC LIMIT 10",(self.iiko.org,)).fetchall()
            return ("Пересчёты на сверке:\n"+"\n\n".join(f"#{r['id']} · задача #{r['item_id']} · {r['status']}\n"+render_rows(json.loads(r["rows_json"]))+"\n"+r["reason"] for r in rows) if rows else "Нет пересчётов на сверке.")[:3700]
        if cmd=="/inventory":
            return self.status(tail.strip())
        if cmd=="/inventory_recover":
            return self.recover(tail.strip(),actor=actor)
        if not tail.strip().isdigit() or len(tail.strip())>18:return "Укажи ID пересчёта."
        n=int(tail)
        row=self.db.execute("SELECT * FROM physical_inventory_reports WHERE id=? AND organization_id=? AND status IN ('pending','unresolved')",(n,self.iiko.org)).fetchone()
        if not row:return "Пересчёт не найден или уже обработан."
        if cmd=="/inventory_cancel":
            self.db.execute("UPDATE physical_inventory_reports SET status='cancelled',approved_by=?,approved_at=CURRENT_TIMESTAMP WHERE id=?",(actor,n))
            return "Пересчёт отклонён. Исходный отчёт сохранён."
        if row["status"]!="pending":return "Нет однозначной привязки товаров. Нужен уточнённый отчёт."
        if datetime.now(timezone.utc)-datetime.fromisoformat(row["observed_at"])>timedelta(days=1):
            return "Пересчёт старше суток. Нужен новый актуальный пересчёт."
        original=json.loads(row["rows_json"])
        try:
            catalog,stock,cat_at,at,config=self.inputs()
            fresh=bind_rows(original,catalog,stock,self.iiko.org,config,at,row["observed_at"])
            keys=("product_id","store_id","unit_id","catalog_name","confirmed_alias_ids","candidate_alias_ids")
            if len(fresh)!=len(original) or any(any(a[k]!=b[k] for k in keys) for a,b in zip(original,fresh)):
                return "Номенклатура или склад изменились. Старое согласование не применено."
        except Exception:
            return "Не удалось повторно проверить идентификаторы; ничего не записано."
        # Keep the original timestamped anchor, never substitute newer stock.
        for r in original:
            self.db.execute("""INSERT INTO physical_inventory_counts VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (n,self.iiko.org,r["store_id"],r["product_id"],r["unit_id"],r["actual"],r["system"],r["sold"],
                 pack(r["confirmed_alias_ids"]),pack(r["anchor"]) if r["anchor"] else None))
        self.db.execute("UPDATE physical_inventory_reports SET status='approved',approved_by=?,approved_at=CURRENT_TIMESTAMP WHERE id=? AND status='pending'",(actor,n))
        return f"Пересчёт #{n} принят: {len(original)} позиций. История сохранена. iiko не изменена. /inventory — актуальные наблюдения."

    def recover(self,tail,*,actor=None):
        # Recover an existing exact task comment; never replay Telegram or
        # fabricate an observation timestamp from the recovery time.
        if not tail.isdecimal() or len(tail)>9:return "Формат: /inventory_recover НОМЕР_ЗАДАЧИ"
        from .staff_v14 import task_groups
        item_id=int(tail)
        row=self.db.execute("SELECT w.*,m.user_id FROM work_items w JOIN r14_tasks m ON m.item_id=w.id WHERE w.id=?",(item_id,)).fetchone()
        c=self.db.execute("SELECT * FROM r14_task_comments WHERE item_id=?",(item_id,)).fetchone()
        if not row or not c or row["source_chat_id"] not in task_groups(self.s) or c["sender"]!=row["user_id"] or not looks_like_count(c["body"]):
            return "В последнем сохранённом комментарии нет подходящего отчёта назначенного исполнителя. Нужен исходный пересчёт."
        existing=self.db.execute("SELECT * FROM physical_inventory_reports WHERE id=? AND organization_id=?",(c["update_id"],self.iiko.org)).fetchone()
        if existing:
            if existing["status"]!="unresolved":
                return "Этот пересчёт уже сохранён. /inventory_pending или /inventory."
            if existing["actor"]!=row["user_id"] or existing["item_id"]!=item_id or existing["raw_text"]!=c["body"]:
                return "Исходные данные пересчёта отличаются; запись не изменена."
            # Reprocess the archived source, never fabricate a new count.
            try:
                catalog,stock,cat_at,at,config=self.inputs()
                parsed,reason=resolve_count(existing["raw_text"],catalog,stock,self.iiko.org,config,at,existing["observed_at"],extractor=self.extractor)
            except (ValueError,TypeError,KeyError,OSError) as exc:
                return "Повторный разбор не завершён: "+(str(exc)[:240] if isinstance(exc,ValueError) else "нет подтверждённого источника")
            preview=render_rows(parsed)
            if len(preview)>3000:reason="Карточка слишком велика для полного согласования."
            status="unresolved" if reason else "pending"
            self.db.execute("INSERT INTO physical_inventory_recovery(report_id,actor,previous_rows,previous_reason,new_rows,new_reason) VALUES(?,?,?,?,?,?)",
                (existing["id"],actor or self.s.owner_user_id,existing["rows_json"],existing["reason"],pack(parsed),reason))
            self.db.execute("UPDATE physical_inventory_reports SET rows_json=?,reason=?,status=?,catalog_at=?,stock_at=? WHERE id=? AND status='unresolved'",
                (pack(parsed),reason,status,cat_at,at,existing["id"]))
            suffix=("Уточни только спорные позиции. Исходный пересчёт сохранён." if reason else f"Проверь SKU, склад, единицы и количества. /inventory_confirm {existing['id']} — сохранить факт.")
            return f"Пересчёт #{existing['id']} — повторный разбор исходного сообщения.\n"+preview[:3000]+"\n"+reason+"\n"+suffix
        history=self.db.execute("SELECT created_at FROM task_history WHERE item_id=? AND actor_user_id=? AND action IN ('r14_comment','r14_progress') AND detail=? ORDER BY id DESC",(item_id,c["sender"],c["body"])).fetchall()
        if len(history)!=1:return "Не удалось однозначно определить время исходного отчёта."
        observed=datetime.fromisoformat(history[0][0]).replace(tzinfo=timezone.utc).isoformat()
        status=self.capture(row,c["sender"],c["body"],c["update_id"],row["source_chat_id"],observed_at=observed,recovered=True)
        return ("Исторический пересчёт сохранён с исходным временем; проверь карточку руководителя." if status else "Подходящего пересчёта нет.")
    def latest_counts(self):
        return [dict(row) for row in self.db.execute("""SELECT c.*,r.observed_at,r.actor FROM physical_inventory_counts c JOIN physical_inventory_reports r ON r.id=c.report_id
          WHERE c.organization_id=? AND r.status='approved' AND NOT EXISTS (
            SELECT 1 FROM physical_inventory_counts x JOIN physical_inventory_reports y ON y.id=x.report_id
            WHERE x.organization_id=c.organization_id AND x.store_id=c.store_id AND x.product_id=c.product_id AND y.status='approved'
            AND (y.observed_at>r.observed_at OR (y.observed_at=r.observed_at AND y.id>r.id)))
          ORDER BY r.observed_at DESC,c.product_id""",(self.iiko.org,))]
    def status(self,query=""):
        rows=self.latest_counts()
        if not rows:return "Нет утверждённых фактических пересчётов. /inventory_pending — на сверке."
        try:catalog,stock,cat_at,at,config=self.inputs()
        except Exception:catalog={};stock={};at=None;config={}
        names={p["productId"]:p.get("name",p["productId"]) for p in catalog.get("products",[])}
        stores={s["id"]:s.get("name",s["id"]) for s in catalog.get("stores",[])}
        lines=["Фактические остатки — последнее утверждённое наблюдение по SKU и складу, не текущий физический остаток."]
        for r in rows:
            name=names.get(r["product_id"],r["product_id"])
            if query and norm(query) not in norm(name) and query!=r["product_id"]:continue
            try:value,why=project(r,catalog,stock,self.iiko.org,config,at)
            except Exception:value,why=None,"снимки недоступны"
            lines.append(f"{name} · {stores.get(r['store_id'],r['store_id'])}: факт {r['actual']} на {datetime.fromisoformat(r['observed_at']).astimezone(MSK):%d.%m %H:%M} МСК (время сообщения); ориентир {value if value is not None else 'н/д'} ({why}).")
        if len(lines)==1:lines.append("Нет совпадений.")
        lines.append("Ориентир не является основанием для автоматической закупки. Нужна сверка движения и актуальности.")
        result="\n".join(lines)
        return result if len(result)<=3700 else result[:3500]+"\nСписок сокращён; уточни /inventory НАЗВАНИЕ."
