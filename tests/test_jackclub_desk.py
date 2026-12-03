import unittest
from datetime import datetime
from ops_agent.jackclub.desk import schedule_items,mechanics,config
from ops_agent.jackclub.engine import MSK

class DeskTests(unittest.TestCase):
    def test_explicit_schedule(self):
        items=schedule_items("2026-12-05 — PLO4\n2026-12-04 — Авангард",now=datetime(2026,12,2,tzinfo=MSK))
        self.assertEqual(items[0].title,"Авангард")
    def test_unknown_date_not_guessed(self):
        with self.assertRaises(ValueError): schedule_items("пятница — PLO4",now=datetime(2026,12,2,tzinfo=MSK))
    def test_mechanics_from_description(self):
        x=mechanics("Bounty Evolution","Двойные очки за баунти, +20% к рейтингу")
        self.assertEqual(x,{"knockout_mode":"ko","bounty_multiplier":2,"rating_multiplier":"1.2"})
    def test_off_by_default(self):
        from unittest.mock import patch
        with patch.dict("os.environ",{"HJOPS_JACKCLUB_ENABLED":"false"}):
            self.assertIsNone(config(None))
