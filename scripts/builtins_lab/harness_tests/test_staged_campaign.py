# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Staged screen/confirm routing, restart and fault tests with a fake evaluator."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB))

from langgraph.checkpoint.sqlite import SqliteSaver

import campaign_graph
import harness_campaign as campaign
import harness_family
PACKET = LAB / 'packets/popcnt_i64_avx2/packet.json'


class LostController(BaseException):
    pass


def evidence_plan():
    return dict(invariant='The result is the number of set bits in each active lane.',
                counterexample='Input 0x8000000000000000 in just the last active lane yields 1.',
                performance_case=json.loads(PACKET.read_bytes())['cases'][0],
                performance_falsifier='Reject if this caller has no gain over the stable baseline.')


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n')


class FakeEvaluator:
    """Stands in for evaluate.evaluate_screen and evaluate.confirm_screened.

    Statuses are keyed by round number. lose_on_entry raises before the output
    directory exists, lose_before after it exists but before a report, and
    lose_after after the report.
    """

    def __init__(self, screens, confirmations=None, finalists=None):
        self.screens, self.confirmations, self.finalists = screens, confirmations or {}, finalists or {}
        self.calls = []
        self.lose_on_entry, self.lose_before, self.lose_after = set(), set(), set()
        self.mutate = {}

    def run(self, phase, status_by_round, policy, request, out, **extra):
        number = int(out.parent.name.split('-')[1])
        self.calls.append((phase, number))
        if phase in self.lose_on_entry:
            raise LostController()
        out.mkdir()
        if phase in self.lose_before:
            raise LostController()
        report = dict(finished=True, phase=phase, status=status_by_round[number], policy=policy,
                      request=request, patch_sha256=campaign.digest_file(Path(request['patch'])),
                      fixture_packet=dict(sha256=policy['packet_sha256']), **extra)
        report = self.mutate.get(phase, lambda value: value)(report)
        write_json(out / 'evaluation.json', report)
        if phase in self.lose_after:
            raise LostController()
        return report

    def screen(self, policy, request, worker, out, *, prior_evaluations=()):
        return self.run('screen', self.screens, policy, request, out)

    def confirm(self, policy, request, worker, screen_report, out):
        screened = json.loads(screen_report.read_bytes())
        assert screened['status'] in campaign.SCREEN_PROCEEDS, screened['status']
        return self.run('confirmation', self.confirmations, policy, request, out,
                        screened=dict(report=str(screen_report), sha256=campaign.digest_file(screen_report)))

    def finalist(self, policy, request, worker, confirmation, out, *, holdout=None, host_runnable=False):
        confirmation = Path(confirmation)
        assert json.loads(confirmation.read_bytes())['status'] == 'confirmed_for_review'
        return self.run('finalist_validation', self.finalists, policy, request, out,
                        confirmation=dict(report=str(confirmation), sha256=campaign.digest_file(confirmation)),
                        holdout_input=dict(directory=str(holdout) if holdout else None, host_runnable=host_runnable))

    def count(self, phase):
        return sum(1 for name, _ in self.calls if name == phase)


class StagedCampaignTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.patches = {}

    def config(self, root, *, rounds, staged=True, finalist=None):
        policy = dict(repo=str(LAB.parents[1]), llvm=str(root), cache=str(root),
                      baseline_revision='1' * 40, packet=str(PACKET),
                      packet_sha256=campaign.digest_file(PACKET), type='int64',
                      cpu=min(os.sched_getaffinity(0)), runs=3, repetitions=2, min_gain=.03,
                      max_regression=.03, jobs=1, timeout=1)
        write_json(root / 'policy.json', policy)
        (root / 'prompt.txt').write_text('Propose a change for the given packet.')
        config = dict(policy='policy.json', prompt='prompt.txt', worker='independent',
                      rounds=rounds, budget_seconds=60)
        if staged:
            config['staged'] = True
        if finalist is not None:
            config['finalist'] = finalist
        write_json(root / 'config.json', config)
        return root / 'config.json'

    def deliver(self, root):
        def proposal(database, run_id, action, job, context):
            artifact = root / f'proposal-{run_id}.json'
            if not artifact.exists():
                write_json(artifact, dict(hypothesis='test hypothesis',
                                          patch=self.patches.get(int(run_id), f'patch-{run_id}\n'),
                                          evidence_plan=evidence_plan()))
            return dict(status='received', artifact=str(artifact),
                        artifact_sha256=campaign.digest_file(artifact))
        return proposal

    def run_campaign(self, root, evaluator, *, crash_after=None, rounds=3):
        """Run once; crash_after(state) raises LostController right after that campaign.json write."""
        config = root / 'config.json'
        if not config.exists():
            config = self.config(root, rounds=rounds)
        save = campaign.save

        def persist(path, value):
            save(path, value)
            if crash_after and path.name == 'campaign.json' and crash_after(value):
                raise LostController()

        with (patch.object(campaign, 'deliver', side_effect=self.deliver(root)),
              patch.object(campaign, 'save', side_effect=persist),
              patch.object(campaign.evaluate, 'evaluate_screen', evaluator.screen, create=True),
              patch.object(campaign.evaluate, 'confirm_screened', evaluator.confirm, create=True),
              patch.object(campaign.finalist_validation, 'validate_finalist', evaluator.finalist)):
            return campaign.run_campaign(config, root / 'campaign')

    def reference(self):
        return FakeEvaluator({1: 'screen_uncertain', 2: 'screen_regression', 3: 'screen_pass'},
                             {1: 'regression', 3: 'confirmed_for_review'})

    def assert_reference_outcome(self, state, evaluator):
        self.assertEqual(state['status'], 'confirmed_for_review')
        self.assertEqual([row['verdict'] for row in state['rounds']],
                         ['regression', 'screen_regression', 'confirmed_for_review'])
        self.assertEqual([row['screen']['verdict'] for row in state['rounds']],
                         ['screen_uncertain', 'screen_regression', 'screen_pass'])
        self.assertEqual(evaluator.calls, [('screen', 1), ('confirmation', 1), ('screen', 2),
                                           ('screen', 3), ('confirmation', 3)])

    def test_restart_after_each_persisted_stage_repeats_no_effect(self):
        evaluator = self.reference()
        writes = []
        (self.root / 'reference').mkdir()
        state = self.run_campaign(self.root / 'reference', evaluator,
                                  crash_after=lambda value: writes.append(1) and False)
        self.assert_reference_outcome(state, evaluator)
        self.assertGreater(len(writes), 10)
        for boundary in range(1, len(writes) + 1):
            with self.subTest(boundary=boundary):
                root = self.root / f'restart-{boundary}'
                root.mkdir()
                evaluator, seen = self.reference(), []
                with self.assertRaises(LostController):
                    self.run_campaign(root, evaluator,
                                      crash_after=lambda value: seen.append(1) or len(seen) == boundary)
                state = self.run_campaign(root, evaluator)
                self.assert_reference_outcome(state, evaluator)
                self.assertEqual(self.run_campaign(root, evaluator), state)
                self.assertEqual(len(evaluator.calls), 5)

    def test_report_written_before_lost_controller_is_reused(self):
        for phase in ('screen', 'confirmation'):
            with self.subTest(phase=phase):
                root = self.root / phase
                root.mkdir()
                evaluator = FakeEvaluator({1: 'screen_pass'}, {1: 'confirmed_for_review'})
                evaluator.lose_after.add(phase)
                with self.assertRaises(LostController):
                    self.run_campaign(root, evaluator, rounds=1)
                evaluator.lose_after.clear()
                state = self.run_campaign(root, evaluator, rounds=1)
                self.assertEqual(state['status'], 'confirmed_for_review')
                self.assertEqual(evaluator.calls, [('screen', 1), ('confirmation', 1)])

    def test_lost_dispatch_without_report_fails_closed(self):
        for phase, point in [(phase, point) for phase in ('screen', 'confirmation')
                             for point in ('lose_on_entry', 'lose_before')]:
            with self.subTest(phase=phase, point=point):
                root = self.root / f'{phase}-{point}'
                root.mkdir()
                evaluator = FakeEvaluator({1: 'screen_pass'}, {1: 'confirmed_for_review'})
                getattr(evaluator, point).add(phase)
                with self.assertRaises(LostController):
                    self.run_campaign(root, evaluator, rounds=1)
                getattr(evaluator, point).clear()
                state = self.run_campaign(root, evaluator, rounds=1)
                self.assertEqual(state['status'], 'dispatch_unverified')
                self.assertEqual(evaluator.count(phase), 1)
                self.assertNotEqual(state['status'], 'confirmed_for_review')

    def test_confirmed_winner_promotes_through_family_helper(self):
        repo = self.root / 'repo'
        repo.mkdir()

        def git(*args):
            return subprocess.check_output(['git', '-C', str(repo), *args], text=True).strip()

        git('init', '-q')
        git('config', 'user.name', 'Harness Test')
        git('config', 'user.email', 'harness@example.invalid')
        (repo / 'builtin.ispc').write_text('return popcnt(x);\n')
        git('add', 'builtin.ispc')
        git('commit', '-q', '-m', 'baseline')
        baseline = git('rev-parse', 'HEAD')
        (repo / 'builtin.ispc').write_text('return fast_popcnt(x);\n')
        self.patches[1] = git('diff') + '\n'
        git('checkout', '-q', '--', 'builtin.ispc')
        evaluator = FakeEvaluator({1: 'screen_pass'}, {1: 'confirmed_for_review'})
        state = self.run_campaign(self.root, evaluator, rounds=1)
        self.assertEqual(state['status'], 'confirmed_for_review')
        self.assertEqual(Path(state['evidence']).parent.name, 'confirmation')
        head = harness_family.promote(repo, baseline, state['rounds'][-1])
        self.assertEqual(git('rev-parse', 'HEAD^'), baseline)
        self.assertEqual((repo / 'builtin.ispc').read_text(), 'return fast_popcnt(x);\n')
        self.assertEqual(harness_family.promote(repo, baseline, state['rounds'][-1]), head)

    def test_negative_routes_never_promote(self):
        cases = (
            # screen status, confirmation status, campaign status after one round
            ('screen_regression', None, 'round_limit'),
            ('duplicate_emission', None, 'round_limit'),
            ('no_material_improvement', None, 'round_limit'),
            ('failed', None, 'evaluation_failed'),
            ('deferred_noisy_baseline', None, 'deferred'),
            ('screen_uncertain', 'deferred_noisy_baseline', 'deferred'),
            ('screen_pass', 'aa_gate_failed', 'deferred'),
            ('screen_pass', 'regression', 'round_limit'),
            ('screen_pass', 'failed', 'evaluation_failed'),
        )
        for screened, confirmed, status in cases:
            with self.subTest(screen=screened, confirmation=confirmed):
                root = self.root / f'{screened}-{confirmed}'
                root.mkdir()
                evaluator = FakeEvaluator({1: screened}, {1: confirmed})
                state = self.run_campaign(root, evaluator, rounds=1)
                self.assertEqual(state['status'], status)
                self.assertEqual(evaluator.count('confirmation'), int(confirmed is not None))
                self.assertEqual(state['rounds'][0]['verdict'], confirmed or screened)

    def test_corrupt_receipt_identity_fails_closed(self):
        other_policy = lambda report: dict(report, policy=dict(report['policy'], baseline_revision='2' * 40))
        cases = (
            ('screen', lambda report: dict(report, patch_sha256='0' * 64)),
            ('screen', other_policy),
            ('screen', lambda report: dict(report, fixture_packet=dict(sha256='0' * 64))),
            ('screen', lambda report: dict(report, phase='confirmation')),
            ('screen', lambda report: dict(report, status='confirmed_for_review')),
            ('confirmation', other_policy),
            ('confirmation', lambda report: dict(report, phase='screen')),
            ('confirmation', lambda report: dict(report, status='screen_pass')),
            ('confirmation', lambda report: dict(report, screened=dict(report['screened'], sha256='0' * 64))),
            ('confirmation', lambda report: dict(report, screened={})),
            ('confirmation', lambda report: dict(report, screened=dict(report['screened'], report='other.json'))),
        )
        for index, (phase, mutate) in enumerate(cases):
            with self.subTest(case=index, phase=phase):
                root = self.root / str(index)
                root.mkdir()
                evaluator = FakeEvaluator({1: 'screen_pass'}, {1: 'confirmed_for_review'})
                evaluator.mutate[phase] = mutate
                for _ in range(2):
                    with self.assertRaisesRegex(ValueError, 'disagrees'):
                        self.run_campaign(root, evaluator, rounds=1)
                self.assertEqual(evaluator.count('confirmation'), int(phase == 'confirmation'))
                self.assertEqual(len(evaluator.calls), 1 + int(phase == 'confirmation'))

    def test_changed_screen_report_blocks_confirmation(self):
        evaluator = FakeEvaluator({1: 'screen_pass'}, {1: 'confirmed_for_review'})
        with self.assertRaises(LostController):
            self.run_campaign(self.root, evaluator, rounds=1,
                              crash_after=lambda value: bool(value['rounds']) and 'screen' in value['rounds'][-1])
        report = Path(json.loads((self.root / 'campaign/campaign.json').read_bytes())['rounds'][0]['screen']['report'])
        write_json(report, dict(json.loads(report.read_bytes()), status='screen_uncertain'))
        with self.assertRaisesRegex(ValueError, 'retained evaluation report changed'):
            self.run_campaign(self.root, evaluator, rounds=1)
        self.assertEqual(evaluator.calls, [('screen', 1)])

    def test_single_stage_config_keeps_original_evaluator(self):
        self.config(self.root, rounds=1, staged=False)
        evaluations = []

        class Evaluator:
            def __init__(self, policy, request, worker, output):
                self.policy, self.request, self.output = policy, request, output

            def evaluate(self):
                evaluations.append(self.output)
                self.output.mkdir()
                write_json(self.output / 'evaluation.json', dict(
                    finished=True, status='regression', policy=self.policy, request=self.request,
                    patch_sha256=campaign.digest_file(Path(self.request['patch']))))

        screened = FakeEvaluator({})
        with patch.object(campaign.evaluate, 'Evaluation', Evaluator):
            state = self.run_campaign(self.root, screened, rounds=1)
        self.assertEqual(state['status'], 'round_limit')
        self.assertEqual(screened.calls, [])
        self.assertEqual([path.name for path in evaluations], ['evaluation'])
        self.assertNotIn('screen', state['rounds'][0])
        self.assertEqual(state['rounds'][0]['actions'], ['request_proposal'])

    def test_staged_config_requires_staged_evaluator(self):
        config = self.config(self.root, rounds=1)
        legacy = types.ModuleType('evaluate')
        vars(legacy).update((name, value) for name, value in vars(campaign.evaluate).items()
                            if name not in ('evaluate_screen', 'confirm_screened'))
        with (patch.object(campaign, 'deliver') as provider, patch.object(campaign, 'evaluate', legacy)):
            with self.assertRaisesRegex(ValueError, 'staged campaigns require'):
                campaign.run_campaign(config, self.root / 'campaign')
            provider.assert_not_called()
        self.assertFalse((self.root / 'campaign').exists())


