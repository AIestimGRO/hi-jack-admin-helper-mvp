import sqlite3
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock,patch
from ops_agent import report_profiles as p
from ops_agent.filedesk import FileDesk,render_document,SAMPLE
from ops_agent.core import Settings,Store

def test_report_preferences_persist_and_undo(tmp_path):
    path=tmp_path/"rules.sqlite"
    db=sqlite3.connect(path)
    p.schema(db)
    assert p.change(db,1,"Покажи выручку в отчёте") is None
    assert p.change(db,1,"В последующем в отчёте выдавай только выручку, игровые позиции и себестоимость общую")
    assert p.current(db)[1]==["revenue","gaming","cost"]
    db.commit()
    db.close()
    db=sqlite3.connect(path)
    assert p.current(db)[1]==["revenue","gaming","cost"]
    rows=[{"DishName":"Энтри","DishAmountInt":2,"DeletedWithWriteoff":"NOT_DELETED","OrderDeleted":"NOT_DELETED","Storned":"FALSE","DishDiscountSumInt":3000,"DishReturnSum":0,"ProductCostBase.ProductCost":100},{"DishName":"Кофе","DishAmountInt":1,"DishDiscountSumInt":400,"DishReturnSum":0,"ProductCostBase.ProductCost":50}]
    with patch("ops_agent.report_profiles.day_rows",return_value=(rows,1)):
        out=p.render(db,"club",date(2026,12,3),p.current(db)[1])
    assert "3 400.00" in out and "3 000.00" in out and "150.00" in out
    assert "Возвраты" not in out and "Кофе:" not in out
    p.change(db,1,"/report_profile_undo")
    assert p.current(db)[1] is None
def test_file_pending_and_multi_document_context(tmp_path,monkeypatch):
    monkeypatch.setenv("HJOPS_FILES_ENABLED","true")
    s=Settings(owner_user_id=101,operations_chat_ids=frozenset({-1001}),strategy_chat_ids=frozenset(),database_path=tmp_path/"ops.sqlite",sending_enabled=True)
    store=Store(s.database_path)
    responses=Mock()
    responses.create.return_value=SimpleNamespace(output_text="OK")
    desk=FileDesk(s,store,SimpleNamespace(client=SimpleNamespace(responses=responses),model="test"))
    desk.download=lambda fid,limit:render_document("docx",SAMPLE)
    def msg(i,doc=None):
        v={"chat":{"type":"private"},"message_id":i}
        if doc:
            v["document"]={"file_name":doc+".docx","file_id":doc}
        return v
    assert desk.handle(1,msg(1),None,101,101,"Джек, проанализируй",True)
    responses.create.assert_not_called()
    assert desk.handle(2,msg(2,"A"),None,101,101,"",True)
    assert "проанализируй" in responses.create.call_args.kwargs["input"][0]["content"][0]["text"]
    assert desk.handle(3,msg(3,"B"),None,101,101,"",True)
    assert desk.handle(4,msg(4),None,101,101,"Джек, сравни последние 2 файла",True)
    args=responses.create.call_args.kwargs["input"][0]["content"]
    assert "A.docx" in args[1]["text"] and "B.docx" in args[2]["text"]
    assert not desk.handle(5,msg(5),None,101,101,"Джек, что с задачей 17?",True)
