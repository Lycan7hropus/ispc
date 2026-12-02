# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import restage_family


class ScreenProfileTests(unittest.TestCase):
    def test_selects_configured_cases_for_a_different_builtin(self):
        cases = ['reduce_equal_all/min_time:0.100', 'reduce_equal_mixed/min_time:0.100',
                 'control_scalar/min_time:0.100']
        self.assertEqual(restage_family.screen_cases(cases, ['reduce_equal_mixed', 'control_*']),
                         cases[1:])

    def test_requires_an_unambiguous_match_for_each_configured_case(self):
        cases = ['reduce_equal_all/x', 'reduce_equal_mixed/x', 'control_scalar/x']
        for selector in ('chain_all', 'reduce_equal_*'):
            with self.subTest(selector=selector), self.assertRaisesRegex(ValueError, 'exactly one'):
                restage_family.screen_cases(cases, [selector])

    def test_selects_full_labels_when_cases_share_their_prefix(self):
        cases = ['reduce_equal_i64/int64/accum/n256/all_equal/all_on',
                 'reduce_equal_i64/int64/control/constant42/all_on']
        self.assertEqual(restage_family.screen_cases(cases, cases), cases)


class HoldoutProofTests(unittest.TestCase):
    def test_sse_versions_keep_separate_receipts_and_reuse_them(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            ispc = root / 'ispc'
            ispc.write_bytes(b'compiler')
            (root / 'clang++').write_bytes(b'driver compiler')
            adapter = Mock()
            adapter.state.side_effect = lambda path: dict(identity=path.name, independent=True)
            adapter.prepare.return_value = dict(accepted=True)
            policy = dict(type='int64', llvm=str(root))
            for _ in range(2):
                for target in ('sse4.1-i32x4', 'sse4.2-i32x4'):
                    directory = root / target
                    self.assertEqual(restage_family.holdout_for(
                        directory, adapter, dict(target=target), policy, ispc), directory)
            self.assertEqual(adapter.prepare.call_count, 2)
            self.assertEqual(len(list(root.glob('sse4.*.selftest.json'))), 2)
