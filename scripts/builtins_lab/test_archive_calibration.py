#!/usr/bin/env python3
# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Archive calibration tests on a synthetic archive, plus a read-only check of the real one."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest

import archive_calibration as calibration
import paired

CASES = ('control_int64/min_time:0.100', 'stream_all/min_time:0.100')
CAMPAIGNS = Path('/home/zwo7a/ispc-campaigns')


def jitter(center, count):
    return [center + 0.002 * ((i * 7) % 5 - 2) for i in range(count)]


def paired_report(work, *, discovery=True):
    """A paired.experiment-shaped report whose verdicts come from paired itself."""
    ratios = {CASES[0]: jitter(1.0, len(work)), CASES[1]: work}
    bound = {'gain': 0.03, 'regression': 0.03}
    rows = []
    for name, values in sorted(ratios.items()):
        base = [1.0 + 0.001 * (i % 3) for i in range(len(values))]
        cand = [b * r for b, r in zip(base, values)]
        summary = paired.summarize({'first': base, 'second': cand})
        rows.append(dict(name=name, baseline_seconds=base, candidate_seconds=cand, threshold=bound,
                         status=paired.verdict(summary, bound), control=name == CASES[0], **summary))
    report = {'status': paired.overall(rows, [CASES[0]]), 'protocol': 'paired_v1', 'cases': rows,
              'job': {'min_gain': 0.03, 'max_regression': 0.03, 'pairs': len(work), 'control_cases': [CASES[0]]}}
    if discovery:
        report.update(aa_arm={}, layout_arm={}, aa_attempts=[{'cpu': 4, 'gate': {'passed': True}}])
    return report


def put(path, data, when):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    os.utime(path, (when, when))


class Fixture:
    """Builds runs/<pass>/<cell>/campaign/... in a temporary archive with chosen mtimes."""

    def __init__(self, root):
        self.root = root
        self.attempts = {}

    def round(self, cell, verdict, *, discovery=None, confirmation=None, steps=(), logs=None,
              status=None, error=None, extra=None, t0=1000.0):
        campaign = self.root / 'runs' / '01' / cell / 'campaign'
        rdir = campaign / 'round-01'
        edir = rdir / 'evaluation'
        put(rdir / 'proposal' / 'evidence' / 'task.txt', 'task', t0)
        put(rdir / 'proposal' / 'evidence' / 'dispatch.json', {}, t0 + 100)
        put(edir / 'request.json', {}, t0 + 105)
        logs = logs if logs is not None else {label: t0 + 106 + i for i, label in enumerate(steps)}
        for label, when in logs.items():
            put(edir / f'{label}.log', '', when)
        evaluation = {'status': status or verdict, 'steps': list(steps), 'baseline_cache_hit': True}
        if error:
            evaluation['error'] = error
        if discovery is not None:
            put(edir / 'discovery-job.json', {}, t0 + 202)
            put(edir / 'discovery' / 'check-0.log', '', t0 + 203)
            for arm, key, when in (('aa', 'aa_arm', 300), ('layout', 'layout_arm', 400), ('ab', 'cases', 500)):
                if key in discovery:
                    put(edir / 'discovery' / f'{arm}-000-first.json', {}, t0 + when)
            put(edir / 'discovery' / 'report.json', discovery, t0 + 500)
            evaluation['discovery'] = {'status': discovery['status'], 'report': str(edir / 'discovery' / 'report.json')}
        if confirmation is not None:
            put(edir / 'confirmation-job.json', {}, t0 + 501)
            put(edir / 'confirmation' / 'ab-000-first.json', {}, t0 + 600)
            put(edir / 'confirmation' / 'report.json', confirmation, t0 + 600)
            evaluation['confirmation'] = {'status': confirmation['status'],
                                          'report': str(edir / 'confirmation' / 'report.json')}
        evaluation.update(extra or {})
        put(edir / 'evaluation.json', evaluation, t0 + 601)
        put(campaign / 'campaign.json', {'cell': f'packet:{cell}', 'rounds': [
            {'number': 1, 'report': str(edir / 'evaluation.json'), 'verdict': verdict}]}, t0 + 602)
        self.attempts[f'01/{cell}'] = {'status': verdict, 'campaign': str(campaign / 'campaign.json')}
        return edir

    def supervisor(self, name='supervisor.json', leaders=None):
        path = self.root / name
        put(path, {'attempts': self.attempts, 'leaders': leaders or {}}, 5000)
        return path


