from types import SimpleNamespace
from unittest.mock import Mock
from ops_agent.filedesk import OUTPUTS,SAMPLE,render_document,read_document,FileDesk
from ops_agent.core import Settings,Store
from ops_agent.bot import deliver_pending,TelegramAPI

def test_all_formats_roundtrip():
    for ext in OUTPUTS:
        data=render_document(ext,SAMPLE)
        text,images,notes=read_document("test."+ext,data)
        assert "125" in text,ext
        assert "Тест" in text,ext

def test_pdf_scan_and_xlsm():
    import pymupdf
    doc=pymupdf.open()
    doc.new_page()
    data=doc.tobytes()
    doc.close()
    text,images,notes=read_document("scan.pdf",data)
    assert len(images)==1 and images[0][0]==1
    text,_,notes=read_document("test.xlsm",render_document("xlsx",SAMPLE))
    assert "125" in text and "макросы не выполняются" in notes[-1]

def test_dispatch_and_inbound(tmp_path,monkeypatch):
    monkeypatch.setenv("HJOPS_FILES_ENABLED","true")
    settings=Settings(owner_user_id=101,operations_chat_ids=frozenset({-1001}),strategy_chat_ids=frozenset(),database_path=tmp_path/"ops.sqlite",sending_enabled=True)
    store=Store(settings.database_path)
    desk=FileDesk(settings,store,None)
    assert desk.handle(1,{"chat":{"type":"private"},"message_id":1},None,101,101,"/files_test",True)
    data_by_id={}
    api=Mock()
    def send(data,name,mime,target,caption):
        assert target==101
        data_by_id[name]=data
        return {"message_id":len(data_by_id)+100,"document":{"file_id":name}}
    api.send_document.side_effect=send
    api.download_file.side_effect=lambda fid,limit:data_by_id[fid]
    api.call.return_value={"message_id":201}
    assert deliver_pending(api,settings,store)==len(OUTPUTS)
    assert len(data_by_id)==len(OUTPUTS)
    assert store.conn.execute("SELECT COUNT(*) FROM file_outbox").fetchone()[0]==0
    assert deliver_pending(api,settings,store)==len(OUTPUTS)
    assert all("SHA256 совпал" in call.args[1]["text"] for call in api.call.call_args_list)
    responses=Mock()
    responses.create.return_value=SimpleNamespace(output_text="Тест прочитан: 125")
    desk.analyzer=SimpleNamespace(client=SimpleNamespace(responses=responses),model="test")
    desk.download=api.download_file
    assert desk.handle(2,{"chat":{"type":"private"},"message_id":2,"document":{"file_name":"JACK_TEST.docx","file_id":"JACK_TEST.docx"}},None,101,101,"Прочитай",True)
    assert "125" in responses.create.call_args.kwargs["input"][0]["content"][1]["text"]
    assert store.conn.execute("SELECT text FROM outgoing WHERE event_key='owner-files:2'").fetchone()[0].startswith("Тест прочитан")
    assert not desk.handle(3,{"chat":{"type":"private"},"message_id":3},None,999,999,"/files_test",False)
    import json
    responses.create.return_value=SimpleNamespace(output_text=json.dumps(SAMPLE))
    assert desk.handle(4,{"chat":{"type":"private"},"message_id":4},None,101,101,"Джек, подготовь Word по образцу",True)
    result=store.conn.execute("SELECT name,data FROM file_outbox").fetchone()
    assert result[0]=="JACK_document.docx"
    assert "125" in read_document(result[0],result[1])[0]

def test_multipart(monkeypatch):
    import io
    import json
    api=TelegramAPI.__new__(TelegramAPI)
    api._base_url="https://api.telegram.org/botTEST/"
    opener=Mock()
    opener.open.return_value=io.BytesIO(json.dumps({"ok":True,"result":{"message_id":1}}).encode())
    monkeypatch.setattr("ops_agent.bot.build_opener",lambda *a:opener)
    data=render_document("docx",SAMPLE)
    assert api.send_document(data,"JACK_TEST.docx","application/vnd.openxmlformats-officedocument.wordprocessingml.document",101,"test")["message_id"]==1
    request=opener.open.call_args.args[0]
    assert b'filename="JACK_TEST.docx"' in request.data and data in request.data
