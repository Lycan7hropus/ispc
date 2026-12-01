import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fixture_packet
import strengthen_popcnt_oracle as oracle

PACKET = Path(__file__).resolve().parents[1] / 'packets/popcnt_i64_avx2/packet.json'
NATIVE = os.environ.get('ISPC_LAB_NATIVE_ISPC'), os.environ.get('ISPC_LAB_NATIVE_CXX')


class SimulatedBackendTest(unittest.TestCase):
    """Simulated backend: a Python gang/store model, not compiled code."""

    def test_selection_cases_reject_each_mutation_at_every_width(self):
        for width in (4, 8, 16, 32, 64):
            for word_bits in (32, 64):
                with self.subTest(width=width, word_bits=word_bits):
                    checks = oracle.selection_checks(width, word_bits)
                    self.assertEqual(oracle.rejected(checks, None), [])
                    static = [check for check in checks if check.label.startswith('static-lane')]
                    tails = [check for check in checks if check.label.startswith('runtime-tail')]
                    for mutant in oracle.MUTANTS:
                        # Each compile-time one-lane mask on its own rejects every mutation.
                        self.assertEqual(len(oracle.rejected(static, mutant)), width, mutant)
                        self.assertTrue(oracle.rejected(tails, mutant), mutant)

    def test_every_lane_sees_every_count_and_differs_from_each_other_lane(self):
        for word_bits in (32, 64):
            table = oracle.cardinality_table(word_bits)
            counts = [[word.bit_count() for word in row] for row in table]
            for lane in range(oracle.MAX_WIDTH):
                self.assertEqual({row[lane] for row in counts}, set(range(word_bits + 1)))
            for lane in range(oracle.MAX_WIDTH):
                for other in range(lane):
                    self.assertTrue(any(row[lane] != row[other] for row in counts), (lane, other))

    def test_inactive_and_guard_elements_are_observed(self):
        values = tuple(range(1, 17))
        check = oracle.Check('one-gang', 8, values, 4, 9, (True, False, True, False, True), blended=False)
        self.assertEqual(check.expected(), [oracle.CANARY] * 8 + [2, oracle.CANARY, 3, oracle.CANARY, 2]
                         + [oracle.CANARY] * 8)
        self.assertEqual(oracle.rejected([check], 'out_of_bounds_store'), ['one-gang'])


class StrengthenedPacketTest(unittest.TestCase):
    def test_packet_embeds_the_simulated_table_and_cannot_be_strengthened_twice(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / 'strict'
            digest = oracle.strengthen(PACKET, out)
            packet = fixture_packet.load(out / 'packet.json', digest)
            cpp = packet['content']['oracle.cpp'].decode()
            self.assertIn(oracle.cpp_table(64), cpp)
            self.assertIn('constexpr int lanes = 8;', cpp)
            self.assertEqual(packet['content']['oracle.ispc'].decode().count('export void oracle_static_lane_'), 8)
            with self.assertRaisesRegex(ValueError, 'already strengthened'):
                oracle.strengthen(out / 'packet.json', Path(temp) / 'twice')

    def test_mutants_change_the_compiled_caller(self):
        source = 'export void k(uniform int32 dst[]) {\n    if (programIndex == 1)\n        dst[programIndex] = 1;\n}\n'
        self.assertIn('unmasked { dst[programIndex] = 1; }', oracle.mutate_ispc(source, 'out_of_bounds_store'))
        with self.assertRaisesRegex(ValueError, 'no output store'):
            oracle.mutate_ispc('export void k() {}\n', 'out_of_bounds_store')

    @unittest.skipUnless(all(NATIVE), 'set ISPC_LAB_NATIVE_ISPC and ISPC_LAB_NATIVE_CXX for the run-only check')
    def test_native_driver_rejects_each_caller_mutant(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / 'strict'
            oracle.strengthen(PACKET, out)
            packet = fixture_packet.load(out / 'packet.json')
            verdict = oracle.native_mutation_check(
                packet['content']['oracle.ispc'].decode(), packet['content']['oracle.cpp'].decode(),
                packet['manifest']['oracle_header'], Path(temp) / 'mutants', *NATIVE, packet['manifest']['target'])
            self.assertEqual(verdict, dict(faithful=True, zero_test=False, lane_permutation=False,
                                           out_of_bounds_store=False, accepted=True))


if __name__ == '__main__':
    unittest.main()
