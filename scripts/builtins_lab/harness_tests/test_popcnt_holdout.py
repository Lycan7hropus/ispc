import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import popcnt_holdout as holdout
import strengthen_popcnt_oracle as oracle

NATIVE = os.environ.get('ISPC_LAB_NATIVE_ISPC'), os.environ.get('ISPC_LAB_NATIVE_CXX')
SEED = '00112233445566778899aabbccddeeff'


class HoldoutTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.sealed = self.root / 'sealed'

    def test_cases_reject_each_mutation_and_avoid_selection_masks(self):
        for target, word_bits in (('avx2-i32x8', 32), ('avx512skx-x16', 64), ('avx512skx-x32', 32),
                                  ('avx512skx-x64', 64), ('sse4.1-i32x4', 32)):
            with self.subTest(target=target, word_bits=word_bits):
                checks, sources, facts = holdout.build(target, word_bits, SEED)
                summary = oracle.mutation_summary(checks)
                self.assertEqual(summary['faithful'], 0)
                self.assertTrue(all(summary[mutant] for mutant in oracle.MUTANTS), summary)
                static = [check for check in checks if check.label.startswith('static')]
                self.assertTrue(static)
                for mutant in oracle.MUTANTS:
                    self.assertEqual(len(oracle.rejected(static, mutant)), len(static), mutant)
                width = oracle.lane_width(target)
                self.assertEqual(facts['runtime_masks_disjoint'], width > 16)
                lengths = {check.stop - check.start for check in checks if check.label.startswith('window')}
                residues = {check.start % width for check in checks if check.label.startswith('window')}
                self.assertLessEqual(set(range(2 * width + 2)), lengths)
                self.assertEqual(residues, set(range(width)))
                for _, _, lanes in holdout.static_lane_sets(width, 1):
                    self.assertGreater(len(lanes), 1)
                    self.assertNotEqual(lanes, frozenset(range(0, width, 2)))

    def test_sealed_identity_is_immutable(self):
        identity = holdout.seal(self.sealed, 'avx2-i32x8', 32)
        self.assertEqual(holdout.state(self.sealed)['identity'], identity)
        self.assertTrue(holdout.state(self.sealed)['independent'])
        source = self.sealed / 'holdout.cpp'
        os.chmod(source, 0o600)
        source.write_bytes(source.read_bytes().replace(b'canary', b'canarY', 1))
        with self.assertRaisesRegex(holdout.HoldoutError, 'source differs'):
            holdout.state(self.sealed)

    def test_failed_or_tuned_result_contaminates_and_results_are_not_repeated(self):
        holdout.seal(self.sealed, 'avx2-i32x8', 32, SEED)
        calls = []

        def runner(passed):
            def run(directory, output):
                calls.append(output.name)
                return passed
            return run

        self.assertTrue(holdout.evaluate(self.sealed, 'finalist-a', runner(True))['passed'])
        self.assertTrue(holdout.evaluate(self.sealed, 'finalist-a', runner(False))['passed'])
        self.assertEqual(len(calls), 1)
        stages = holdout.availability(self.sealed, compiler=sys.executable, host_runnable=True)
        self.assertTrue(stages['final_validation']['available'])

        self.assertFalse(holdout.evaluate(self.sealed, 'finalist-b', runner(False))['passed'])
        current = holdout.state(self.sealed)
        self.assertFalse(current['independent'])
        self.assertEqual(current['role'], 'search')
        stages = holdout.availability(self.sealed, compiler=sys.executable, host_runnable=True)
        self.assertFalse(stages['holdout']['available'])
        self.assertFalse(stages['final_validation']['available'])
        self.assertTrue(stages['simulated_self_test']['available'])
        with self.assertRaisesRegex(holdout.HoldoutError, 'contaminated'):
            holdout.evaluate(self.sealed, 'finalist-c', runner(True))
        self.assertEqual(len(calls), 2)

    def test_reported_tuning_use_contaminates_a_passing_holdout(self):
        holdout.seal(self.sealed, 'avx2-i32x8', 64, SEED)
        holdout.evaluate(self.sealed, 'finalist-a', lambda directory, output: True)
        current = holdout.contaminate(self.sealed, 'pass/fail shown to proposal agent', 'operator')
        self.assertFalse(current['independent'])
        self.assertEqual(holdout.availability(self.sealed)['holdout']['reason'],
                         'pass/fail shown to proposal agent')

    def test_stage_availability_without_compiler_or_host(self):
        holdout.seal(self.sealed, 'avx512spr-x64', 32, SEED)
        stages = holdout.availability(self.sealed)
        self.assertFalse(stages['compile']['available'])
        self.assertEqual(stages['runtime']['reason'], 'host cannot run avx512spr-x64')
        self.assertTrue(stages['holdout']['available'])
        self.assertFalse(stages['final_validation']['available'])

    def test_exposure_to_candidate_contexts_is_reported(self):
        holdout.seal(self.sealed, 'avx2-i32x8', 32, SEED)
        state = holdout.state(self.sealed)
        self.assertEqual(holdout.exposure(self.sealed, ['Optimize popcnt for avx2.'], [self.root / 'repo']), [])
        leaks = holdout.exposure(self.sealed, [f'use seed {SEED}', f'see {state["identity"]}'], [self.root])
        self.assertEqual(leaks, ['context names the holdout seed', 'context names the holdout identity',
                                 f'holdout is readable under {self.root}'])

    def test_refuses_to_seal_inside_a_repository(self):
        (self.root / 'repo/.git').mkdir(parents=True)
        with self.assertRaisesRegex(holdout.HoldoutError, 'outside any repository'):
            holdout.seal(self.root / 'repo/holdout', 'avx2-i32x8', 32)

    @unittest.skipUnless(all(NATIVE), 'set ISPC_LAB_NATIVE_ISPC and ISPC_LAB_NATIVE_CXX for the run-only check')
    def test_native_driver_passes_and_rejects_each_caller_mutant(self):
        for target, word_bits in (('avx2-i32x8', 32), ('avx512skx-x16', 64)):
            with self.subTest(target=target):
                sealed = self.root / f'{target}-{word_bits}'
                holdout.seal(sealed, target, word_bits)
                verdict = holdout.native_self_test(sealed, *NATIVE, self.root / f'{target}-mutants')
                self.assertTrue(verdict['accepted'], verdict)
                self.assertTrue(holdout.evaluate(sealed, 'stock', holdout.native_runner(*NATIVE))['passed'])


if __name__ == '__main__':
    unittest.main()
