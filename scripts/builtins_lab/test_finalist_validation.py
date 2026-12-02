#!/usr/bin/env python3
# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Finalist validation against the simulated toolchain of test_evaluate_stages.

Commands are faked at the process boundary. The worker checkout, retained
screen artifacts, reports and the sealed holdout ledger are real files; the
holdout driver itself is replaced by a fake runner (simulated, not compiled).
"""
import json
from pathlib import Path
import subprocess
import tempfile
import types
import unittest
from unittest import mock

import evaluate
import finalist_validation as finalist
import popcnt_holdout
from test_evaluate_stages import Lab, digest, policy


class FinalistLab(Lab):
    def __init__(self, root, *, lit=(), known_lit=(), functional_ok=True):
        super().__init__(root, timing=['candidate_for_confirmation'] * 3)
        self.lit, self.functional_ok = list(lit), functional_ok
        tests = self.source / 'tests/func-tests'
        tests.mkdir(parents=True)
        (tests / 'popcnt-1.ispc').write_text('functional test\n')
        baseline = json.loads((self.home / 'baseline.json').read_text())
        baseline['lit_failures'] = list(known_lit)
        (self.home / 'baseline.json').write_text(json.dumps(baseline))

    def stage(self, instance, label, argv, cwd=None, timeout=None, environment=None):
        super().stage(instance, label, argv, cwd, timeout, environment)
        if label == 'candidate-lit':
            lines = [f'FAIL: ispc :: {name}' for name in self.lit] + ['Testing Time: 1.0s']
            lines += [f'  Failed: {len(self.lit)}'] if self.lit else []
            (instance.out / f'{label}.log').write_text('\n'.join(lines) + '\n')
            if self.lit:
                raise subprocess.CalledProcessError(1, argv)
        elif label == 'candidate-functional' and not self.functional_ok:
            raise subprocess.CalledProcessError(1, argv)

    def confirmed(self, timing=None):
        if timing:
            self.timing = list(timing)
        _, screen = self.screened()
        self.run(self.evaluation(self.root / 'confirm').confirm, screen)
        self.events.clear()
        return screen, self.root / 'confirm/evaluation.json'

    def validate(self, confirmation, name='finalist', **options):
        instance = self.evaluation(self.root / name)
        instance.__class__ = finalist.FinalistValidation
        return self.run(lambda: instance.validate(confirmation, **options))


class FinalistTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def lab(self, **options):
        return FinalistLab(self.root / 'lab', **options)

    def assert_restored(self, lab):
        self.assertEqual((lab.source / evaluate.ALLOWED[0]).read_bytes(), b'baseline\n')

    def test_confirmed_finalist_runs_both_suites_without_timing(self):
        lab = self.lab()
        _, confirmation = lab.confirmed()
        report = lab.validate(confirmation)
        self.assertEqual(report['status'], finalist.PENDING)
        self.assertEqual(report['phase'], finalist.PHASE)
        self.assertLess(lab.events.index('candidate-build'), lab.events.index('candidate-lit'))
        self.assertLess(lab.events.index('candidate-lit'), lab.events.index('candidate-functional'))
        self.assertNotIn('timing', lab.events)
        self.assertFalse([event for event in lab.events if event.endswith('-fixture')])
        self.assertTrue(report['candidate_ispc_reproduced'])
        self.assertEqual(report['confirmation']['sha256'], digest(confirmation))
        self.assert_restored(lab)

    def test_suite_refuses_a_rebuilt_binary_that_differs_from_the_measured_binary(self):
        lab = self.lab()
        _, confirmation = lab.confirmed()
        instance = lab.evaluation(lab.root / 'mismatch')
        instance.__class__ = finalist.FinalistValidation
        compile_candidate = evaluate.Evaluation.compile_candidate

        def mismatch():
            compile_candidate(instance)
            (instance.out / 'candidate-ispc').write_bytes(b'different build')

        instance.compile_candidate = mismatch
        with self.assertRaisesRegex(ValueError, 'rebuilt compiler differs'):
            lab.run(instance.validate, confirmation)
        self.assertNotIn('candidate-lit', lab.events)
        self.assert_restored(lab)

    def test_new_lit_failure_rejects_but_a_known_baseline_failure_does_not(self):
        lab = self.lab(lit=['popcnt-new.ispc'])
        _, confirmation = lab.confirmed()
        report = lab.validate(confirmation)
        self.assertEqual(report['status'], finalist.REJECTED)
        self.assertIn('popcnt-new.ispc', report['reason'])
        self.assertNotIn('candidate-functional', lab.events)
        self.assert_restored(lab)
        known = FinalistLab(self.root / 'known', lit=['old.ispc'], known_lit=['old.ispc'])
        _, confirmation = known.confirmed()
        self.assertEqual(known.validate(confirmation)['status'], finalist.PENDING)

    def test_failing_functional_tests_reject(self):
        lab = self.lab(functional_ok=False)
        _, confirmation = lab.confirmed()
        report = lab.validate(confirmation)
        self.assertEqual(report['status'], finalist.REJECTED)
        self.assertIn('functional tests failed', report['reason'])
        self.assert_restored(lab)

    def test_refuses_non_finalists_and_changed_receipts_before_building(self):
        lab = self.lab()
        _, confirmation = lab.confirmed(timing=['candidate_for_confirmation', 'candidate_for_confirmation',
                                                'regression'])
        with self.assertRaisesRegex(ValueError, 'regression is not a finalist'):
            lab.validate(confirmation, 'not-finalist')
        persisted = json.loads((lab.root / 'not-finalist/evaluation.json').read_text())
        self.assertEqual((persisted['status'], persisted['finished']), ('failed', True))

        passing = FinalistLab(self.root / 'passing')
        screen, confirmation = passing.confirmed()
        screen.write_text(screen.read_text() + '\n')
        with self.assertRaisesRegex(ValueError, 'screen report changed since confirmation'):
            passing.validate(confirmation, 'changed-screen')

        swapped = FinalistLab(self.root / 'swapped')
        screen, confirmation = swapped.confirmed()
        (screen.parent / 'candidate-ispc').write_bytes(b'another compiler')
        with self.assertRaisesRegex(ValueError, 'candidate-ispc'):
            swapped.validate(confirmation, 'swapped-binary')
        for refused in (lab, passing, swapped):
            self.assertNotIn('candidate-build', refused.events)
            self.assert_restored(refused)

    def test_passed_audit_cannot_enter_production_finalist_stage(self):
        lab = self.lab()
        _, screen = lab.screened()
        measured = json.loads(screen.read_bytes())
        measured['status'] = 'screen_regression'
        measured['screen']['aa_gate'] = {'passed': True}
        screen.write_text(json.dumps(measured))
        directory = lab.root / 'audit'
        lab.run(lambda: lab.evaluation(directory).confirm(screen, audit_rejected=True))
        confirmation = directory / 'evaluation.json'
        with self.assertRaisesRegex(ValueError, 'finished confirmation report'):
            lab.validate(confirmation, 'production')
        with mock.patch.object(finalist.FinalistValidation, 'run_holdout', return_value=True):
            result = lab.validate(confirmation, 'research', holdout=self.root / 'holdout', audit_rejected=True)
        self.assertEqual((result['phase'], result['status']), (finalist.AUDIT_PHASE, finalist.AUDIT_VALIDATED))

    def test_finished_validation_is_returned_without_new_effects(self):
        lab = self.lab()
        _, confirmation = lab.confirmed()
        report = lab.validate(confirmation)
        out = lab.root / 'finalist'
        with mock.patch.object(finalist, 'FinalistValidation', side_effect=AssertionError('reran')):
            self.assertEqual(finalist.validate_finalist(policy(), lab.request, 'worker', confirmation, out), report)
            other = lab.root / 'other.json'
            other.write_bytes(confirmation.read_bytes())
            with self.assertRaisesRegex(ValueError, 'different confirmation'):
                finalist.validate_finalist(policy(), lab.request, 'worker', other, out)


class HoldoutTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.holdout = self.root / 'sealed'
        popcnt_holdout.seal(self.holdout, 'avx2-i32x8', 64)
        self.runs = []

    def fake_runner(self, passed):
        # Simulated holdout driver: records that it ran and returns a fixed verdict.
        def factory(ispc, cxx):
            def run(directory, output):
                self.runs.append(str(ispc))
                return passed
            return run
        return mock.patch.object(popcnt_holdout, 'native_runner', side_effect=factory)

    def test_holdout_pass_validates_and_is_not_rerun_for_the_same_candidate(self):
        lab = FinalistLab(self.root / 'lab')
        screen, confirmation = lab.confirmed()
        with self.fake_runner(True):
            report = lab.validate(confirmation, holdout=self.holdout, host_runnable=True)
            again = lab.validate(confirmation, 'finalist-again', holdout=self.holdout, host_runnable=True)
        self.assertEqual((report['status'], again['status']), (finalist.VALIDATED, finalist.VALIDATED))
        self.assertEqual(self.runs, [str(screen.parent / 'candidate-ispc')])
        self.assertTrue(popcnt_holdout.state(self.holdout)['independent'])

    def test_a_configured_adapter_defines_its_own_type_validation_and_verdict(self):
        lab = FinalistLab(self.root / 'lab')
        screen, confirmation = lab.confirmed()
        adapter = types.SimpleNamespace(
            state=lambda _: dict(identity='independent-suite', independent=True),
            validate_scope=mock.Mock(),
            exposure=lambda *args, **kwargs: [],
            availability=lambda *args: dict(final_validation=dict(available=True)),
            native_runner=mock.Mock(return_value=object()),
            evaluate=mock.Mock(return_value=dict(passed=True)),
        )
        with mock.patch.object(finalist.holdout_adapters, 'get', return_value=adapter) as select:
            report = lab.validate(confirmation, holdout=self.holdout, host_runnable=True,
                                  holdout_adapter='reduce_equal')
        self.assertEqual(report['status'], finalist.VALIDATED)
        self.assertEqual(report['holdout_input']['adapter'], 'reduce_equal')
        select.assert_called_with('reduce_equal')
        adapter.validate_scope.assert_called_once_with(adapter.state(self.holdout), 'avx2-i32x8', 'int64')
        self.assertEqual(adapter.native_runner.call_args.args[0], screen.parent / 'candidate-ispc')

    def test_holdout_failure_rejects_and_contaminates(self):
        lab = FinalistLab(self.root / 'lab')
        _, confirmation = lab.confirmed()
        with self.fake_runner(False):
            report = lab.validate(confirmation, holdout=self.holdout, host_runnable=True)
        self.assertEqual(report['status'], finalist.REJECTED)
        self.assertEqual(report['holdout']['status'], 'failed')
        self.assertFalse(popcnt_holdout.state(self.holdout)['independent'])

    def test_holdout_runs_only_after_suites_pass_and_only_where_runnable(self):
        lab = FinalistLab(self.root / 'lab', functional_ok=False)
        _, confirmation = lab.confirmed()
        with self.fake_runner(True):
            self.assertEqual(lab.validate(confirmation, holdout=self.holdout, host_runnable=True)['status'],
                             finalist.REJECTED)
            remote = FinalistLab(self.root / 'remote')
            _, confirmation = remote.confirmed()
            report = remote.validate(confirmation, holdout=self.holdout, host_runnable=False)
        self.assertEqual(report['status'], finalist.PENDING)
        self.assertEqual(report['holdout']['status'], 'unavailable')
        self.assertEqual(self.runs, [])

    def test_holdout_for_another_target_or_inside_candidate_roots_is_refused(self):
        other = self.root / 'other-target'
        popcnt_holdout.seal(other, 'avx512skx-x16', 64)
        lab = FinalistLab(self.root / 'lab')
        _, confirmation = lab.confirmed()
        with self.fake_runner(True), self.assertRaisesRegex(ValueError, 'differs from packet target'):
            lab.validate(confirmation, 'wrong-target', holdout=other, host_runnable=True)
        wrong_width = self.root / 'wrong-width'
        popcnt_holdout.seal(wrong_width, 'avx2-i32x8', 32)
        with self.fake_runner(True), self.assertRaisesRegex(ValueError, 'element type differs'):
            lab.validate(confirmation, 'wrong-width', holdout=wrong_width, host_runnable=True)
        exposed = lab.source / 'sealed'
        popcnt_holdout.seal(exposed, 'avx2-i32x8', 64)
        with self.fake_runner(True), self.assertRaisesRegex(ValueError, 'exposed to candidates'):
            lab.validate(confirmation, 'exposed', holdout=exposed, host_runnable=True)
        self.assertEqual(self.runs, [])


if __name__ == '__main__':
    unittest.main()
