from unittest import TestCase
from datetime import timedelta
from test_jackclub import ev, T, C, C2, rules
from ops_agent.jackclub.corrections import apply_corrections
from ops_agent.jackclub.engine import calculate,Issue,import_rows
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

    def test_unlinked_participant_counts_for_bank_and_places_but_is_not_imported(self):
        start=T
        end=T+timedelta(hours=2)
        raw=[
            ev('Энтри',c='',order='unlinked-order',sid='u-entry'),
            ev('Финишгейм',60,c='',order='unlinked-order',sid='u-finish'),
            ev('Энтри',c=C2,order='known-order',sid='k-entry'),
            ev('Финишгейм',70,c=C2,order='known-order',sid='k-finish'),
        ]
        baseline_rows=[
            ev('Энтри',c=C,order='unlinked-order',sid='u-entry'),
            ev('Финишгейм',60,c=C,order='unlinked-order',sid='u-finish'),
            *raw[2:],
        ]
        baseline=calculate(baseline_rows,rules(),start,end,[C,C2])
        patch={"kind":"unlinked_participant","target":"unlinked-order",
               "fields":{"source_ids":["u-entry","u-finish"]},
               "reason":"Owner confirmed participant has no Mini App profile","actor":456}
        corrected,issues=apply_corrections(raw,[patch],start,end)
        result=calculate(corrected,rules(),start,end,[C2],source_issues=issues)
        self.assertTrue(result.ready)
        self.assertEqual(len(result.players),2)
        self.assertEqual(result.bank,baseline.bank)
        self.assertEqual([(p.place,p.rating,p.kills) for p in result.players],
                         [(p.place,p.rating,p.kills) for p in baseline.players])
        self.assertEqual(len(import_rows(result)),1)
        self.assertEqual(import_rows(result)[0]["Phone"],"7"+C2)

    def test_unknown_player_can_be_counted_without_creating_a_profile(self):
        start=T
        end=T+timedelta(hours=2)
        raw=[
            ev('Энтри',c=C,order='unknown-order',sid='x-entry'),
            ev('Финишгейм',60,c=C,order='unknown-order',sid='x-finish'),
            ev('Энтри',c=C2,order='known-order',sid='k-entry'),
            ev('Финишгейм',70,c=C2,order='known-order',sid='k-finish'),
        ]
        baseline=calculate(raw,rules(),start,end,[C,C2])
        patch={"kind":"unlinked_participant","target":"unknown-order",
               "fields":{"source_ids":["x-entry","x-finish"]},
               "reason":"Owner confirmed player is absent from Mini App","actor":456}
        corrected,issues=apply_corrections(raw,[patch],start,end)
        result=calculate(corrected,rules(),start,end,[C2],source_issues=issues)
        self.assertTrue(result.ready)
        self.assertEqual(len(result.players),2)
        self.assertIn("unlinked:unknown-order",{p.card for p in result.players})
        self.assertEqual(result.bank,baseline.bank)
        self.assertEqual(len(import_rows(result)),1)
        self.assertEqual(import_rows(result)[0]["Phone"],"7"+C2)
