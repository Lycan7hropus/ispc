#!/usr/bin/env python3
# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Screen and confirmation stages against a simulated toolchain and timing protocol.

Commands and paired timing are faked at the process boundary; the worker
checkout, fixture files, hashes and reports are real files.
"""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import evaluate

CASES = sorted(['chain_all/min_time:0.100', 'stream_all/min_time:0.100', 'control_int32/min_time:0.100'])
MANIFEST = dict(target='avx2-i32x8', cases=CASES, discovery_cases=CASES,
                allowed_paths=[evaluate.ALLOWED[0]], functional_globs=['popcnt*.ispc'])
SCREEN = dict(pairs=20, cases=['chain_all/min_time:0.100', 'stream_all/min_time:0.100'])


def policy(**changes):
    value = dict(repo='/repo', llvm='/llvm', cache='/cache', baseline_revision='a' * 40, type='int64',
                 cpu=min(os.sched_getaffinity(0)), runs=3, repetitions=2, jobs=1, timeout=60,
                 min_gain=.03, max_regression=.02, packet='/packet/packet.json', packet_sha256='b' * 64,
                 protocol='paired', pairs=40, layout_pad=48, screen=SCREEN)
    value.update(changes)
    return {key: item for key, item in value.items() if item is not None}


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def row(name, status='inconclusive', ci=(0.9, 1.1)):
    return dict(name=name, status=status, control=name.startswith('control_'),
                trimmed_mean_ratio=sum(ci) / 2, ci95=list(ci))


class Lab:
    """One worker checkout plus fake compile, oracle and timing behavior."""

    def __init__(self, root, *, caller='changed', oracle_ok=True, timing=('candidate_for_confirmation',)):
        self.root, self.caller, self.oracle_ok = root, caller, oracle_ok
        self.timing = list(timing)
        self.events, self.timed_binaries, self.jobs = [], [], []
        self.home, self.source, self.build = root / 'worker', root / 'worker/source', root / 'worker/build'
        (self.source / 'builtins').mkdir(parents=True)
        (self.source / evaluate.ALLOWED[0]).write_bytes(b'baseline\n')
        (self.build / 'bin').mkdir(parents=True)
        (self.build / 'CMakeCache.txt').write_text('fixed config')
        library = self.build / evaluate.LIBRARY
        library.parent.mkdir(parents=True)
        library.write_bytes(b'libbenchmark')
        self.identity = dict(repo='/repo', revision='a' * 40)
        (self.home / 'worker.json').write_text(json.dumps(self.identity))
        (self.home / 'baseline-ispc').write_bytes(b'baseline compiler')
        (self.home / 'baseline.json').write_text(json.dumps(dict(
            ispc_sha256=digest(self.home / 'baseline-ispc'), lit_failures=[],
            cmake_cache_sha256=digest(self.build / 'CMakeCache.txt'))))
        self.patch = root / 'submitted.patch'
        self.patch.write_text('candidate patch\n')
        self.request = dict(hypothesis='fewer instructions', patch=str(self.patch))

    def evaluation(self, out, frozen_policy=None):
        """An initialized Evaluation without the toolchain probes of Evaluation.initialize."""
        instance = evaluate.Evaluation.__new__(evaluate.Evaluation)
        instance.out = out
        out.mkdir()
        instance.policy, instance.request = frozen_policy or policy(), self.request
        instance.packet = dict(manifest=MANIFEST, sha256='b' * 64)
        instance.target, instance.gate = 'avx2-i32x8', None
        instance.home, instance.source, instance.build = self.home, self.source, self.build
        instance.repo, instance.llvm, instance.tools = Path('/repo'), Path('/llvm'), out / 'evaluator'
        instance.identity, instance.paths, instance.originals = self.identity, [evaluate.ALLOWED[0]], {}
        instance.patch = out / 'candidate.patch'
        instance.patch.write_bytes(self.patch.read_bytes())
        instance.prior_evaluations = ()
        instance.report = dict(status='failed', policy=instance.policy, request=self.request,
                               patch_sha256=digest(instance.patch), toolchain={'clang': 'c' * 64},
                               shared_libraries={}, evaluator_sha256={'evaluate.py': 'd' * 64},
                               worker=str(self.home), fixture_packet=dict(sha256='b' * 64, manifest=MANIFEST),
                               commands=[], steps=[])
        return instance

    def git(self, instance, *args, cwd=None):
        answers = {('rev-parse', 'HEAD'): 'a' * 40, ('diff', '--name-only'): evaluate.ALLOWED[0]}
        if args[0] == 'status':
            changed = (self.source / evaluate.ALLOWED[0]).read_bytes() != b'baseline\n'
            return ' M ' + evaluate.ALLOWED[0] if changed else ''
        return answers.get(args, '')

    def stage(self, instance, label, argv, cwd=None, timeout=None, environment=None):
        self.events.append(label)
        instance.report['steps'].append(label)
        argv = [str(value) for value in argv]
        if label == 'patch-apply':
            (self.source / evaluate.ALLOWED[0]).write_bytes(b'candidate\n')
        elif label == 'candidate-build':
            (self.build / 'bin/ispc').write_bytes(b'candidate compiler')
        elif label.endswith('-fixture'):
            self.events.append(label + (':compile-only' if '--compile-only' in argv else ':full'))
            side = label.split('-')[0]
            validation = Path(argv[argv.index('--validation') + 1])
            contexts = Path(argv[argv.index('--contexts') + 1])
            for directory in (validation, contexts):
                directory.mkdir()
            (validation / 'validate-builtin').write_text(side + ' oracle')
            (validation / 'fixture.json').write_text(json.dumps(dict(
                library_sha256=digest(self.build / evaluate.LIBRARY), commands=[])))
            for name in ('contexts.ispc', 'contexts.cpp'):
                (contexts / name).write_text('frozen harness')
            (contexts / 'contexts.o').write_text(side + ' object')
            emitted = 'baseline' if side == 'baseline' or self.caller == 'same' else self.caller
            (contexts / 'contexts.s').write_text(emitted + ' caller')
            (contexts / 'builtin-contexts').write_text(emitted + ' benchmark')
        elif label == 'candidate-oracle-run' and not self.oracle_ok:
            raise subprocess.CalledProcessError(1, argv)
        elif label.endswith('-preflight'):
            (instance.out / f'{label}.log').write_text('\n'.join(CASES) + '\n')
        elif label.endswith('-inventory'):
            cases = re.fullmatch(r'--benchmark_filter=\^\((.*)\)\$', argv[-1]).group(1).split('|')
            (instance.out / f'{label}.log').write_text('\n'.join(c.replace('\\', '') for c in cases) + '\n')
        elif label.endswith('-emission'):
            Path(argv[-1]).write_bytes(Path(argv[-2]).read_bytes())

    def experiment(self, job, directory, thresholds=None):
        self.events.append('timing')
        self.jobs.append(job)
        self.timed_binaries.append((job['baseline'], job['candidate']))
        status = self.timing.pop(0)
        rows = [row(case, 'improvement' if status == 'candidate_for_confirmation' and 'chain' in case else
                    'regression' if status == 'regression' and 'chain' in case else 'inconclusive')
                for case in job['expected_cases']]
        result = dict(status=status, measurement_cpu=job['cpu'], cases=rows,
                      aa_gate={'passed': status != 'aa_gate_failed'})
        if thresholds is None:
            result['thresholds'] = {case: dict(gain=.03, regression=.02) for case in job['expected_cases']}
        return result

    def layout(self, instance):
        binary = instance.out / 'layout'
        binary.write_bytes(b'layout control')
        return binary

    def patched(self):
        cls = evaluate.Evaluation
        return [mock.patch.object(cls, 'stage', autospec=True, side_effect=self.stage),
                mock.patch.object(cls, 'git', autospec=True, side_effect=self.git),
                mock.patch.object(cls, 'layout_binary', autospec=True, side_effect=self.layout),
                # The shared host lock is real on the benchmark host; these tests must not wait on it.
                mock.patch.object(evaluate.runner, 'host_access', return_value=contextlib.nullcontext()),
                mock.patch.object(evaluate.paired, 'experiment', side_effect=self.experiment)]

    def run(self, method, *args, **kwargs):
        patches = self.patched()
        for patch in patches:
            patch.start()
        try:
            return method(*args, **kwargs)
        finally:
            for patch in reversed(patches):
                patch.stop()

    def screened(self, name='screen', frozen_policy=None):
        report = self.run(self.evaluation(self.root / name, frozen_policy).screen)
        return report, self.root / name / 'evaluation.json'


class ScreenTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def assert_restored(self, lab):
        self.assertEqual((lab.source / evaluate.ALLOWED[0]).read_bytes(), b'baseline\n')

    def test_identical_caller_emission_runs_no_candidate_binary_or_timing(self):
        lab = Lab(self.root, caller='same')
        report, path = lab.screened()
        self.assertEqual(report['status'], 'no_material_improvement')
        self.assertNotIn('timing', lab.events)
        self.assertFalse([event for event in lab.events if event.endswith(('-oracle-run', '-preflight'))])
        self.assertEqual(json.loads(path.read_text())['phase'], 'screen')
        self.assert_restored(lab)

    def test_emission_equal_to_prior_attempt_is_a_duplicate_before_any_runtime(self):
        first = Lab(self.root)
        _, prior = first.screened('first')
        lab = Lab.__new__(Lab)
        lab.__dict__.update(first.__dict__, events=[], timing=['candidate_for_confirmation'])
        instance = lab.evaluation(self.root / 'second')
        instance.prior_evaluations = (prior,)
        report = lab.run(instance.screen)
        self.assertEqual(report['status'], 'duplicate_emission')
        self.assertEqual(report['duplicates'], ['prior-1'])
        self.assertNotIn('timing', lab.events)
        self.assertNotIn('candidate-oracle-run', lab.events)

    def test_wrong_output_fails_before_timing_and_restores_source(self):
        lab = Lab(self.root, oracle_ok=False)
        report, path = lab.screened()
        self.assertEqual(report['status'], 'failed')
        self.assertIn('candidate-oracle-run', report['error'])
        self.assertNotIn('timing', lab.events)
        self.assertTrue(json.loads(path.read_text())['finished'])
        self.assert_restored(lab)

    def test_unique_candidate_is_checked_by_the_oracle_before_bounded_timing(self):
        lab = Lab(self.root)
        report, _ = lab.screened()
        self.assertEqual(report['status'], 'screen_pass')
        self.assertLess(lab.events.index('candidate-oracle-run'), lab.events.index('timing'))
        self.assertEqual(lab.events.count('timing'), 1)
        self.assertAlmostEqual(lab.jobs[0]['aa_bound_scale'], (40 / 20) ** 0.5)
        self.assertIn('baseline-fixture:compile-only', lab.events)
        self.assertIn('candidate-fixture:compile-only', lab.events)
        self.assertFalse({'candidate-lit', 'candidate-functional'} & set(lab.events))
        self.assertEqual(sorted(c['name'] for c in report['screen']['cases']), sorted(SCREEN['cases']))
        self.assertTrue(evaluate.REQUIRED_ARTIFACTS <= report['retained_artifacts'].keys())
        self.assert_restored(lab)

    def test_missing_profile_defers_to_confirmation_without_timing(self):
        lab = Lab(self.root)
        report, _ = lab.screened(frozen_policy=policy(screen=None))
        self.assertEqual(report['status'], 'screen_uncertain')
        self.assertEqual(report['screen']['status'], 'deferred')
        self.assertNotIn('timing', lab.events)

    def test_short_screen_regression_and_noisy_baseline_stop_the_candidate(self):
        for timing, expected in (('regression', 'screen_regression'), ('aa_gate_failed', 'deferred_noisy_baseline'),
                                 ('control_moved', 'screen_uncertain')):
            with self.subTest(timing=timing), tempfile.TemporaryDirectory() as directory:
                report, _ = Lab(Path(directory), timing=[timing]).screened()
                self.assertEqual(report['status'], expected)

    def test_inconclusive_screen_rejects_only_when_every_ci_excludes_the_minimum_gain(self):
        def measurement(*cis):
            rows = [row(f'case{index}', ci=ci) for index, ci in enumerate(cis)]
            rows.append(row('control_int32', ci=(0.5, 0.6)))
            return dict(status='no_material_improvement', cases=rows, regression_only_cases=[])
        self.assertEqual(evaluate.screen_disposition(measurement((0.98, 1.01), (0.99, 1.04)), .03),
                         'no_material_improvement')
        self.assertEqual(evaluate.screen_disposition(measurement((0.98, 1.01), (0.95, 1.01)), .03),
                         'screen_uncertain')

    def test_finished_screen_is_returned_without_new_effects(self):
        lab = Lab(self.root)
        report, path = lab.screened()
        with mock.patch.object(evaluate, 'Evaluation', side_effect=AssertionError('reran')):
            again = evaluate.evaluate_screen(policy(), lab.request, 'worker', path.parent)
        self.assertEqual(again, json.loads(path.read_text()))
        unfinished = self.root / 'unfinished'
        unfinished.mkdir()
        (unfinished / 'evaluation.json').write_text(json.dumps(dict(report, finished=False)))
        with self.assertRaisesRegex(ValueError, 'unfinished'):
            evaluate.evaluate_screen(policy(), lab.request, 'worker', unfinished)

    def test_prepared_screen_reuses_checked_files_and_retries_only_noisy_aa(self):
        lab = Lab(self.root, timing=['aa_gate_failed', 'candidate_for_confirmation'])
        instance = lab.evaluation(self.root / 'prepared')
        prepared = lab.run(instance.screen, prepare_only=True)
        self.assertEqual(prepared['status'], 'prepared')
        self.assertIn('candidate-oracle-run', lab.events)
        self.assertNotIn('timing', lab.events)
        self.assert_restored(lab)

        args = policy(), lab.request, 'worker', instance.out
        self.assertEqual(evaluate.prepare_screen(*args), prepared)
        layout = instance.out / prepared['prepared_layout']
        self.assertEqual(prepared['retained_artifacts'][prepared['prepared_layout']], digest(layout))
        lab.events.clear()
        gates = []

        @contextlib.contextmanager
        def timing_gate():
            gates.append('timing')
            yield

        result = lab.run(instance.time_prepared_screen, prepared, [], 0)
        self.assertEqual(result['status'], 'deferred_noisy_baseline')

        def time_again():
            with mock.patch.object(evaluate, 'Evaluation', return_value=instance):
                return evaluate.time_prepared_screen(*args, aa_retries=1, timing_gate=timing_gate)

        final = lab.run(time_again)
        self.assertEqual(final['status'], 'screen_pass')
        self.assertEqual([attempt['status'] for attempt in final['screen_attempts']],
                         ['deferred_noisy_baseline', 'screen_pass'])
        self.assertEqual(lab.events, ['timing', 'timing'])
        self.assertEqual(gates, ['timing'])
        self.assertEqual(len(set(pair['layout_baseline'] for pair in lab.jobs)), 1)
        self.assertEqual(evaluate.time_prepared_screen(*args, aa_retries=1), final)
        self.assertEqual(lab.events, ['timing', 'timing'])

    def test_prepared_screen_refuses_mutated_layout_before_timing(self):
        lab = Lab(self.root)
        instance = lab.evaluation(self.root / 'prepared')
        prepared = lab.run(instance.screen, prepare_only=True)
        (instance.out / prepared['prepared_layout']).write_text('swapped layout')
        with self.assertRaisesRegex(ValueError, 'retained screen artifact changed'):
            lab.run(instance.time_prepared_screen, prepared, [], 0)
        self.assertNotIn('timing', lab.events)

    def test_screen_profile_is_validated_with_the_policy(self):
        evaluate.validate_policy(policy())
        evaluate.validate_policy(policy(screen=None))
        for screen in (dict(pairs=10, cases=SCREEN['cases']), dict(pairs=41, cases=SCREEN['cases']),
                       dict(pairs=20, cases=SCREEN['cases'][:1]), dict(pairs=20, cases=SCREEN['cases'], extra=1)):
            with self.subTest(screen=screen), self.assertRaises(ValueError):
                evaluate.validate_policy(policy(screen=screen))
        with self.assertRaisesRegex(ValueError, 'paired'):
            evaluate.validate_policy(policy(protocol=None, pairs=None, layout_pad=None))


class ConfirmationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def confirm(self, lab, screen_report, name='confirm'):
        instance = lab.evaluation(self.root / name)
        return lab.run(instance.confirm, screen_report), self.root / name / 'evaluation.json'

    def test_confirmation_reuses_verified_screen_binaries_without_rebuilding(self):
        lab = Lab(self.root, timing=['candidate_for_confirmation'] * 3)
        _, screen_report = lab.screened()
        lab.events.clear()
        report, _ = self.confirm(lab, screen_report)
        self.assertEqual(report['status'], 'confirmed_for_review')
        self.assertEqual(report['phase'], 'confirmation')
        self.assertEqual(report['finalist_validation']['status'], 'pending')
        self.assertEqual(lab.events, ['timing', 'timing'])
        screen_dir = str(screen_report.parent)
        self.assertTrue(all(path.startswith(screen_dir) for pair in lab.timed_binaries[1:] for path in pair))
        self.assertEqual(report['screened']['sha256'], digest(screen_report))

    def test_repeat_confirmation_refuses_changed_screen_receipt(self):
        lab = Lab(self.root, timing=['candidate_for_confirmation'] * 3)
        _, screen_report = lab.screened()
        result, confirm_path = self.confirm(lab, screen_report)
        args = result['policy'], result['request'], 'bench', screen_report, confirm_path.parent
        self.assertEqual(evaluate.confirm_screened(*args), result)
        screen_report.write_text(screen_report.read_text() + '\n')
        with self.assertRaisesRegex(ValueError, 'confirmed a different screen report'):
            evaluate.confirm_screened(*args)

    def test_confirmation_refuses_changed_artifacts(self):
        lab = Lab(self.root, timing=['candidate_for_confirmation'] * 3)
        _, screen_report = lab.screened()
        binary = screen_report.parent / 'candidate-contexts/builtin-contexts'
        binary.write_text('swapped benchmark')
        lab.events.clear()
        with self.assertRaisesRegex(ValueError, 'candidate-contexts/builtin-contexts'):
            self.confirm(lab, screen_report)
        persisted = json.loads((self.root / 'confirm/evaluation.json').read_text())
        self.assertEqual(persisted['status'], 'failed')
        self.assertNotIn('timing', lab.events)

    def test_confirmation_refuses_rejected_screen_and_changed_patch(self):
        lab = Lab(self.root, timing=['regression'])
        _, rejected = lab.screened('rejected')
        with self.assertRaisesRegex(ValueError, 'screen_regression cannot proceed'):
            self.confirm(lab, rejected, 'confirm-rejected')
        passing = Lab(self.root / 'pass', timing=['candidate_for_confirmation'] * 3)
        _, screen_report = passing.screened()
        passing.patch.write_text('different patch\n')
        passing.events.clear()
        with self.assertRaisesRegex(ValueError, 'patch_sha256'):
            self.confirm(passing, screen_report, 'confirm-changed')
        self.assertNotIn('timing', passing.events)

    def test_rejected_screen_audit_cannot_enter_production_finalist_path(self):
        lab = Lab(self.root, timing=['regression', 'candidate_for_confirmation', 'candidate_for_confirmation'])
        _, screen = lab.screened('rejected')
        instance = lab.evaluation(self.root / 'audit')
        report = lab.run(instance.confirm, screen, audit_rejected=True)
        self.assertEqual(report['phase'], 'audit')
        self.assertEqual(report['status'], 'confirmed_for_audit')
        self.assertNotIn('finalist_validation', report)
        self.assertEqual(evaluate.confirm_screened(policy(), lab.request, 'worker', screen, instance.out,
                                                   audit_rejected=True), report)
        with self.assertRaisesRegex(ValueError, 'unfinished or different'):
            evaluate.confirm_screened(policy(), lab.request, 'worker', screen, instance.out)

    def test_audit_refuses_rejected_screen_without_a_timed_passing_aa(self):
        lab = Lab(self.root, caller='same')
        _, unchanged = lab.screened('unchanged')
        instance = lab.evaluation(self.root / 'audit')
        with self.assertRaisesRegex(ValueError, 'requires a measured rejected screen'):
            lab.run(instance.confirm, unchanged, audit_rejected=True)
        self.assertNotIn('timing', lab.events)

    def test_confirmation_regression_is_final(self):
        lab = Lab(self.root, timing=['candidate_for_confirmation', 'candidate_for_confirmation', 'regression'])
        _, screen_report = lab.screened()
        report, _ = self.confirm(lab, screen_report)
        self.assertEqual(report['status'], 'regression')
        self.assertNotIn('finalist_validation', report)


class LegacyEntryTests(unittest.TestCase):
    def test_default_cli_runs_the_original_single_attempt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'policy.json').write_text('{}')
            (root / 'request.json').write_text('{}')
            argv = ['evaluate.py', str(root / 'request.json'), '--policy', str(root / 'policy.json'),
                    '--output', str(root / 'out')]
            with mock.patch.object(sys, 'argv', argv), mock.patch.object(evaluate, 'Evaluation') as evaluation, \
                    mock.patch.object(evaluate, 'evaluate_screen') as screen:
                evaluation.return_value.evaluate.return_value = dict(status='confirmed_for_review')
                self.assertEqual(evaluate.main(), 0)
            evaluation.return_value.evaluate.assert_called_once_with()
            screen.assert_not_called()


if __name__ == '__main__':
    unittest.main()
