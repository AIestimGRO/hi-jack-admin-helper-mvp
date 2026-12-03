from unittest import TestCase
from datetime import timedelta
from test_jackclub import ev,T,C,calc,rules
from ops_agent.jackclub.corrections import apply_corrections
from ops_agent.jackclub.engine import calculate,Issue
class CorrectionsTests(TestCase):
    def test_order_overlay_leaves_raw(self):
        raw=[ev('Энтри',c=''),ev('Финишгейм',60,c='')]
        patch={"kind":"order","target":"a","fields":{"card":"89990000001","name":"Synthetic"},"reason":"verified by owner","actor":456}
        es,issues=apply_corrections(raw,[patch],T,T+timedelta(hours=2))
        self.assertEqual(raw[0].card,'')
        self.assertEqual(es[0].card,C)
        x=calculate(es,rules(),T,T+timedelta(hours=2),[C],source_issues=issues)
        self.assertTrue(x.ready)
        self.assertIn("manual_correction",{i.code for i in x.issues})
    def test_open_order_blocks(self):
        x=calculate([ev('Энтри'),ev('Финишгейм',60)],rules(),T,T+timedelta(hours=2),[C],source_issues=[Issue("open_order","a","No close")])
        self.assertFalse(x.ready)
    def test_outside_tournament_rejected(self):
        with self.assertRaises(ValueError):
            apply_corrections([ev('Энтри',-100,c='')],[{"kind":"order","target":"a","fields":{"card":C},"reason":"verified","actor":456}],T,T+timedelta(hours=2))
