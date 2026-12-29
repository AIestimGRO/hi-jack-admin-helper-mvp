import sqlite3
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import os
from fastapi import FastAPI, HTTPException
from app.miniapp_native_summary import team_observations, GrowthQuery, install, ident


class DirectTeamTest(unittest.TestCase):
    def test_scoped_growth_only(self):
        app = FastAPI()
        install(app, app)
        endpoint = next(r.endpoint for r in app.routes if r.path.endswith('/growth-summary'))
        query = GrowthQuery(principal={'client_id':21, 'identity_id':'12345678-2222-4111-8555-123456789012',
                            'source_instance':'synthetic-source-v1', 'telegram_id':'12'})
        self.assertFalse(query.team)
        query.team = True
        with patch.dict(os.environ, HJC_MINIAPP_NATIVE_SUMMARY_ENABLED='true'), patch.object(
                ident, 'machine_auth', return_value='wrong-source-0000'):
            with self.assertRaises(HTTPException):
                endpoint(SimpleNamespace(), query)

    def test_only_direct_nonself_no_accounts_or_names(self):
        conn = sqlite3.connect(':memory:')
        self.addCleanup(conn.close)
        conn.execute('CREATE TABLE referral_qualification_progress (referrer_client_id, invited_client_id, distinct_completed_days, secret)')
        conn.executemany("INSERT INTO referral_qualification_progress VALUES (?,?,?,'private')",
                         [(1,3,7),(1,2,0),(2,5,4),(1,1,1),(3,7,9)])
        conn.execute('PRAGMA query_only=ON')
        self.assertEqual(team_observations(conn,1), {'direct':[[2,0],[3,7]]})
        self.assertEqual(team_observations(conn,8), {'direct':[]})
