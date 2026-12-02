# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import evaluate_batch
import run


class BatchTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.output = self.root / 'out'
        self.policy = {'packet_sha256': 'fixture-hash', 'screen': {'pairs': 20}}
        self.requests = []
        self.calls = []
        self.statuses = ['screen_pass', 'screen_uncertain', 'screen_pass', 'deferred_noisy_baseline']
        for number in range(1, 5):
            candidate = self.root / f'candidate-{number}.patch'
            candidate.write_text(f'patch {number}')
            request = self.root / f'{number}.json'
            request.write_text(json.dumps({'patch': str(candidate), 'hypothesis': str(number)}))
            self.requests.append(request)
        self.enterContext(patch('evaluate.validate_policy'))
        self.enterContext(patch('evaluate.evaluate_screen', side_effect=self.screen))
        self.enterContext(patch('evaluate.confirm_screened', side_effect=self.confirm))

    def report(self, policy, request, out, phase, status, **other):
        out.mkdir(parents=True)
        result = dict(phase=phase, policy=policy, request=request, status=status, finished=True,
                      patch_sha256=run.sha256(Path(request['patch'])),
                      fixture_packet={'sha256': policy['packet_sha256']}, **other)
        (out / 'evaluation.json').write_text(json.dumps(result))

    def screen(self, policy, request, worker, out, *, prior_evaluations):
        number = int(request['hypothesis'])
        self.calls.append(('screen', number, len(prior_evaluations)))
        self.report(policy, request, out, 'screen', self.statuses[number - 1])
        binary = out / 'candidate-contexts/builtin-contexts'
        binary.parent.mkdir()
        binary.touch()

    def confirm(self, policy, request, worker, source, out):
        existing = evaluate_batch.evaluate.finished_report(out, 'confirmation', policy, request)
        if existing:
            return existing
        self.calls.append(('confirm', int(request['hypothesis'])))
        self.report(policy, request, out, 'confirmation', 'confirmed_for_review',
                    screened={'report': str(source), 'sha256': run.sha256(source)})

    def invoke(self, **options):
        return evaluate_batch.run_batch(self.policy, self.requests, 'worker', self.output,
                                        limit=2, **options)

    def review(self, ids, digest=None):
        path = self.root / 'review.json'
        path.write_text(json.dumps(dict(priority=ids, screens_sha256=digest or
                                        run.sha256(self.output / 'screens.json'))))
        return path

    def test_screens_before_confirmation_and_reuses_finished_reports(self):
        self.invoke(screen_only=True)
        self.assertEqual(self.calls, [('screen', n, n - 1) for n in range(1, 5)])
        self.assertFalse((self.output / 'selection.json').exists())
        result = self.invoke(review=self.review([2]))
        self.assertEqual(result['selection']['confirm'], [2, 1])
        self.assertEqual(result['selection']['deferred'], [3])
        self.assertEqual(self.calls[-2:], [('confirm', 2), ('confirm', 1)])
        self.assertEqual(self.invoke(), result)
        self.assertEqual(len(self.calls), 6)

    def test_preserves_budget_when_auditing(self):
        result = self.invoke(audit_slots=1)
        selection = result['selection']
        self.assertEqual(selection['confirm'][0], 1)
        self.assertEqual(len(selection['confirm']), 2)
        self.assertCountEqual(selection['audit'] + selection['deferred'], [2, 3])
        self.assertEqual(self.invoke(audit_slots=1), result)

    def test_review_cannot_bypass_screen_or_reuse_stale_data(self):
        self.invoke(screen_only=True)
        with self.assertRaisesRegex(ValueError, 'current screens digest'):
            self.invoke(review=self.review([1], digest='old'))
        with self.assertRaisesRegex(ValueError, 'eligible candidate IDs'):
            self.invoke(review=self.review([4]))
        self.assertEqual(len(self.calls), 4)

    def test_changed_patch_is_refused_before_any_new_work(self):
        self.invoke(screen_only=True)
        (self.root / 'candidate-2.patch').write_text('different patch')
        with self.assertRaisesRegex(ValueError, 'differs from the frozen batch'):
            self.invoke()
        self.assertEqual(len(self.calls), 4)

    def test_incomplete_measurement_is_not_replayed(self):
        (self.output / 'candidate-01/screen').mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, 'disagrees with the frozen batch'):
            self.invoke()
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
