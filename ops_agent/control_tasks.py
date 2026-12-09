"""Owner-facing task review on existing work_items / StaffDesk.

No new task on approval, no forged Telegram updates. The authenticated owner
makes an explicit decision against a current, fingerprinted source record.
"""
import hashlib
import json
from .operational_context import is_test_source
from .staff_v14 import compact, task_groups

def task_card(control,row):
    desk=control.tools.domain().staff_v14
    db=control.db
    n=row["id"]
    native=desk.task(n)
    details=db.execute("SELECT assignee,due_at_utc,reported_at,report FROM task_details WHERE item_id=?",(n,)).fetchone()
    proposal=db.execute("""SELECT p.outgoing_id,o.target_chat_id,o.sent_message_id FROM task_proposals p
        JOIN outgoing o ON o.id=p.outgoing_id WHERE p.item_id=?""",(n,)).fetchone()
    eligible=desk.eligible(row)
    if row["status"]=="approved":bucket="active"
    elif row["source_type"]=="iiko":bucket="signals"
    elif eligible and (proposal or row["source_type"]=="r14"):bucket="proposals"
    else:bucket="review"
    source,author=desk.origin(row)
    # A proposal from a real staff context or explicit private creation can be
    # turned into a task. Old strategic/dealer observations and system alerts
    # may be dismissed, never silently transferred into STAFF.
    can_start=(row["status"]=="pending" and eligible and desk.active() and compact()
               and control.s.management_enabled and control.s.sending_enabled
               and (source in task_groups(control.s) or row["source_type"]=="r14" and source in {control.s.owner_user_id,*control.s.task_approver_user_ids}))
    options=[{"value":"u:"+str(uid),"label":desk.name(uid)} for uid in desk.team().values()] if can_start else []
    if can_start:options += [{"value":"shift","label":"Кто на смене"},{"value":"claimshift","label":"Вся смена (взять в работу)"}]
    evidence={"id":n,"status":row["status"],"summary":row["summary"],"source_text":row["source_text"],
              "source_type":row["source_type"],"source_chat_id":row["source_chat_id"],"source_message_id":row["source_message_id"],
              "native":dict(native) if native else None,"details":dict(details) if details else None,
              "proposal":dict(proposal) if proposal else None,"source":source,"author":author,
              "options":options}
    binding=hashlib.sha256(json.dumps(evidence,sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()
    card={"id":str(n),"summary":row["summary"],"title":row["summary"],"status":row["status"],"bucket":bucket,
          "source_type":row["source_type"],"source_text":row["source_text"][:3500],"created_at":row["created_at"],
          "assignee":details["assignee"] if details else None,"due_at_utc":details["due_at_utc"] if details else None,
          "report":details["report"] if details else None,"operational_status":desk.status(native) if native else None,
          "kind":"Предложение" if bucket=="proposals" else "Сигнал iiko" if bucket=="signals" else "Неразобранная запись" if bucket=="review" else "Задача",
          "section":"tasks","binding":binding,"options":options,"can_start":can_start,
          "can_dismiss":row["status"]=="pending" and control.s.management_enabled and control.s.sending_enabled}
    if native and row["status"]=="approved":
        card["attention"]=("Отчет сотрудника" if native["reported_at"] else "Запрос переноса срока" if native["request_due"] else "Проблема по задаче" if native["issue"] else None)
    return card

def list_tasks(control):
    rows=control.db.execute("SELECT * FROM work_items WHERE status IN ('pending','approved') ORDER BY id DESC").fetchall()
    return [task_card(control,r) for r in rows if not is_test_source(r["source_text"])]

def decide_task(control,payload):
    from .control_app import Rejected,number_id
    desk=control.tools.domain().staff_v14 # initialize outside transaction
    n=number_id(payload.get("id"));action=payload.get("action");binding=payload.get("binding")
    if not isinstance(action,str) or not isinstance(binding,str):
        raise Rejected(400,"Некорректное решение.")
    if not control.s.management_enabled or not control.s.sending_enabled:
        raise Rejected(503,"Управление задачами отключено.")
    actor=control.s.owner_user_id
    with control.db:
        control.db.execute("BEGIN IMMEDIATE")
        row=control.store.get_item(n)
        if not row or row["status"]!="pending" or is_test_source(row["source_text"]):
            raise Rejected(409,"Запись уже рассмотрена или недоступна.")
        card=task_card(control,row)
        if card["binding"]!=binding:
            raise Rejected(409,"Карточка изменилась. Обнови список.")
        allowed={o["value"] for o in card["options"]}
        if action!="dismiss" and (not card["can_start"] or action not in allowed):
            raise Rejected(409,"Для этой записи нельзя назначить исполнителя.")
        proposal=control.db.execute("""SELECT p.outgoing_id,o.target_chat_id FROM task_proposals p
            JOIN outgoing o ON o.id=p.outgoing_id WHERE p.item_id=?""",(n,)).fetchone()
        source,_=desk.origin(row)
        status="rejected" if action=="dismiss" else "approved"
        if not control.store.review(n,"pending",status,actor):
            raise Rejected(409,"Запись уже рассмотрена.")
        if status=="approved":
            if action in ("shift","claimshift"):desk.assign_shift(n,actor,"auto" if action=="shift" else "claim")
            else:desk.assign(n,int(action[2:]),actor)
            desk.sync()
        desk.manager._history(n,"control_owner_"+status,actor,"JACK CONTROL")
        if proposal and source in task_groups(control.s) and proposal["target_chat_id"]==source and desk.active():
            if desk.task(n) is None:desk.assign(n,None,actor,False)
            desk.adopt_proposal(n,source,proposal["outgoing_id"])
        elif status=="approved":
            native=desk.task(n)
            if source in task_groups(control.s):
                txt,markup=desk.card(native)
                desk.render("card",source,n,txt,markup)
            else:
                txt,markup=desk.card(native,True)
                desk.queue("control-approved:"+str(n),actor,txt,markup,raw=True)
        return {"id":str(n),"status":status,"assignee":desk.task(n)["assignee"] if desk.task(n) else None}
