"""Read-only resolution of owner-supplied phone identifiers (synthetic data)."""
import unittest
from types import SimpleNamespace

from ops_agent.jackclub.report_facts import resolve_identity


class RatingIdentityPhoneTests(unittest.TestCase):
    def setUp(self):
        self.old = SimpleNamespace(players=[SimpleNamespace(card='9000000001', name='Synthetic A', place=7)])
        self.snapshot = {'roster': ['9000000001', '9000000002']}
        self.users = [
            {'phone': '79000000001', 'nickname': 'Synthetic A', 'is_active': True},
            {'phone': '79000000002', 'nickname': 'Synthetic B', 'is_active': True},
        ]

    def test_exact_phone_resolves_to_existing_player(self):
        for phone in ('9000000001', '79000000001', '+7 (900) 000-00-01', '89000000001'):
            with self.subTest(phone=phone):
                self.assertEqual(resolve_identity(self.old, self.snapshot, self.users, phone),
                                 {'player_ref': 'P1', 'place': 7})

    def test_exact_phone_resolves_to_registered_player_not_in_standings(self):
        self.assertEqual(resolve_identity(self.old, self.snapshot, self.users, '79000000002'),
                         {'player_ref': 'R2', 'place': None})

    def test_phone_cannot_fall_back_to_nickname(self):
        self.users[0]['nickname'] = '79000000002'
        self.assertEqual(resolve_identity(self.old, self.snapshot, self.users, '79000000002'),
                         {'player_ref': 'R2', 'place': None})

    def test_inactive_unverified_phone_does_not_match_even_if_in_report(self):
        self.users[0]['is_active'] = False
        self.old.players[0].name = '79000000001'
        with self.assertRaises(ValueError):
            resolve_identity(self.old, self.snapshot, self.users, '79000000001')

    def test_duplicate_active_profile_is_rejected(self):
        self.users.append({'phone': '89000000002', 'is_active': True})
        with self.assertRaises(ValueError):
            resolve_identity(self.old, self.snapshot, self.users, '79000000002')

    def test_phone_outside_snapshot_and_partial_phone_are_not_guessed(self):
        self.users.append({'phone': '79000000003', 'is_active': True})
        for phone in ('79000000003', '0000002'):
            with self.subTest(phone=phone), self.assertRaises(ValueError):
                resolve_identity(self.old, self.snapshot, self.users, phone)

    def test_exact_nickname_remains_supported(self):
        self.assertEqual(resolve_identity(self.old, self.snapshot, self.users, 'Synthetic B'),
                         {'player_ref': 'R2', 'place': None})
