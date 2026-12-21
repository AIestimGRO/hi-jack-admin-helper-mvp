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
