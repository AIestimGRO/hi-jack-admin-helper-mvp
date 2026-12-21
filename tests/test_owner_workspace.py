from unittest.mock import Mock, patch
from unittest import TestCase
import test_owner_core
from ops_agent.owner_core import CoreRejected

START = "2026-01-03T16:00:00+03:00"
END = "2026-01-04T04:00:00+03:00"


class Workspace(TestCase):
    def setUp(self):
        test_owner_core.OwnerCoreTests.setUp(self)
        self.reader = Mock()
        self.stack.enter_context(
            patch(
                "ops_agent.agent_tools.DomainTools.read_client",
                return_value=self.reader,
            )
        )
        self.user = dict(id=1, phone="+79990000001", nickname="A", secret="hidden")
        self.reg = dict(
            id=9, user_id=1, tournament_id=2, status="registered", attended=True
        )
        self.pages = {
            "/users/": [self.user, dict(id=4, referrer_id=1, phone="9990000001")],
            "/users/1/history/": [self.reg],
            "/tournaments/": [dict(id=i, started_at=START, title="T") for i in [2, 3]],
            "/tournaments/2/participants/": [self.reg],
            "/tournaments/3/participants/": [dict(self.reg, tournament_id=3, id=10)],
        }
        self.reader.pages.side_effect = lambda path: [
            r.copy() for r in self.pages[path]
        ]
        self.reader.get.return_value = {"item": self.user}

    def query(self, *args):
        return self.core.owner_workspace("fixture-a", *args)

    def test_denied(self):
        with self.assertRaises(CoreRejected):
            self.core.owner_workspace("fixture-staff", "player", 1)
        self.reader.get.assert_not_called()

    def test_profile(self):
        r = self.query("player", 1)
        self.assertEqual(
            (r["same_phone_ids"], r["referred_count"], r["latest"][0]["title"]),
            ([4], 1, "T"),
        )
        self.assertNotIn("hidden", str(r))
        with self.assertRaises(CoreRejected):
            self.query("player", 2)

    def test_roster(self):
        r = self.query("roster", 2)
        self.assertEqual(r["simultaneous_ids"], [3])
        self.assertEqual(r["items"][0]["phone"], self.user["phone"])
        self.assertNotIn("hidden", str(r))
        self.reg["tournament_id"] = 4
        with self.assertRaises(CoreRejected):
            self.query("roster", 2)

    def test_counts(self):
        r = self.query("attendance", START, END)
        self.assertEqual(
            (r["unique_flagged_players"], r["repeat_in_period"], r["player_events"]),
            (1, 1, 2),
        )
        self.reg["attended"] = False
        self.assertEqual(self.query("attendance", START, END)["repeat_in_period"], 0)
        self.assertNotIn("phone", str(r))

    def test_order_groups(self):
        base = dict(
            order="a",
            order_number="73",
            dish="entry",
            quantity="1",
            time="2026-01-03T16:00:00",
            card="9990000001",
        )
        lines = [
            dict(base, source_id="1"),
            dict(base, source_id="2", dish="tea", card="9990000002"),
            dict(base, source_id="3", order="b", card=""),
            dict(base, source_id="4", order="c", time=END),
        ]
        self.reader.get.return_value = dict(
            tournament_id=2, start=START, end=END, items=lines, fetched_at=END
        )
        for field, value, count in [
            ("order_number", "73", 2),
            ("unlinked", "", 1),
            ("dish", "TEA", 1),
            ("order", "a", 1),
            ("card", "+79990000001", 1),
        ]:
            r = self.query("orders", 2, field, value, START, END)
            self.assertEqual(len(r["orders"]), count)
            self.assertEqual(r["tournament_ids_in_window"], [2, 3])
        self.assertTrue(r["orders"][0]["conflicting_cards"])
        self.assertEqual(len(r["orders"][0]["items"]), 2)
        lines.append(lines[0])
        with self.assertRaises(CoreRejected):
            self.query("orders", 2, "order", "a", START, END)

    def test_validation(self):
        for args in [
            ("orders", 2, "card", "123", START, END),
            ("attendance", END, START),
            ("attendance", START[:19], END),
            ("orders", 2, "dish", "tea", START, "2026-01-06T04:00:00+03:00"),
        ]:
            with self.assertRaises(CoreRejected):
                self.query(*args)
        self.reader.get.assert_not_called()

    def test_revoke(self):
        with patch("ops_agent.owner_workspace.authorize", side_effect=[(1,), (2,)]):
            with self.assertRaisesRegex(CoreRejected, "binding_changed"):
                self.query("player", 1)

    def test_coverage(self):
        from ops_agent.owner_workspace import coverage

        result = coverage(
            {
                "jack_player_history": {"local_block": None},
                "jack_sales_period": {"local_block": "permission_missing"},
            }
        )
        self.assertEqual(len(result), 20)
        self.assertEqual(
            result["players"]["jack_player_history"], "registered_unverified"
        )
        self.assertEqual(result["finance"]["jack_sales_period"], "permission_missing")
        self.assertEqual(result["tournaments"]["jack_schedule_batch"], "not_registered")

    def series(self):
        for t in self.pages["/tournaments/"]:
            t.update(status="INACTIVE", location="Club")
            self.pages[f"/tournaments/{t['id']}/participants/"][0]["place"] = 1

    def test_series(self):
        self.series()
        r = self.query("qualify", [2, 3], 2)
        self.assertEqual(len(r["unresolved"]), 2)
        self.assertEqual(len(r["players"][0]["results"]), 2)
        self.assertNotIn("phone", str(r))
        self.pages["/tournaments/2/participants/"].append(
            dict(self.reg, id=13, user_id=4)
        )
        self.assertEqual(self.query("qualify", [2], 1)["unique_players"], 0)
        with self.assertRaises(CoreRejected):
            self.query("qualify", [2, 2], 1)

    def test_calendar(self):
        self.series()
        self.assertEqual(
            self.query("calendar", START, END)["potential_duplicates"], [[2, 3]]
        )
        self.pages["/tournaments/"][0]["status"] = "CANCELLED"
        self.assertEqual(self.query("calendar", START, END)["simultaneous"], [])
        with self.assertRaises(CoreRejected):
            self.query("qualify", [2], 1)

    def test_referrals(self):
        self.series()
        self.pages["/users/"][1].update(created_at=START)
        self.user.update(created_at=START, referrer_id=4)
        self.pages["/users/"][1]["referrer_id"] = 4
        r = self.query("referrals", START, END)
        self.assertEqual(
            (r["new_referred"], r["attended_in_window"], r["invalid_links"]), (1, 1, 1)
        )
        self.assertEqual(r["share"], 1)
        self.assertNotIn("phone", str(r))

    def test_reconcile(self):
        line = dict(
            order="a",
            order_number="73",
            dish="entry",
            quantity="1",
            time=START,
            card="9990000001",
            source_id="1",
        )
        self.reader.get.return_value = dict(
            tournament_id=2, start=START, end=END, items=[line], fetched_at=END
        )

        def status():
            r = self.query("reconcile", 2, "order", "a", START, END)
            self.assertFalse(r["attribution_verified"])
            return r["orders"][0]["match_status"]

        self.assertEqual(status(), "duplicate_phone")
        self.pages["/users/"].pop()
        self.assertEqual(status(), "inactive_profile")
        self.user["is_active"] = True
        self.assertEqual(status(), "not_registered")
        self.reg["status"] = "REGISTERED"
        self.assertEqual(status(), "phone_and_registration_agree")
        line["card"] = ""
        self.assertEqual(status(), "missing_card")
        line["card"] = "abc"
        self.assertEqual(status(), "incomplete_or_invalid_card")

    def test_digest_partial(self):
        with patch.object(
            self.core,
            "read_domain",
            side_effect=[
                CoreRejected("domain_read_blocked"),
                {"data": {"total": 2}},
                {"data": []},
                {
                    "data": {
                        "items": [
                            dict(
                                id=1,
                                deadline=dict(kind="recorded", overdue=True),
                                source_text="private",
                            ),
                            dict(
                                id=2, deadline=dict(kind="not_recorded", overdue=None)
                            ),
                        ],
                        "truncated": False,
                    }
                },
            ],
        ):
            r = self.core.owner_digest("fixture-a", "2026-01-03", "2026-01-04")
            self.assertFalse(r["sales_coverage_complete"])
            self.assertIsNone(r["period_sales"])
            self.assertEqual(r["unavailable"], ["sales_period"])
            self.assertEqual(r["period_events"]["total"], 2)
            self.assertEqual(r["current_tasks"]["overdue_ids"], [1])
            self.assertEqual(r["current_tasks"]["unconfirmed_deadline_ids"], [2])
            self.assertNotIn("private", str(r))
        with patch.object(
            self.core, "read_domain", side_effect=CoreRejected("binding_changed")
        ):
            with self.assertRaisesRegex(CoreRejected, "binding_changed"):
                self.core.owner_digest("fixture-a", "2026-01-03", "2026-01-04")

    def test_release_metadata(self):
        from ops_agent.releases import ReleaseDesk

        ReleaseDesk(self.core.s, self.store)
        with self.db:
            self.db.executemany(
                "INSERT INTO release_requests(source_update_id,requested_by,status,result,candidate_sha) VALUES(?,?,'failed','private','not-a-commit')",
                [(100, 1), (200, 2)],
            )
        x = self.core.owner_diagnostics("fixture-a", "releases")
        self.assertEqual(len(x["items"]), 1)
        self.assertNotIn("private", str(x))
        self.assertFalse(x["installed_version_verified"])
        self.assertIsNone(x["items"][0]["candidate_sha"])
        self.assertIn("queues", self.core.owner_diagnostics("fixture-a", "health"))
        with self.assertRaises(CoreRejected):
            self.core.owner_diagnostics("fixture-staff", "health")

    def test_supply_history(self):
        import json
        import sqlite3
        from types import SimpleNamespace
        from contextlib import closing

        import tempfile
        from pathlib import Path

        path = (
            Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
            / "invoice-test.sqlite"
        )
        line = dict(productId="tea", amountUnitId="pack", price=10, amount=1)

        def doc(i, day, *items):
            return dict(
                documentId=i,
                date=day,
                counteragent="S",
                processed=True,
                deleted=False,
                items=items,
            )

        payload = dict(
            window=[dict([("from", "2026-01-01"), ("to", "2026-01-03")])],
            invoices=[
                doc(1, "2026-01-01", line, dict(line, price=30, amount=3)),
                doc(2, "2026-01-02", dict(line, price=50)),
                doc(3, "2026-01-02", dict(line, price=500, amountUnitId="kg")),
                dict(doc(4, "2026-01-02", dict(line, price=900)), deleted=True),
            ],
        )
        with closing(sqlite3.connect(path)) as db:
            db.execute(
                "CREATE TABLE iiko_sync_runs(payload,organization_id,job,status,requested_at,slot_at,finished_at)"
            )
            db.execute(
                "INSERT INTO iiko_sync_runs VALUES(?,'test','invoices','ok',?,?,?)",
                (json.dumps(payload), END, END, END),
            )
            db.commit()
        with patch(
            "ops_agent.agent_tools.DomainTools.domain",
            return_value=SimpleNamespace(
                iiko=SimpleNamespace(org="test", enabled=True, path=path)
            ),
        ):
            r = self.core.owner_price_changes(
                "fixture-a", "2026-01-01", "2026-01-04", "tea"
            )
        self.assertEqual(len(r["items"]), 1)
        self.assertEqual(r["one_day_groups"], 1)
        self.assertFalse(r["complete"])
        self.assertEqual(r["items"][0]["previous_price"], "25")
        self.assertEqual(r["items"][0]["change_percent"], "100.00")

    def test_compare_sales(self):
        first = dict(data=dict(complete=True, totals=dict(sales="10.50", cost=None)))
        second = dict(data=dict(complete=True, totals=dict(sales="0", cost="3")))
        with patch.object(self.core, "read_domain", side_effect=[first, second]) as get:
            r = self.core.owner_compare_sales("fixture-a", "2026-01-01", "2026-01-08")
            self.assertEqual(get.call_args.args[-1]["start"], "2025-12-25")
            self.assertEqual(
                r["deltas"], dict(sales=dict(change="10.50", percent=None))
            )
        second["data"]["complete"] = False
        with patch.object(self.core, "read_domain", side_effect=[first, second]):
            self.assertEqual(
                self.core.owner_compare_sales("fixture-a", "2026-01-01", "2026-01-08")[
                    "deltas"
                ],
                {},
            )

    def test_digest_real_read_dispatch(self):
        from ops_agent.agent_tools import ToolBlocked

        with (
            patch(
                "ops_agent.agent_tools.DomainTools.sales_period",
                side_effect=ToolBlocked("offline"),
            ),
            patch(
                "ops_agent.agent_tools.DomainTools.tournaments",
                return_value=dict(data={"items": []}),
            ),
        ):
            report = self.core.owner_digest("fixture-a", "2026-01-03", "2026-01-04")
            self.assertEqual(report["unavailable"], ["sales_period", "rating_jobs"])
            self.assertEqual(report["current_tasks"]["shown"], 0)

    def test_cancelled_event_not_counted_as_return_or_collision(self):
        self.series()
        self.pages["/tournaments/"][1]["status"] = "CANCELLED"
        self.pages["/tournaments/2/participants/"][0]["attended"] = True
        self.pages["/users/1/history/"].append(dict(self.reg, id=15, tournament_id=3))
        self.assertEqual(self.query("roster", 2)["simultaneous_ids"], [])
        report = self.query("attendance", START, END)
        self.assertEqual(report["tournament_ids"], [2])
        self.assertEqual(report["excluded_cancelled_ids"], [3])
        self.assertEqual(report["repeat_in_period"], 0)
        self.assertEqual(report["player_events"], 1)
        history = self.query("player", 1)
        self.assertEqual(history["attendance_flags"], 1)
        self.assertEqual(history["registrations"], 2)
        self.assertIn("CANCELLED", {r["tournament_status"] for r in history["latest"]})

    def test_ongoing_game_does_not_yield_final_places(self):
        self.series()
        for status in ("ACTIVE", "IN_QUEUE"):
            with self.subTest(status=status):
                self.pages["/tournaments/"][0]["status"] = status
                with self.assertRaisesRegex(CoreRejected, "ineligible_tournament"):
                    self.query("qualify", [2], 1)

    def report(self, *lines):
        self.reader.get.return_value = dict(
            tournament_id=2,
            start=START,
            end=END,
            items=[
                dict(
                    dict(
                        order="a",
                        dish="entry",
                        quantity="1",
                        time=START,
                        card="9990000001",
                        source_id=str(i + 1),
                    ),
                    **line,
                )
                for i, line in enumerate(lines)
            ],
            fetched_at=END,
        )

    def test_unsupported_iiko_number_is_not_a_negative_lookup(self):
        self.report({})
        with self.assertRaisesRegex(CoreRejected, "order_number_unavailable"):
            self.query("orders", 2, "order_number", "73", START, END)
        order = self.query("orders", 2, "order", "a", START, END)
        self.assertFalse(order["order_number_available"])
        self.assertFalse(order["finality_verified"])
        self.report({"order_number": "55"}, {"order": "b", "order_number": ""})
        r = self.query("orders", 2, "order_number", "73", START, END)
        self.assertFalse(r["order_number_complete"])
        self.assertEqual(r["missing_order_number_lines"], 1)
        self.report()
        self.assertEqual(
            self.query("orders", 2, "order_number", "73", START, END)["orders"], []
        )

    def test_any_known_conflicting_line_prevents_matching_inside_partial_window(self):
        self.user["is_active"] = True
        self.pages["/users/"].pop()
        self.reg["status"] = "REGISTERED"
        self.report(
            {"order_number": "73"},
            {
                "order_number": "73",
                "time": END,
                "card": "9990000002",
                "name": "out-of-scope",
            },
        )
        r = self.query("reconcile", 2, "order", "a", START, END)
        self.assertNotIn("out-of-scope", str(r))
        self.assertNotIn("9990000002", str(r))
        self.assertEqual(len(r["orders"][0]["items"]), 1)
        self.assertTrue(r["orders"][0]["partial_window"])
        self.assertTrue(r["orders"][0]["conflicting_cards"])
        self.assertEqual(r["orders"][0]["match_status"], "conflicting_cards")
        self.report({"card": ""}, {"time": END, "card": "9990000002"})
        self.assertFalse(self.query("orders", 2, "unlinked", "", START, END)["orders"])

    def test_multiple_receipt_numbers_or_roster_rows_do_not_confirm_match(self):
        self.user["is_active"] = True
        self.pages["/users/"].pop()
        self.reg["status"] = "REGISTERED"
        self.report({"order_number": "73"}, {"order_number": "74"})
        r = self.query("reconcile", 2, "order_number", "73", START, END)
        self.assertEqual(r["orders"][0]["match_status"], "conflicting_order_numbers")
        self.report({"order_number": "73"})
        self.pages["/tournaments/2/participants/"].insert(
            0, dict(self.reg, id=99, status="WAITLIST")
        )
        with self.assertRaisesRegex(CoreRejected, "duplicate_registration"):
            self.query("reconcile", 2, "order", "a", START, END)

    def test_disconnected_source_is_explained(self):
        from ops_agent.agent_tools import ToolBlocked

        with patch(
            "ops_agent.agent_tools.DomainTools.read_client",
            side_effect=ToolBlocked("test-private"),
        ):
            with self.assertRaisesRegex(CoreRejected, "miniapp_read_not_configured"):
                self.query("roster", 2)

    def test_conflicting_card_profiles_cannot_change_mid_read(self):
        self.reader.get.return_value = {"item": dict(self.user, phone="+79990000002")}
        with self.assertRaisesRegex(CoreRejected, "profile_changed"):
            self.query("player", 1)
