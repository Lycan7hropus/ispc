# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import evaluate_batch
from evaluate_queue import save
import run


class BatchTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.output = self.root / 'out'
        self.policy = {'packet_sha256': 'fixture-hash', 'screen': {'pairs': 20}, 'repo': str(self.root)}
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
                      fixture_packet={'sha256': policy['packet_sha256'],
                                      'manifest': {'target': 'test-target', 'cases': ['stream', 'tail']}},
                      **other)
        (out / 'evaluation.json').write_text(json.dumps(result))

    def screen(self, policy, request, worker, out, *, prior_evaluations):
        number = int(request['hypothesis'])
        self.calls.append(('screen', number, len(prior_evaluations)))
        timing = {'cases': [{'name': 'stream', 'ci95': [0.8, 0.9]}]} if number != 4 else None
        self.report(policy, request, out, 'screen', self.statuses[number - 1], screen=timing)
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

    def test_staged_batch_prepares_all_candidates_before_timing_and_reuses_receipts(self):
        def prepare(policy, request, worker, out, *, prior_evaluations):
            number = int(request['hypothesis'])
            self.calls.append(('prepare', number, len(prior_evaluations)))
            self.report(policy, request, out, 'screen_preparation', 'prepared')
            (out / 'evaluation.json').replace(out / 'preparation.json')
            binary = out / 'candidate-contexts/builtin-contexts'
            binary.parent.mkdir()
            binary.touch()
            return json.loads((out / 'preparation.json').read_bytes())

        def time_screen(policy, request, worker, out, *, aa_retries, timing_gate):
            if (out / 'evaluation.json').exists():
                return
            with timing_gate():
                self.calls.append(('time', int(request['hypothesis']), aa_retries))
                preparation = json.loads((out / 'preparation.json').read_bytes())
                save(out / 'evaluation.json', dict(preparation, phase='screen', status='screen_pass'))

        from contextlib import contextmanager

        gates = []

        @contextmanager
        def gate(phase, number):
            gates.append((phase, number))
            yield

        with (patch('evaluate.prepare_screen', side_effect=prepare),
              patch('evaluate.time_prepared_screen', side_effect=time_screen)):
            self.invoke(prepare_all=True, prepare_only=True, aa_retries=1, measure_gate=gate)
            options = dict(prepare_all=True, screen_only=True, aa_retries=1, measure_gate=gate)
            screens = self.invoke(**options)
            self.assertEqual(self.invoke(**options), screens)
            self.assertEqual(self.calls, [('prepare', n, n - 1) for n in range(1, 5)]
                             + [('time', n, 1) for n in range(1, 5)])
            self.assertEqual(gates, [('prepare', n) for n in range(1, 5)] + [('screen', n) for n in range(1, 5)])

    def agent_response(self, response):
        def respond(database, run_id, action, job, context):
            self.assertEqual(len([call for call in self.calls if call[0] == 'screen']), 4)
            self.assertIn('"eligible": [1, 2, 3]', job.task.read_text())
            self.assertIn('"ci95": [0.8, 0.9]', job.task.read_text())
            fields = json.loads(job.response_schema.read_bytes())['$defs']['Experiment']['properties']
            self.assertEqual(fields['evidence_case']['enum'], ['stream'])
            self.assertEqual(fields['test_case']['enum'], ['stream', 'tail'])
            artifact = self.root / 'response.json'
            save(artifact, response)
            return dict(status='received', artifact=str(artifact), artifact_sha256=run.sha256(artifact))
        return patch('batch_review.deliver', side_effect=respond)

    def test_auto_review_retains_followups_and_orders_confirmation_on_resume(self):
        experiment = dict(candidate_id=2, evidence_case='stream', test_case='tail',
                          change='Compare two independent accumulators', expected_effect='Shorter dependency',
                          falsifier='No improvement in stream')
        with self.agent_response(dict(priority=[2], findings=['Check candidate 2 stream'],
                                      next_experiments=[experiment])) as agent:
            result = self.invoke(screen_only=True, auto_review=True)
            self.assertEqual(result['analysis']['review']['next_experiments'], [experiment])
            self.assertFalse((self.output / 'selection.json').exists())
            result = self.invoke()
            self.assertEqual(result['selection']['confirm'], [2, 1])
            self.assertEqual(self.invoke(auto_review=True)['selection'], result['selection'])
            agent.assert_called_once()
        self.assertEqual(self.calls[-2:], [('confirm', 2), ('confirm', 1)])

    def test_auto_review_rejects_priority_for_unqualified_candidate(self):
        with self.agent_response(dict(priority=[4], findings=[], next_experiments=[])):
            result = self.invoke(auto_review=True)
        self.assertEqual(result['analysis']['status'], 'invalid_review')
        self.assertEqual(result['selection']['confirm'], [1, 3])

    def test_auto_review_rejects_followup_without_observed_evidence(self):
        experiment = dict(candidate_id=4, evidence_case='stream', test_case='stream',
                          change='Simplify', expected_effect='Improve', falsifier='Still slow')
        with self.agent_response(dict(priority=[2], findings=[], next_experiments=[experiment])):
            result = self.invoke(auto_review=True)
        self.assertEqual(result['analysis']['status'], 'invalid_review')
        self.assertEqual(result['selection']['confirm'], [1, 3])

    def test_unavailable_reviewer_uses_runner_order(self):
        with patch('batch_review.deliver', return_value={'status': 'provider_quota'}) as agent:
            result = self.invoke(auto_review=True)
            self.assertEqual(result['analysis']['status'], 'review_unavailable')
            self.assertEqual(result['selection']['confirm'], [1, 3])
            self.assertEqual(self.invoke(auto_review=True), result)
            agent.assert_called_once()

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