WINNER = jitter(0.85, 80)
LOSER = jitter(1.10, 80)
LATE_WINNER = [1.10] * 10 + jitter(0.80, 70)


class ArchiveCalibrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'archive'
        self.fixture = Fixture(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, profiles=(10, 20)):
        return calibration.build_report([self.fixture.supervisor()], None, profiles)

    def by_cell(self, report):
        return {r['cell'].split(':')[1]: r for r in report['rounds']}

    def test_stage_seconds_follow_mtimes_and_separate_missing_from_zero(self):
        steps = ['patch-check', 'candidate-build', 'candidate-fixture', 'candidate-lit', 'candidate-functional']
        logs = {'patch-check': 1106, 'candidate-build': 1130, 'candidate-fixture': 1140, 'candidate-lit': 1200}
        self.fixture.round('win', 'confirmed_for_review', discovery=paired_report(WINNER),
                           confirmation=paired_report(jitter(0.85, 80), discovery=False), steps=steps, logs=logs)
        timing = self.by_cell(self.build())['win']['timing']
        seconds = {k: v['seconds'] for k, v in timing['stages'].items() if v['seconds'] is not None}
        self.assertEqual(seconds, {'proposal': 100, 'admission': 5, 'setup': 1, 'compile': 24, 'oracle': 10,
                                   'lit': 60, 'checks': 3, 'aa': 97, 'layout': 100, 'ab': 100,
                                   'confirmation': 100, 'decision': 1})
        self.assertEqual(timing['stages']['functional'], {'seconds': None, 'missing': 'unavailable'})
        self.assertEqual(timing['stages']['baseline_compile'], {'seconds': None, 'missing': 'not_run'})
        self.assertEqual(timing['evaluation_seconds'], 496)
        self.assertEqual(timing['proposal_to_decision_seconds'], 601)
        self.assertEqual(timing['measurement_seconds'], 400)
        self.assertEqual(timing['ab_seconds_per_process'], 0.625)

    def test_winners_advance_losers_are_rejected_and_verdicts_reproduce(self):
        self.fixture.round('win', 'confirmed_for_review', discovery=paired_report(WINNER),
                           confirmation=paired_report(jitter(0.86, 80), discovery=False))
        self.fixture.round('lose', 'regression', discovery=paired_report(LOSER))
        report = self.build()
        rounds = self.by_cell(report)
        self.assertEqual(report['checks']['archived_verdict_reproduction_problems'], [])
        for n in ('10', '20'):
            self.assertEqual(rounds['win']['early']['discovery'][n]['decision'], 'advance')
            self.assertEqual(rounds['win']['early']['confirmation'][n]['decision'], 'advance')
            self.assertEqual(rounds['lose']['early']['discovery'][n]['decision'], 'reject_regression')
            profile = report['calibration']['profiles'][n]
            self.assertEqual((profile['correct_rejections'], profile['false_rejection_count']), (1, 0))
        self.assertEqual(report['recommendation']['pairs'], 10)
        self.assertEqual(report['calibration']['denominators']['winners_with_discovery_ab'], 1)

    def test_false_rejection_of_a_known_winner_is_counted_and_moves_the_recommendation(self):
        self.fixture.round('late', 'confirmed_for_review', discovery=paired_report(LATE_WINNER))
        self.fixture.round('lose', 'regression', discovery=paired_report(LOSER))
        report = self.build()
        short, longer = report['calibration']['profiles']['10'], report['calibration']['profiles']['20']
        self.assertEqual(short['false_rejections_of_known_winners'], {'discovery': ['runs/01/late/campaign/round-01']})
        self.assertEqual(short['false_rejection_count'], 1)
        self.assertEqual(longer['false_rejection_count'], 0)
        self.assertEqual(report['recommendation']['pairs'], 20)
        only_short = calibration.build_report([self.fixture.supervisor()], None, (10,))
        self.assertIsNone(only_short['recommendation']['pairs'])

    def test_partial_failed_and_duplicate_rounds_are_reported_without_calibration(self):
        running = {'status': 'running', 'job': {'min_gain': 0.03, 'max_regression': 0.03, 'pairs': 80}}
        edir = self.fixture.round('partial', 'undecided', status='running', discovery=running,
                                  extra={'confirmation': {'report': '/nonexistent/report.json'}})
        self.fixture.round('broken', 'failed', steps=['patch-apply', 'candidate-build'], error='build failed')
        self.fixture.round('dup', 'duplicate_emission', steps=['candidate-build', 'candidate-lit', 'candidate-emission'])
        self.fixture.round('lose', 'regression', discovery=paired_report(LOSER))
        rounds = self.by_cell(self.build())
        partial = rounds['partial']
        self.assertEqual(partial['early'], {'discovery': None, 'confirmation': None})
        self.assertEqual(partial['evidence_missing'], ['/nonexistent/report.json'])
        self.assertEqual(partial['timing']['stages']['ab'], {'seconds': None, 'missing': 'not_run'})
        self.assertEqual(partial['timing']['stages']['aa']['missing'], 'not_run')
        self.assertTrue(str(edir).endswith('round-01/evaluation'))
        self.assertEqual(rounds['broken']['failure_stage'], 'compile')
        self.assertEqual(rounds['dup']['failure_stage'], 'dedupe')
        self.assertIsNone(rounds['broken']['timing']['measurement_seconds'])

    def test_short_report_is_insufficient_not_rejected(self):
        self.fixture.round('short', 'regression', discovery=paired_report(jitter(1.10, 16)))
        early = self.by_cell(self.build())['short']['early']['discovery']
        self.assertEqual(early['20'], {'decision': 'insufficient_pairs', 'cases': {}})
        self.assertEqual(early['10']['decision'], 'reject_regression')

    def test_tampered_archive_verdict_is_reported(self):
        report = paired_report(LOSER)
        report['cases'][1]['status'] = 'improvement'
        self.fixture.round('tampered', 'regression', discovery=report)
        problems = self.build()['checks']['archived_verdict_reproduction_problems']
        prefix = 'runs/01/tampered/campaign/round-01:discovery:'
        self.assertEqual(problems, [prefix + 'stream_all/min_time:0.100: case verdict differs',
                                    prefix + 'overall candidate_for_confirmation != archived regression'])

    def test_pr8_finalists_stay_out_of_campaign_denominators(self):
        self.fixture.round('lose', 'regression', discovery=paired_report(LOSER))
        target = self.root / 'pr8' / 'targets' / 'x' / 'attempt-01'
        put(target / 'upstream' / 'job.json', {}, 2000)
        put(target / 'upstream' / 'ab-000-first.json', {}, 2050)
        put(target / 'upstream' / 'report.json', paired_report(WINNER), 2050)
        put(target / 'confirmation' / 'ab-000-first.json', {}, 2070)
        put(target / 'confirmation' / 'report.json', paired_report(WINNER, discovery=False), 2070)
        state = self.root / 'pr8' / 'state.json'
        put(state, {'status': 'complete', 'targets': {'x': {
            'status': 'candidate_for_confirmation', 'discovery': str(target / 'upstream' / 'report.json'),
            'confirmation': str(target / 'confirmation' / 'report.json')}}}, 2100)
        report = calibration.build_report([self.fixture.supervisor()], state, (10,))
        self.assertEqual(report['calibration']['denominators']['rounds_with_discovery_ab'], 1)
        pr8 = report['pr8_upstream']
        self.assertEqual(pr8['discovery_cases'], {'total': 2, 'improvement': 1, 'regression': 0})
        self.assertEqual(pr8['calibration']['10']['decisions'],
                         {'confirmation:winner:advance': 1, 'discovery:winner:advance': 1})
        self.assertEqual(pr8['targets'][0]['timing']['stages']['ab'], {'seconds': 50})
        self.assertEqual(pr8['targets'][0]['timing']['stages']['oracle']['missing'], 'unavailable')

    def test_cli_output_is_stable_refuses_archive_paths_and_leaves_archive_untouched(self):
        self.fixture.round('win', 'confirmed_for_review', discovery=paired_report(WINNER))
        self.fixture.round('lose', 'regression', discovery=paired_report(LOSER))
        first = self.fixture.supervisor('a.json')
        second = self.fixture.supervisor('b.json')
        before = {p: hashlib.sha256(p.read_bytes()).digest() for p in self.root.rglob('*') if p.is_file()}
        out = Path(self.tmp.name)
        with contextlib.redirect_stdout(io.StringIO()):
            calibration.main(['--supervisor', str(first), '--supervisor', str(second),
                              '--output', str(out / 'one.json')])
            calibration.main(['--supervisor', str(second), '--supervisor', str(first),
                              '--output', str(out / 'two.json')])
        one, two = (out / 'one.json').read_bytes(), (out / 'two.json').read_bytes()
        self.assertEqual(one, two)
        self.assertEqual([r['cell'] for r in json.loads(one)['rounds']], ['packet:lose', 'packet:win'])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            calibration.main(['--supervisor', str(first), '--output', str(self.root / 'report.json')])
        after = {p: hashlib.sha256(p.read_bytes()).digest() for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(before, after)


@unittest.skipUnless((CAMPAIGNS / 'popcnt-pr8-upstream-001' / 'state.json').exists(), 'real archives absent')
class RealArchiveTests(unittest.TestCase):
    """Documented outcomes of the POPCNT campaigns; reads the archives and writes nothing."""

    @classmethod
    def setUpClass(cls):
        cls.report = calibration.build_report(
            [CAMPAIGNS / 'popcnt-family-expanded-002' / 'supervisor.json',
             CAMPAIGNS / 'popcnt-family-continuous-001' / 'supervisor.json'],
            CAMPAIGNS / 'popcnt-pr8-upstream-001' / 'state.json')
        cls.rounds = {r['id']: r for r in cls.report['rounds']}

    def test_archived_verdicts_and_leaders_reproduce(self):
        self.assertEqual(self.report['checks']['archived_verdict_reproduction_problems'], [])
        self.assertEqual(self.report['checks']['leaders_without_confirmed_attempt'], [])
        self.assertEqual(self.report['pr8_upstream']['discovery_cases'],
                         {'total': 64, 'improvement': 15, 'regression': 0})

    def test_documented_skx_x16_round_cost(self):
        timing = self.rounds['popcnt-family-research-001/runs/01/avx512skx-x16-int32/campaign/round-01']['timing']
        self.assertAlmostEqual(timing['evaluation_seconds'] / 60, 29, delta=1.5)
        self.assertAlmostEqual(timing['measurement_seconds'] / 60, 24, delta=1.5)

    def test_known_winners_are_never_rejected_and_avx2_x8_losers_are(self):
        for n, profile in self.report['calibration']['profiles'].items():
            self.assertEqual(profile['false_rejection_count'], 0, n)
        avx2_x8 = [r for r in self.report['rounds'] if '/avx2-i32x8-' in r['id'] and r['early']['discovery']]
        self.assertGreaterEqual(len(avx2_x8), 4)
        for item in avx2_x8:
            self.assertEqual(item['verdict'], 'regression')
            self.assertEqual(item['early']['discovery']['10']['decision'], 'reject_regression', item['id'])


if __name__ == '__main__':
    unittest.main()