class FinalistStageTests(StagedCampaignTests):
    """The finalist stage runs once per confirmed winner and only when configured."""

    def run_campaign(self, root, evaluator, *, crash_after=None, rounds=3):
        if not (root / 'config.json').exists():
            self.config(root, rounds=rounds, finalist={})
        return super().run_campaign(root, evaluator, crash_after=crash_after, rounds=rounds)

    def reference(self):
        return FakeEvaluator({1: 'screen_pass', 2: 'screen_regression', 3: 'screen_pass'},
                             {1: 'confirmed_for_review', 3: 'confirmed_for_review'},
                             {1: 'finalist_rejected', 3: 'validated_for_review'})

    def assert_reference_outcome(self, state, evaluator):
        self.assertEqual(state['status'], 'validated_for_review')
        self.assertEqual([row['verdict'] for row in state['rounds']],
                         ['finalist_rejected', 'screen_regression', 'validated_for_review'])
        self.assertEqual(Path(state['rounds'][2]['finalist']['report']).parent.name, 'finalist')
        self.assertEqual(Path(state['evidence']).parent.name, 'confirmation')
        self.assertEqual(evaluator.calls, [('screen', 1), ('confirmation', 1), ('finalist_validation', 1),
                                           ('screen', 2), ('screen', 3), ('confirmation', 3),
                                           ('finalist_validation', 3)])

    def test_restart_after_each_persisted_stage_repeats_no_effect(self):
        evaluator = self.reference()
        writes = []
        (self.root / 'reference').mkdir()
        state = self.run_campaign(self.root / 'reference', evaluator,
                                  crash_after=lambda value: writes.append(1) and False)
        self.assert_reference_outcome(state, evaluator)
        for boundary in range(1, len(writes) + 1):
            with self.subTest(boundary=boundary):
                root = self.root / f'restart-{boundary}'
                root.mkdir()
                evaluator, seen = self.reference(), []
                with self.assertRaises(LostController):
                    self.run_campaign(root, evaluator,
                                      crash_after=lambda value: seen.append(1) or len(seen) == boundary)
                state = self.run_campaign(root, evaluator)
                self.assert_reference_outcome(state, evaluator)
                self.assertEqual(self.run_campaign(root, evaluator), state)

    def test_finalist_statuses_route(self):
        for status, campaign_status in (('validated_for_review', 'validated_for_review'),
                                        ('holdout_pending', 'holdout_pending'),
                                        ('finalist_rejected', 'round_limit'),
                                        ('failed', 'evaluation_failed')):
            with self.subTest(status=status):
                root = self.root / status
                root.mkdir()
                evaluator = FakeEvaluator({1: 'screen_pass'}, {1: 'confirmed_for_review'}, {1: status})
                state = self.run_campaign(root, evaluator, rounds=1)
                self.assertEqual(state['status'], campaign_status)
                self.assertEqual(state['rounds'][0]['finalist']['verdict'], status)
                self.assertEqual(evaluator.count('finalist_validation'), 1)
                self.assertTrue(campaign_status != 'validated_for_review' or status in campaign.PROMOTABLE)
        self.assertNotIn('finalist_rejected', campaign.PROMOTABLE)

    def test_non_winners_skip_the_finalist_stage(self):
        evaluator = FakeEvaluator({1: 'screen_pass', 2: 'screen_regression'}, {1: 'regression'})
        state = self.run_campaign(self.root, evaluator, rounds=2)
        self.assertEqual(state['status'], 'round_limit')
        self.assertEqual(evaluator.count('finalist_validation'), 0)

    def test_lost_finalist_dispatch_fails_closed(self):
        for point in ('lose_on_entry', 'lose_before'):
            with self.subTest(point=point):
                root = self.root / point
                root.mkdir()
                evaluator = FakeEvaluator({1: 'screen_pass'}, {1: 'confirmed_for_review'}, {1: 'validated_for_review'})
                getattr(evaluator, point).add('finalist_validation')
                with self.assertRaises(LostController):
                    self.run_campaign(root, evaluator, rounds=1)
                getattr(evaluator, point).clear()
                state = self.run_campaign(root, evaluator, rounds=1)
                self.assertEqual(state['status'], 'dispatch_unverified')
                self.assertEqual(evaluator.count('finalist_validation'), 1)

    def test_corrupt_finalist_receipt_fails_closed(self):
        cases = (lambda report: dict(report, phase='confirmation'),
                 lambda report: dict(report, status='confirmed_for_review'),
                 lambda report: dict(report, confirmation=dict(report['confirmation'], sha256='0' * 64)),
                 lambda report: dict(report, patch_sha256='0' * 64))
        for index, mutate in enumerate(cases):
            with self.subTest(case=index):
                root = self.root / str(index)
                root.mkdir()
                evaluator = FakeEvaluator({1: 'screen_pass'}, {1: 'confirmed_for_review'}, {1: 'validated_for_review'})
                evaluator.mutate['finalist_validation'] = mutate
                for _ in range(2):
                    with self.assertRaisesRegex(ValueError, 'disagrees'):
                        self.run_campaign(root, evaluator, rounds=1)
                self.assertEqual(evaluator.count('finalist_validation'), 1)

    def test_finalist_requires_staged_campaign(self):
        config = self.config(self.root, rounds=1, staged=False, finalist={})
        with patch.object(campaign, 'deliver') as provider:
            with self.assertRaisesRegex(ValueError, 'requires a staged campaign'):
                campaign.run_campaign(config, self.root / 'campaign')
            provider.assert_not_called()

    # Inherited cases that assume no finalist stage.
    test_report_written_before_lost_controller_is_reused = None
    test_lost_dispatch_without_report_fails_closed = None
    test_confirmed_winner_promotes_through_family_helper = None
    test_corrupt_receipt_identity_fails_closed = None
    test_single_stage_config_keeps_original_evaluator = None
    test_staged_config_requires_staged_evaluator = None
    test_negative_routes_never_promote = None
    test_changed_screen_report_blocks_confirmation = None


