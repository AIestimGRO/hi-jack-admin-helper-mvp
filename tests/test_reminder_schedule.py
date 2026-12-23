import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from datetime import datetime, timezone, timedelta
import asyncio
import json as codec
from types import SimpleNamespace


class TestClient:
    __test__=False
    def __init__(self, app):
        self.app=app

    def post(self,url,json,headers=None):
        async def run():
            messages=[]
            headers_list=[(k.lower().encode(),v.encode()) for k,v in (headers or {}).items()]
            headers_list.extend([(b"host",b"testserver"),(b"content-type",b"application/json"),(b"content-length",b"2")])
            async def receive():
                return {"type":"http.request","body":b"{}","more_body":False}
            async def send(message):
                messages.append(message)
            await self.app(dict(type="http",asgi={"version":"3.0","spec_version":"2.4"},http_version="1.1",
                                path=url,method="POST",scheme="https",query_string=b"",headers=headers_list),receive,send)
            return SimpleNamespace(status_code=messages[0]["status"],headers={k.decode():v.decode() for k,v in messages[0]["headers"]},
                                   json=lambda:codec.loads(b"".join(m["body"] for m in messages[1:])))
        return asyncio.run(run())
from app.miniapp_bridge import build_bridge


class ScheduleTest(unittest.TestCase):
    def test_schedule(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ,{
            "HJC_MINIAPP_BRIDGE_ENABLED":"true","HJC_MINIAPP_BRIDGE_TOKEN":"a"*32,
            "HJC_MINIAPP_BRIDGE_INSTANCE":"test-source-123456","HJC_MINIAPP_BRIDGE_HOSTS":"testserver"}):
            path=Path(home)/"test.sqlite"
            with sqlite3.connect(path) as db:
                db.executescript("""
                    CREATE TABLE jackside_issues(id,title,campaign_code,status,published_at,starts_at,ends_at,main_question_count,final_question_count);
                    CREATE TABLE quiz_campaigns(code,is_active,deleted_at,archived_at,campaign_type);
                    CREATE TABLE quiz_questions(campaign_code,game_round,is_active);
                    INSERT INTO quiz_campaigns VALUES('test',1,NULL,NULL,'daily_414');
                    INSERT INTO jackside_issues VALUES(1,'Quiz','test','scheduled','yes',NULL,NULL,4,1);
                    INSERT INTO quiz_questions VALUES('test','final',1);
                """)
                db.executemany("INSERT INTO quiz_questions VALUES('test','main',1)",[()]*4)
                url="/api/miniapp-bridge/v1/quiz-reminders"
                client=TestClient(build_bridge(path))
                self.assertEqual(client.post(url,json={}).status_code,401)
                def read():
                    db.commit()
                    before=path.read_bytes()
                    r=client.post(url,json={},headers={"Authorization":"Bearer "+"a"*32})
                    self.assertEqual(r.status_code,200)
                    self.assertEqual(r.headers["cache-control"],"no-store")
                    self.assertEqual(path.read_bytes(),before)
                    return r.json()["items"]
                for minute in [5,14,-1]:
                    start=(datetime.now(timezone.utc)+timedelta(minutes=minute)).isoformat()
                    db.execute("UPDATE jackside_issues SET starts_at=?",(start,))
                    self.assertEqual(read(),[{"id":1,"title":"Quiz","starts_at":start}] if minute>0 else [])
                db.execute("UPDATE jackside_issues SET starts_at=?",((datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat(),))
                for status in ("draft","cancelled","closed"):
                    db.execute("UPDATE jackside_issues SET status=?",(status,))
                    self.assertEqual(read(),[])
                db.execute("UPDATE jackside_issues SET status='scheduled'")
                db.execute("UPDATE quiz_campaigns SET is_active=0")
                self.assertEqual(read(),[])
                db.execute("UPDATE quiz_campaigns SET is_active=1")
                db.execute("DELETE FROM quiz_questions")
                self.assertEqual(read(),[])
