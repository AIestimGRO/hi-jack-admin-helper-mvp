"""Integration tests against isolated JACKSIDE SQLite and the Mini App lobby."""

import base64
import gc
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import db, miniapp_native_media, miniapp_native_runtime, quiz_publish as api
from app.admin_access_control import ensure_admin_access_schema
from app.jackside_multi_runtime import current_featured_issue_runtime
from app.jackside_multi_schema import ensure_multi_issue_schema
from app.miniapp_native_identity import Principal
from app.prelaunch_experience import ensure_prelaunch_schema
from app.services import jackside_issues, quiz

MSK = timezone(timedelta(hours=3))
TEST_NOW = datetime(2032, 1, 1, 10, tzinfo=MSK)


def packet():
    def question(i):
        return {"text": f"Сколько будет {i} + 1?", "options": ["1", "2", "3", "4", "5"], "correct": i}
    return {"title": "JACK QUIZ", "starts_at": "2032-01-02T18:00:00+03:00",
            "main": [question(i) for i in range(4)], "final": question(4)}


def state(conn):
    return tuple(conn.iterdump())


def approved(conn, payload):
    token = api.preview(conn, payload, now=TEST_NOW)["sha256"]
    return api.publish(conn, payload, approval=token, admin_id=1, now=TEST_NOW)


