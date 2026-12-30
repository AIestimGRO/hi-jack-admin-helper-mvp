import sqlite3
import unittest
from app import miniapp_rank_evidence as rank


class RollupTests(unittest.TestCase):
    def test_closed_public_only(self):
        c=sqlite3.connect(":memory:")
        c.executescript("""
          create table jackside_issues(id integer,status text,campaign_code text,published_at text,ends_at text);
          create table quiz_campaigns(code text,campaign_type text);
          insert into quiz_campaigns values ('q','daily_414'),('x','other');
          insert into jackside_issues values (10,'scheduled','q',null,'2025-01-08'),
          (11,'cancelled','q','2025-01-01','2025-01-08'),(12,'scheduled','q','2025-01-01','2999-01-01'),
          (13,'scheduled','x','2025-01-01','2025-01-08');
        """)
        c.executemany("insert into jackside_issues values (?,'scheduled','q','2025-01-01',?)",
            [(i,'2025-01-0'+str(i)) for i in range(2,8)])
        self.assertEqual(rank.closed_issues(c),[3,4,5,6,7])
        c.close()

    def test_only_first_answer_for_a_verified_question(self):
        r=dict(aid=1,a_questions='[{"id":"a","db_id":1,"type":"text","accepted_text_answers":["yes"]}]',
               campaign_code="q",s_answers='{"a":"no"}')
        mapping={1:("q","a")}
        retry={**r,"aid":2,"s_answers":'{"a":"yes"}'}
        self.assertEqual(rank.first_answers([r,retry],{1,2},mapping),0)
        self.assertEqual(rank.first_answers([r,retry],{2},mapping),0)
        self.assertEqual(rank.first_answers([retry],{2},mapping),1)
        self.assertEqual(rank.first_answers([retry],{2},{1:("other","a")}),0)

    def test_query_is_opt_in(self):
        self.assertFalse(rank.Query.model_fields["milestones"].default)