class GraphRoutingTests(unittest.TestCase):
    def route(self, routes, confirm=True, checkpoint=None):
        calls, routes = [], list(routes)

        def stage(name, result):
            def run():
                calls.append(name)
                return result() if callable(result) else result
            return run

        campaign_graph.run_rounds(
            prepare=stage('prepare', lambda: len(calls) < 12), propose=stage('propose', True),
            evaluate=stage('evaluate', lambda: routes.pop(0)), decide=stage('decide', True),
            confirm=stage('confirm', True) if confirm else None, round_limit=4, checkpointer=checkpoint)
        return calls

    def test_screen_routes_to_confirmation_or_decision(self):
        self.assertEqual(self.route(['confirm', 'decide', False]), [
            'prepare', 'propose', 'evaluate', 'confirm', 'decide',
            'prepare', 'propose', 'evaluate', 'decide',
            'prepare', 'propose', 'evaluate'])

    def test_validate_runs_between_confirm_and_decide(self):
        calls, routes = [], ['confirm', 'decide', False]

        def stage(name, result):
            def run():
                calls.append(name)
                return result() if callable(result) else result
            return run

        campaign_graph.run_rounds(
            prepare=stage('prepare', True), propose=stage('propose', True),
            evaluate=stage('evaluate', lambda: routes.pop(0)), decide=stage('decide', True),
            confirm=stage('confirm', True), validate=stage('validate', True), round_limit=4)
        self.assertEqual(calls, ['prepare', 'propose', 'evaluate', 'confirm', 'validate', 'decide',
                                 'prepare', 'propose', 'evaluate', 'decide',
                                 'prepare', 'propose', 'evaluate'])
        with self.assertRaisesRegex(ValueError, 'requires a confirmation stage'):
            campaign_graph.run_rounds(prepare=lambda: True, propose=lambda: True, evaluate=lambda: True,
                                      decide=lambda: True, validate=lambda: True, round_limit=1)

    def test_single_stage_graph_is_unchanged(self):
        self.assertEqual(self.route([True, False], confirm=False), [
            'prepare', 'propose', 'evaluate', 'decide', 'prepare', 'propose', 'evaluate'])

    def test_checkpoint_resumes_at_pending_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp, SqliteSaver.from_conn_string(str(Path(tmp) / 'g.sqlite')) as saver:
            confirm = MagicMock(side_effect=[LostController(), False])
            evaluate = MagicMock(return_value='confirm')
            arguments = dict(prepare=lambda: True, propose=lambda: True, evaluate=evaluate,
                             decide=lambda: True, confirm=confirm, round_limit=2, checkpointer=saver)
            with self.assertRaises(LostController):
                campaign_graph.run_rounds(**arguments)
            campaign_graph.run_rounds(**arguments)
            self.assertEqual(evaluate.call_count, 1)
            self.assertEqual(confirm.call_count, 2)


if __name__ == '__main__':
    unittest.main()