class QuizPublisher(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(gc.collect)  # close db.init_db's sqlite connection before Windows unlink
        self.tmp_path = Path(directory.name)
        path = self.tmp_path / "source.sqlite"
        db.init_db(path)
        ensure_multi_issue_schema(path)
        self.conn = c = db.connect(path)
        self.addCleanup(c.close)
        ensure_prelaunch_schema(c)
        ensure_admin_access_schema(c)
        c.executemany("INSERT INTO admins(id,username,display_name,pin_hash,role,is_active) "
                      "VALUES (?,?,?,'test',?,?)", [
                          (1, "test-owner", "Owner", "master_admin", 1),
                          (2, "test-staff", "Staff", "admin", 1),
                          (3, "test-inactive", "Inactive", "master_admin", 0),
                          (4, "test-restricted", "Restricted", "master_admin", 1)])
        c.execute("INSERT INTO admin_access_profiles(admin_id,access_role) VALUES (4,'quiz_manager')")
        c.commit()

    def test_preview_is_read_only_and_binds_final_and_time(self):
        conn = self.conn
        before = state(conn)
        conn.execute("PRAGMA query_only=ON")
        result = api.preview(conn, packet(), now=TEST_NOW)
        self.assertEqual(result["main"], packet()["main"])
        self.assertEqual(result["final"], packet()["final"])
        token = result["sha256"]
        self.assertEqual(len(token), 64)
        self.assertEqual(token, api.preview(conn, dict(reversed(list(packet().items()))), now=TEST_NOW)["sha256"])
        conn.execute("PRAGMA query_only=OFF")
        for action in (None, True, "", "a"*64, "принять"):
            with self.assertRaises(api.QuizPublishError):
                api.publish(conn, packet(), approval=action, admin_id=1, now=TEST_NOW)
        changed = packet()
        changed["final"]["correct"] = 2
        with self.assertRaises(api.QuizPublishError):
            api.publish(conn, changed, approval=token, admin_id=1, now=TEST_NOW)
        changed = packet()
        changed["starts_at"] = "2032-01-02T18:01:00+03:00"
        with self.assertRaises(api.QuizPublishError):
            api.publish(conn, changed, approval=token, admin_id=1, now=TEST_NOW)
        self.assertFalse(conn.in_transaction)
        self.assertEqual(state(conn), before)

    def test_publish_round_trip_and_lobby(self):
        conn = self.conn
        obj = packet()
        start = (datetime.now(MSK) + timedelta(days=1)).replace(hour=18, minute=0, second=0, microsecond=0)
        obj["starts_at"] = start.isoformat()
        token = api.preview(conn, obj)["sha256"]
        result = api.publish(conn, obj, approval=token, admin_id=1)
        self.assertTrue(result["created"])
        self.assertEqual((result["status"], result["sha256"]), ("scheduled", token))
        code = result["campaign"]
        campaign = conn.execute("SELECT * FROM quiz_campaigns WHERE code=?", (code,)).fetchone()
        self.assertEqual(campaign["active_from"], start.replace(tzinfo=None).isoformat())
        self.assertEqual((campaign["is_active"], campaign["campaign_type"]), (1, "daily_414"))
        self.assertEqual((campaign["quiz_time_limit_seconds"], campaign["final_question_time_seconds"]), (254, 30))
        self.assertNotIn("10 вопросов", campaign["welcome_text"])
        main, final = quiz.load_db_questions(conn, code), quiz.load_final_questions(conn, code)
        self.assertEqual((len(main), len(final), final[0]["time_limit_seconds"]), (4, 1, 30))
        for q, expected in zip(main + final, obj["main"] + [obj["final"]], strict=True):
            self.assertEqual(q["title"], expected["text"])
            self.assertEqual([o["text"] for o in q["options"]], expected["options"])
            self.assertEqual([i for i, o in enumerate(q["options"]) if o["correct"]], [expected["correct"]])
        for seconds, status in [(-7201, "scheduled"), (-7200, "lobby"), (0, "main_live")]:
            shown = current_featured_issue_runtime(conn, now=start+timedelta(seconds=seconds), read_only_modern=True)
            self.assertEqual(shown["status"], status)
        client = conn.execute("INSERT INTO clients(first_name,telegram_user_id,source) VALUES('Test','97001','synthetic')").lastrowid
        conn.execute("INSERT INTO member_accounts(client_id,email,email_normalized,password_hash,email_verified_at) "
                     "VALUES(?,'test@example.invalid','test@example.invalid','test',CURRENT_TIMESTAMP)", (client,))
        conn.commit()
        p = Principal(client_id=client, telegram_id="97001", source_instance="quiz-publish-test", identity_id=uuid.uuid4())
        visible = miniapp_native_runtime._lobby(conn, p)["issue"]
        self.assertEqual((visible["id"], visible["main_question_count"]), (result["issue_id"], 4))
        self.assertEqual((visible["campaign"], visible["participation"]), (code, "not_started"))
        self.assertNotIn("correct", str(visible))
        self.assertNotIn("final", visible)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM jackcoin_ledger").fetchone()[0], 0)
        self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        log = conn.execute("SELECT * FROM admin_audit_log WHERE action=?", (api.ACTION,)).fetchall()
        self.assertEqual(len(log), 1)
        self.assertEqual((log[0]["admin_id"], log[0]["entity_id"]), (1, result["issue_id"]))
        self.assertIn(token, log[0]["details"])
        self.assertNotIn(obj["final"]["text"], log[0]["details"])

    def test_time_and_moscow_day_boundary(self):
        for value in ("2032-01-01T10:00:00+03:00", "2032-01-01T09:00:00+03:00",
                      "2032-01-02T23:54:16+03:00", "2032-01-02T18:00:00", "2032-01-02", None):
            with self.assertRaises(api.QuizPublishError):
                api.preview(self.conn, {**packet(), "starts_at": value}, now=TEST_NOW)
        result = api.preview(self.conn, {**packet(), "starts_at": "2032-01-02T23:54:15+03:00"}, now=TEST_NOW)
        self.assertTrue(result["starts_at"].endswith("23:54:15+03:00"))

    def test_payload_restrictions(self):
        inputs = [None, {}, {**packet(), "main": packet()["main"][:3]},
                  {**packet(), "final": None}, {**packet(), "main": packet()["main"] * 2},
                  {**packet(), "title": ""}, {**packet(), "final": packet()["main"][0]},
                  {**packet(), "prize": 100}, {**packet(), "admin_id": 1}]
        for key, bad in [("correct", -1), ("correct", 5), ("correct", False), ("correct", "1"),
                         ("text", " "), ("options", ["a", " A "]), ("options", ["one"]),
                         ("options", ["a", ""]), ("image_path", "/quiz-media/jackside_20320102/../../secret"),
                         ("image_path", "https://example.invalid/anything.png")]:
            obj = packet()
            obj["main"][0][key] = bad
            inputs.append(obj)
        for obj in inputs:
            with self.assertRaises(api.QuizPublishError):
                api.preview(self.conn, obj, now=TEST_NOW)

    def test_permission_and_late_approval(self):
        conn = self.conn
        token = api.preview(conn, packet(), now=TEST_NOW)["sha256"]
        before = state(conn)
        for actor in (True, 2, 3, 4, 999, None):
            with self.assertRaises(api.QuizPublishError):
                api.publish(conn, packet(), approval=token, admin_id=actor, now=TEST_NOW)
        with self.assertRaises(api.QuizPublishError):
            api.publish(conn, packet(), approval=token, admin_id=1, now=TEST_NOW + timedelta(days=2))
        self.assertEqual(state(conn), before)
        self.assertFalse(conn.in_transaction)

    def test_retry_existing_manual_conflict_cancellation(self):
        conn = self.conn
        p = packet()
        token = api.preview(conn, p, now=TEST_NOW)["sha256"]
        other = {**p, "starts_at": "2032-01-02T18:15:00+03:00"}
        old = api.preview(conn, other, now=TEST_NOW)["sha256"]
        first = approved(conn, p)
        before = state(conn)
        second = api.publish(conn, p, approval=token, admin_id=1, now=TEST_NOW)
        self.assertEqual(second, {**first, "created": False})
        with self.assertRaises(api.QuizPublishError):
            api.publish(conn, other, approval=old, admin_id=1, now=TEST_NOW)
        with self.assertRaises(api.QuizPublishError):
            api.preview(conn, other, now=TEST_NOW)
        self.assertEqual(state(conn), before)
        self.assertFalse(conn.in_transaction)
        jackside_issues.update_issue_settings(conn, issue_id=first["issue_id"], status="cancelled")
        conn.commit()
        cancelled = state(conn)
        with self.assertRaises(api.QuizPublishError):
            api.publish(conn, p, approval=token, admin_id=1, now=TEST_NOW)
        self.assertEqual(state(conn), cancelled)
        self.assertIsNone(current_featured_issue_runtime(conn, now=TEST_NOW, read_only_modern=True))

    def test_cannot_supersede_a_manual_draft(self):
        conn = self.conn
        token = api.preview(conn, packet(), now=TEST_NOW)["sha256"]
        start = datetime.fromisoformat(packet()["starts_at"])
        jackside_issues.create_issue(conn, issue_date_value=start.date(), starts_at=start)
        conn.commit()
        before = state(conn)
        with self.assertRaises(api.QuizPublishError):
            api.publish(conn, packet(), approval=token, admin_id=1, now=TEST_NOW)
        self.assertEqual(before, state(conn))

    def test_replay_does_not_conceal_edited_questions(self):
        first = approved(self.conn, packet())
        self.conn.execute("UPDATE quiz_questions SET title='Редактура' WHERE campaign_code=?", (first["campaign"],))
        self.conn.commit()
        with self.assertRaises(api.QuizPublishError):
            api.publish(self.conn, packet(), approval=first["sha256"], admin_id=1, now=TEST_NOW)

    def test_replay_rejects_changed_question_settings(self):
        conn = self.conn
        receipt = approved(conn, packet())
        code = receipt["campaign"]
        for stage, column, changed, expected in (
                ("main", "time_limit_seconds", 10, None),
                ("final", "time_limit_seconds", 20, 30),
                ("main", "points", 3, 1),
                ("final", "required", 0, 1),
                ("main", "visual_type", "rebus", "standard")):
            with self.subTest(stage=stage, column=column):
                # Only test constants are used as SQL column names.
                sql = (f"UPDATE quiz_questions SET {column}=? "
                       "WHERE campaign_code=? AND game_round=? AND position=10")
                self.assertEqual(conn.execute(sql, (changed, code, stage)).rowcount, 1)
                conn.commit()
                before = state(conn)
                with self.assertRaisesRegex(api.QuizPublishError, "published_issue_changed"):
                    api.publish(conn, packet(), approval=receipt["sha256"], admin_id=1, now=TEST_NOW)
                self.assertEqual(before, state(conn))
                conn.execute(sql, (expected, code, stage))
                conn.commit()
        self.assertFalse(approved(conn, packet())["created"])

    def test_legacy_rule_migration_cannot_edit_other_issues(self):
        conn = self.conn
        other_start = datetime(2032, 1, 3, 18, tzinfo=MSK)
        other = jackside_issues.create_issue(
            conn, issue_date_value=other_start.date(), starts_at=other_start, title="Предыдущий выпуск")
        # This is the legacy built-in which the normal admin creation path
        # would upgrade for all drafts. Publishing one quiz may not do that.
        old = "количество правильных ответов и скорость прохождения основной части на допуск в финал не влияют;"
        conn.execute("UPDATE jackside_rules_versions SET is_active=0")
        conn.execute("""INSERT INTO jackside_rules_versions(version,title,content,is_active)
                        VALUES ('1.3','Правила JACKSIDE 4:14',?,1)
                        ON CONFLICT(version) DO UPDATE SET title=excluded.title,
                            content=excluded.content,is_active=1""", (old,))
        conn.execute("""UPDATE jackside_issues SET rules_version='1.3',
                        rules_version_id=(SELECT id FROM jackside_rules_versions WHERE version='1.3')
                        WHERE id=?""", (other["id"],))
        conn.commit()
        token = api.preview(conn, packet(), now=TEST_NOW)["sha256"]
        before = state(conn)
        with self.assertRaisesRegex(api.QuizPublishError, "other_issues_changed"):
            api.publish(conn, packet(), approval=token, admin_id=1, now=TEST_NOW)
        self.assertEqual(before, state(conn))
        self.assertFalse(conn.in_transaction)

    def test_unchanged_draft_on_another_day_allows_publication(self):
        other_start = datetime(2032, 1, 3, 18, tzinfo=MSK)
        draft = jackside_issues.create_issue(
            self.conn, issue_date_value=other_start.date(), starts_at=other_start)
        self.conn.commit()
        self.assertTrue(approved(self.conn, packet())["created"])
        self.assertEqual(dict(draft), dict(jackside_issues.get_issue(self.conn, draft["id"])))

    def test_rollback_on_mid_write_and_caller_transaction(self):
        conn = self.conn
        token = api.preview(conn, packet(), now=TEST_NOW)["sha256"]
        conn.execute("""CREATE TRIGGER reject_final BEFORE INSERT ON quiz_questions WHEN NEW.game_round='final'
                        BEGIN SELECT RAISE(ABORT,'final failed'); END""")
        before = state(conn)
        with self.assertRaises(api.QuizPublishError):
            api.publish(conn, packet(), approval=token, admin_id=1, now=TEST_NOW)
        self.assertEqual(state(conn), before)
        self.assertFalse(conn.in_transaction)
        conn.execute("BEGIN")
        with self.assertRaises(api.QuizPublishError):
            api.publish(conn, packet(), approval=token, admin_id=1, now=TEST_NOW)
        self.assertTrue(conn.in_transaction)
        conn.rollback()

    def test_staged_question_image_is_bound_to_approval(self):
        conn = self.conn
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
        key = "a"*32 + ".png"
        path = self.tmp_path / "quiz-media" / "jackside_20320102" / key
        path.parent.mkdir(parents=True)
        path.write_bytes(png)
        obj = packet()
        obj["final"]["image_path"] = "/quiz-media/jackside_20320102/" + key
        token = api.preview(conn, obj, now=TEST_NOW)["sha256"]
        path.write_bytes(png + b"changed")
        with self.assertRaises(api.QuizPublishError):
            api.publish(conn, obj, approval=token, admin_id=1, now=TEST_NOW)
        path.write_bytes(png)
        result = api.publish(conn, obj, approval=token, admin_id=1, now=TEST_NOW)
        question = quiz.load_final_questions(conn, result["campaign"])[0]
        projected = miniapp_native_media.question(self.tmp_path / "source.sqlite", result["campaign"], question)
        self.assertEqual(projected["visual_type"], "photo")
        self.assertNotIn("image_path", projected)
        self.assertEqual(base64.b64decode(projected["image"]["data"]), png)


if __name__ == "__main__":
    unittest.main()

class QuizTerms(unittest.TestCase):
    setUp = QuizPublisher.setUp

    def test_artwork_is_generated_and_verified_before_writing(self):
        obj = packet()
        obj['main'][0]['cards'] = ['As','Th','7d','2c']
        view = api.preview(self.conn,obj,now=TEST_NOW)
        self.assertIn('image_sha256',view['main'][0])
        self.assertFalse((self.tmp_path/'quiz-media').exists())
        self.assertIn('jackside_final_win',view['terms']['rates'])
        receipt=approved(self.conn,obj)
        self.assertTrue(receipt['created'])
        self.assertEqual(len(list((self.tmp_path/'quiz-media').rglob('*.png'))),1)
        self.assertFalse(approved(self.conn,obj)['created'])
        obj['final']['cards']=['As','As']
        with self.assertRaises(api.QuizPublishError):
            api.preview(self.conn,obj,now=TEST_NOW)

    def test_inline_image_is_bound_and_published(self):
        obj=packet()
        obj['main'][1]['image_png']='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
        self.assertTrue(approved(self.conn,obj)['created'])
        obj['main'][1]['image_png']='not_an_image'
        with self.assertRaises(api.QuizPublishError):
            api.preview(self.conn,obj,now=TEST_NOW)

class Terms(unittest.TestCase):
    setUp = QuizPublisher.setUp

    def sign(self):
        self.payload = packet()
        self.token = api.preview(self.conn, self.payload, now=TEST_NOW)["sha256"]

    def send(self):
        return api.publish(self.conn, self.payload, approval=self.token, admin_id=1, now=TEST_NOW)

    def test_identical_retry(self):
        self.sign()
        receipt = self.send()
        again = self.send()
        self.assertFalse(again["created"])
        self.assertEqual(receipt["issue_id"], again["issue_id"])
        self.assertEqual(1, self.conn.execute("SELECT COUNT(*) FROM jackside_issues").fetchone()[0])

    def test_mutated_economy_before_publish(self):
        self.sign()
        with self.conn:
            changed = self.conn.execute("UPDATE jackcoin_economy_settings SET amount=amount+1 WHERE setting_key='jackside_correct'")
            self.assertEqual(changed.rowcount, 1)
        with self.assertRaises(api.QuizPublishError):
            self.send()
        self.assertFalse(self.conn.execute("SELECT 1 FROM jackside_issues").fetchone())


def saved_change(sql):
    def run(self):
        self.sign()
        receipt = self.send()
        with self.conn:
            params = (receipt["campaign"],) if "?" in sql else ()
            self.assertEqual(self.conn.execute(sql, params).rowcount, 1)
        with self.assertRaises(api.QuizPublishError):
            self.send()
        self.assertEqual(1, self.conn.execute("SELECT COUNT(*) FROM jackside_issues").fetchone()[0])
    return run


for name, sql in zip(("rate", "prize", "campaign", "snapshot", "rules"), [
    "UPDATE jackside_issues SET jackcoin_per_correct=jackcoin_per_correct+1",
    "UPDATE jackside_issues SET final_prize_type='jackcoin',final_prize_jackcoin_amount=123",
    "UPDATE quiz_campaigns SET jackcoin_completion_bonus=jackcoin_completion_bonus+1 WHERE code=?",
    "UPDATE jackcoin_economy_snapshots SET amount=amount+1 WHERE entity_id=? AND setting_key='jackside_final_win'",
    "UPDATE jackside_rules_versions SET content=content||' test' WHERE id=(SELECT rules_version_id FROM jackside_issues)",
], strict=True):
    setattr(Terms, "test_mutated_" + name + "_after_publish", saved_change(sql))


