"""R2.2 regression: policy views only, confirmed tournament days, real shift recipients."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from ops_agent.ai import RuleAnalyzer
from ops_agent.bot import deliver_pending
from ops_agent.core import OperationsAgent, Settings, Store
from ops_agent.iiko_analytics import stock_issues, discrepancy_text
from ops_agent.iiko_scheduler import prepare
from ops_agent.iiko_storage import InventoryStore
from ops_agent.manager import MSK

OWNER=101
ARTEM=201
ILYA=202
STAFF=-1001
ALL=-1002
EXPRESS=-1003
ORG="test-org"


def day():
    return datetime.now(MSK).date()


def at(hour,minute=0):
    return datetime.combine(day(),datetime.min.time(),MSK).replace(hour=hour,minute=minute)


def msg(update,user,chat,text="",**extra):
    return {"update_id":update,"message":{"message_id":update,
        "chat":{"id":chat,"type":"private" if user==chat else "supergroup"},
        "from":{"id":user,"is_bot":False},"text":text,**extra}}


def callback(update,user,chat,mid,data):
    return {"update_id":update,"callback_query":{"data":data,
        "from":{"id":user,"is_bot":False},"message":{"chat":{"id":chat,"type":"supergroup"},"message_id":mid}}}


class API:
    def __init__(self):
        self.calls=[]
        self.n=1000
    def call(self,method,payload):
        self.calls.append((method,payload))
        self.n+=1
        return {"message_id":payload.get("message_id",self.n)}


def drain(s,store,api):
    for _ in range(10):
        if not store.pending_outgoing():
            return
        deliver_pending(api,s,store)
    assert not store.pending_outgoing()


def product(pid,name,group,minimum=5):
    return {"productId":pid,"name":name,"parentGroupId":group,
            "type":"GOODS","amountUnitId":"unit","defaultMinimumStoreBalanceLevel":minimum}


CAT={"products":[product("entry","Entry","game"),product("bonus","Bonus #1","game"),
    product("water","Вода фильтрованная","water-group"),product("bottle","Вода питьевая 0.5","water-group"),
    product("milk","Молоко","food"),product("cream","Сметана","food"),
    product("lemon","Лимон","food"),product("lime","Лайм","food"),
    product("cocktail","Лимонад","food"),product("beer","Пиво","bar")],
    "stores":[{"id":"s","name":"Бар"}]}
STOCK={"stock":[{"organizationId":ORG,"storeId":"s","productId":p["productId"],
                 "quantity":-2 if p["productId"]!="bottle" else 1} for p in CAT["products"]]}


def insert_run(conn,job,data,when):
    stamp=when.astimezone(timezone.utc).isoformat()
    with conn:
        conn.execute("INSERT INTO iiko_sync_runs VALUES(?,?,?,?,?,?,?,?,?)",
            (ORG,job,stamp,"ok",1,stamp,stamp,json.dumps(data,ensure_ascii=False),None))


@pytest.fixture
def env(tmp_path,monkeypatch):
    inv=InventoryStore(tmp_path/"inventory"/"inventory.sqlite")
    prepare(inv.conn)
    insert_run(inv.conn,"catalog",CAT,at(10))
    insert_run(inv.conn,"stock",STOCK,at(10))
    monkeypatch.setenv("HJOPS_IIKO_ENABLED","true")
    monkeypatch.setenv("HJOPS_IIKO_ORGANIZATION",ORG)
    monkeypatch.setenv("HJOPS_IIKO_DATABASE",str(tmp_path/"inventory"/"inventory.sqlite"))
    monkeypatch.setenv("HJOPS_IIKO_AUDIT_CONFIG",str(tmp_path/"audit.json"))
    monkeypatch.setenv("HJOPS_IIKO_REPORT_CHAT_ID",str(EXPRESS))
    s=Settings(owner_user_id=OWNER,operations_chat_ids=frozenset({STAFF}),
        staff_chat_ids=frozenset({ALL}),strategy_chat_ids=frozenset({EXPRESS}),
        multichat_enabled=True,management_enabled=True,sending_enabled=True,
        task_suggestions_enabled=True,task_suggestion_chat_ids=frozenset({STAFF}))
    store=Store(tmp_path/"ops.sqlite")
    agent=OperationsAgent(s,store,analyzer=RuleAnalyzer())
    agent.process(msg(1,OWNER,OWNER,f"/team_setup {ARTEM} {ILYA}"))
    yield s,store,agent,inv,API()
    store.conn.close()
    inv.close()


def out(store,prefix):
    return store.conn.execute("SELECT * FROM outgoing WHERE event_key LIKE ? ORDER BY id",(prefix+"%",)).fetchall()


def reminders(store,phase):
    return out(store,f"r14:group:perish:{day().isoformat()}:{phase}:")


def schedule(agent,start="19:00"):
    assert "Подтверждён" in agent.stock_v22.owner_command(f"/tournament_day {day()} {start}",OWNER,at(10))


def attend(agent,*uids):
    for uid in uids:
        assert agent.staff_v14.mark_attendance(uid,"На месте",at(14))


def test_default_exact_policy_preserves_bottled_water_and_limonade():
    controlled={r[1] for r in stock_issues(CAT,STOCK,include_low=True)}
    assert controlled=={"bonus","bottle","cocktail","beer"}
    assert len(STOCK["stock"])==10


def test_product_override_precedes_group_except_mandatory_game_exclusion():
    config={"stock_policy":{"groups":{"game":"excluded","water-group":"excluded"},"products":{"bottle":"standard","entry":"standard"}}}
    controlled={r[1] for r in stock_issues(CAT,STOCK,include_low=True,audit_config=config)}
    # Owner's clarified business rule: gaming positions are never physical
    # inventory. Ordinary individual SKU overrides still beat group policy.
    assert controlled=={"bottle","cocktail","beer"}
    from ops_agent.stock_policy import mode
    entry=next(p for p in CAT["products"] if p["productId"]=="entry")
    assert mode(entry,config)=="excluded"


def test_group_preview_owner_confirmation_and_raw_query(env):
    s,store,a,inv,api=env
    before=inv.conn.execute("SELECT payload FROM iiko_sync_runs WHERE job='stock'").fetchone()[0]
    a.process(msg(20,OWNER,OWNER,"/stock_mode excluded group:game"))
    assert not store.conn.execute("SELECT 1 FROM r22_policy").fetchone()
    a.process(msg(21,ARTEM,STAFF,"/stock_confirm 1"))
    assert not store.conn.execute("SELECT 1 FROM r22_policy").fetchone()
    a.process(msg(22,OWNER,OWNER,"/stock_confirm 1"))
    assert store.conn.execute("SELECT mode FROM r22_policy").fetchone()[0]=="excluded"
    controlled=a.iiko.command("/iiko_stock")
    assert "Bonus #1" not in controlled and "Лимонад" in controlled
    raw=a.iiko.command("/iiko_stock_raw bonus")
    assert "Bonus #1" in raw and "исключённый" in raw
    assert inv.conn.execute("SELECT payload FROM iiko_sync_runs WHERE job='stock'").fetchone()[0]==before
    assert store.conn.execute("SELECT COUNT(*) FROM r22_policy_audit").fetchone()[0]==1
    assert "Bonus #1" not in a.iiko.command("/iiko_stock bonus")


def test_catalog_search_and_exact_name_policy(env):
    _,_,a,_,_=env
    text=a.stock_v22.owner_command("/stock_catalog лимон",OWNER)
    assert "Лимон" in text and "Лимонад" in text
    assert "Предложение" in a.stock_v22.owner_command("/stock_mode standard Лимон",OWNER)
    assert "Применено" in a.stock_v22.owner_command("/stock_confirm 1",OWNER)
    assert "Лимон" in a.iiko.command("/iiko_stock")


def test_preview_rejects_catalog_change(env):
    _,store,a,inv,_=env
    a.stock_v22.owner_command("/stock_mode excluded group:game",OWNER)
    revised={**CAT,"products":CAT["products"]+[product("new","New entry","game")]}
    insert_run(inv.conn,"catalog",revised,at(11))
    assert "Каталог изменился" in a.stock_v22.owner_command("/stock_confirm 1",OWNER)
    assert not store.conn.execute("SELECT 1 FROM r22_policy").fetchone()


def test_daily_and_automatic_alert_share_policy(env):
    _,store,a,_,_=env
    a.stock_v22.owner_command("/stock_mode excluded group:game",OWNER)
    a.stock_v22.owner_command("/stock_confirm 1",OWNER)
    a.iiko.tick(a.manager,at(13))
    row=store.conn.execute("SELECT source_text FROM work_items WHERE source_type='iiko'").fetchone()
    assert row and "Пиво" in row[0] and "Bonus #1" not in row[0] and "Молоко" not in row[0]
    daily=out(store,"iiko-report:")[0]["text"]
    assert "Отрицательные учётные остатки" not in daily
    assert "Отрицательные суммарные остатки" not in daily
    private=out(store,"iiko-negative-private:")
    assert len(private)==1 and private[0]["target_chat_id"]==OWNER
    assert "Отрицательные суммарные остатки: 2" in private[0]["text"]
    assert "Пиво — -2" in private[0]["text"] and "Лимонад — -2" in private[0]["text"]
    assert "Пиво" in private[0]["text"] and "Bonus #1" not in private[0]["text"]
    a.iiko.tick(a.manager,at(13,1))
    assert len(out(store,"iiko-negative-private:"))==1
    assert store.conn.execute("SELECT COUNT(*) FROM work_items WHERE source_type='iiko'").fetchone()[0]==1


def test_discrepancies_respect_exclusion_without_destroying_pairs():
    cat={"products":[product("main","Напиток","group"),product("alias","БШ Напиток","group")],"stores":CAT["stores"]}
    st={"stock":[{"organizationId":ORG,"storeId":"s","productId":"main","quantity":10},
                 {"organizationId":ORG,"storeId":"s","productId":"alias","quantity":-3}]}
    cfg={"approved_pairs":{"alias":"main"},"stock_policy":{"products":{"alias":"excluded"}}}
    assert discrepancy_text(cat,st,ORG,cfg)==""
    assert "расхождение" in discrepancy_text(cat,st,ORG,{"approved_pairs":{"alias":"main"}})


def test_no_tournament_no_reminders(env):
    _,store,a,_,_=env
    attend(a,ARTEM,ILYA)
    a.stock_v22.tick(at(14))
    assert not reminders(store,"open")


def test_one_confirmed_employee_is_recipient_regardless_of_role(env):
    _,store,a,_,_=env
    schedule(a)
    attend(a,ARTEM)
    a.stock_v22.tick(at(14))
    a.stock_v22.tick(at(14,1))
    rows=reminders(store,"open")
    assert len(rows)==1 and "tg://user?id=201" in rows[0]["text"]
    assert "tg://user?id=202" not in rows[0]["text"]


def test_both_confirmed_receive_shared_reminder(env):
    _,store,a,_,_=env
    schedule(a)
    attend(a,ARTEM,ILYA)
    a.stock_v22.tick(at(14))
    rows=reminders(store,"open")
    assert len(rows)==1 and all(f"tg://user?id={uid}" in rows[0]["text"] for uid in (ARTEM,ILYA))
    assert rows[0]["target_chat_id"]==STAFF


def test_late_employee_gets_reminder_only_on_arrival_and_no_duplicates(env):
    _,store,a,_,_=env
    schedule(a)
    attend(a,ILYA)
    a.staff_v14.mark_attendance(ARTEM,"Опаздываю, через 30 минут",at(14))
    a.stock_v22.tick(at(14))
    assert len(reminders(store,"open"))==1
    assert "tg://user?id=201" not in reminders(store,"open")[0]["text"]
    a.staff_v14.mark_attendance(ARTEM,"На месте",at(14,30))
    a.stock_v22.tick(at(14,30))
    a.stock_v22.tick(at(14,31))
    rows=reminders(store,"open")
    assert len(rows)==2 and "tg://user?id=201" in rows[1]["text"]
    assert "tg://user?id=202" not in rows[1]["text"]


def test_one_verified_check_closes_shared_phase(env):
    _,store,a,_,_=env
    schedule(a)
    attend(a,ARTEM)
    a.stock_v22.tick(at(14))
    m=msg(20,ARTEM,STAFF,"/perish_check open | Всё проверено")["message"]
    a.stock_v22.handle(20,m,STAFF,ARTEM,m["text"],at(14,2))
    attend(a,ILYA)
    a.stock_v22.tick(at(14,30))
    assert len(reminders(store,"open"))==1
    m=msg(21,ILYA,STAFF,"/perish_check open | тоже проверил")["message"]
    a.stock_v22.handle(21,m,STAFF,ILYA,m["text"],at(14,31))
    assert store.conn.execute("SELECT COUNT(*) FROM r22_checks").fetchone()[0]==1
    a.stock_v22.tick(at(17))
    assert len(reminders(store,"pre"))==1


def test_check_requires_confirmed_attendance(env):
    _,store,a,_,_=env
    schedule(a)
    m=msg(20,ILYA,STAFF,"/perish_check open | всё готово")["message"]
    a.stock_v22.handle(20,m,STAFF,ILYA,m["text"],at(14))
    assert not store.conn.execute("SELECT 1 FROM r22_checks").fetchone()


def test_unknown_shift_no_invented_recipient(env):
    _,store,a,_,_=env
    schedule(a)
    a.stock_v22.tick(at(14))
    a.stock_v22.tick(at(15))
    a.stock_v22.tick(at(15,1))
    assert not reminders(store,"open")
    assert len(out(store,"r14:group:perish:unknown:"))==1


def test_purchases_and_waste_log_no_iiko_writes(env):
    _,store,a,inv,_=env
    before=inv.conn.total_changes
    a.process(msg(20,ARTEM,STAFF,"/perish_buy молоко | 2 л | 240",photo=[{"file_id":"receipt"}]))
    a.process(msg(20,ARTEM,STAFF,"/perish_buy молоко | 2 л | 240"))
    a.process(msg(21,ILYA,STAFF,"/perish_waste молоко | 300 мл | испортилось"))
    a.process(msg(22,999,STAFF,"/perish_buy молоко | 2 л | 240"))
    a.process(msg(23,ARTEM,ALL,"/perish_buy молоко | 2 л | 240"))
    rows=store.conn.execute("SELECT kind,amount_rub,photo_file_id FROM r22_events ORDER BY update_id").fetchall()
    assert [tuple(r) for r in rows]==[("buy","240","receipt"),("waste",None,"")]
    assert "240 руб." in a.stock_v22.owner_command("/perish_status",OWNER)
    assert inv.conn.total_changes==before


def test_close_only_when_last_employee_leaves(env):
    _,store,a,_,_=env
    schedule(a)
    attend(a,ARTEM,ILYA)
    a.staff_v14.mark_attendance(ARTEM,"Смену закончил",at(20))
    a.stock_v22.tick(at(20))
    assert not reminders(store,"close")
    a.staff_v14.mark_attendance(ILYA,"Смену закончил",at(22))
    a.stock_v22.tick(at(22))
    assert len(reminders(store,"close"))==1


def test_cancelled_day_disables_reminders(env):
    _,store,a,_,_=env
    schedule(a)
    a.stock_v22.owner_command(f"/tournament_day cancel {day()}",OWNER,at(10))
    attend(a,ARTEM)
    a.stock_v22.tick(at(14))
    assert not reminders(store,"open")


def test_live_callback_auth_and_shared_check(env,monkeypatch):
    s,store,a,_,api=env
    # Ensure the callback's clock and fixture's date agree even if CI runs at night.
    import ops_agent.stock_v22 as mod
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return at(14,5).astimezone(tz or MSK)
    monkeypatch.setattr(mod,"datetime",Clock)
    schedule(a)
    attend(a,ARTEM,ILYA)
    a.stock_v22.tick(at(14))
    drain(s,store,api)
    mid=reminders(store,"open")[0]["sent_message_id"]
    data=f"r22:open:ok:{day()}"
    a.process(callback(20,999,STAFF,mid,data))
    a.process(callback(21,ARTEM,STAFF,mid+999,data))
    assert not store.conn.execute("SELECT 1 FROM r22_checks").fetchone()
    a.process(callback(22,ARTEM,STAFF,mid,data))
    a.process(callback(23,ILYA,STAFF,mid,data))
    assert store.conn.execute("SELECT COUNT(*) FROM r22_checks").fetchone()[0]==1


def test_after_midnight_explicit_departure_closes_previous_tournament(env):
    _,store,a,_,_=env
    schedule(a)
    attend(a,ARTEM,ILYA)
    nextday=at(23)+timedelta(hours=2)
    a.staff_v14.mark_attendance(ARTEM,"Смену закончил",nextday)
    a.stock_v22.tick(nextday)
    assert not reminders(store,"close")
    a.staff_v14.mark_attendance(ILYA,"Смену закончил",nextday+timedelta(minutes=1))
    a.stock_v22.tick(nextday+timedelta(minutes=1))
    assert len(reminders(store,"close"))==1


def test_dealer_tea_and_milk_variants_excluded_from_all_stock_alerts():
    from ops_agent.stock_policy import mode
    items=[product("tea"+str(i),name,"bar") for i,name in enumerate(
        ("Чай Дил Роман","Чай Дил Крис","Чай дил хончи","Чай дил приглашенный","Чай дил Никитосик","Чай дил. Новый"))]
    items += [product("milk35","Молоко 3,5%","food"),
              product("milk1","Молоко 2.5% 1 л","food"),
              product("tea","Чай горный","bar"),product("shake","Молочный коктейль","bar")]
    cat={"products":items,"stores":CAT["stores"]}
    st={"stock":[{"productId":p["productId"],"storeId":"s","quantity":-1} for p in items]}
    assert {row[1] for row in stock_issues(cat,st)}=={"tea","shake"}
    assert {row[1] for row in stock_issues(cat,st,include_low=True)}=={"tea","shake"}
    assert mode(items[6])=="simplified"
    assert mode(items[0])=="excluded"
    assert len(st["stock"])==10


def test_freshness_uses_real_tournament_calendar_without_manual_setup(env,monkeypatch):
    from ops_agent.jackclub import transport
    _,store,a,_,_=env
    monkeypatch.setenv("HJOPS_JACKCLUB_ENABLED","true")
    monkeypatch.setattr(transport,"clients",lambda:(object(),None))
    monkeypatch.setattr(transport,"history",lambda read:[
        {"id":129,"started_at":at(19,10),"status":"IN_QUEUE"}])
    attend(a,ARTEM)
    assert not store.conn.execute("SELECT 1 FROM r22_tournaments").fetchone()
    a.stock_v22.tick(at(14))
    assert len(reminders(store,"open"))==1
    assert "Молоко" in reminders(store,"open")[0]["text"]
    assert a.stock_v22.confirmed_start(day().isoformat())=="19:10"
    assert a.stock_v22.confirmed_start((day()-timedelta(days=1)).isoformat()) is None


def test_verified_no_tournament_omits_rating_section(env,monkeypatch):
    from ops_agent.jackclub import transport
    _,_,a,inv,_=env
    monkeypatch.setenv("HJOPS_JACKCLUB_ENABLED","true")
    monkeypatch.setattr(transport,"clients",lambda:(object(),None))
    monkeypatch.setattr(transport,"history",lambda read:[
        {"id":127,"started_at":at(19)-timedelta(days=2),"status":"INACTIVE"},
        {"id":129,"started_at":at(19,10),"status":"IN_QUEUE"}])
    text=a.iiko.daily_report(inv.conn,day(),a.iiko.audit_config())
    assert "Рейтинг" not in text
    assert "Выручка" in text
    monkeypatch.setattr(transport,"history",lambda read:[
        {"id":128,"started_at":at(19)-timedelta(days=1),"status":"INACTIVE"}])
    assert "Рейтинг" in a.iiko.daily_report(inv.conn,day(),a.iiko.audit_config())
    def unavailable(read):
        raise OSError("synthetic")
    monkeypatch.setattr(transport,"history",unavailable)
    assert "расписание недоступно" in a.iiko.daily_report(inv.conn,day(),a.iiko.audit_config())
