# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Staged screen verdicts replay and dispatch like their full-protocol equivalents."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import harness_campaign  # noqa: E402
import harness_dispatch  # noqa: E402
import harness_replay  # noqa: E402


class StagedReplayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def report(self, status, **fields):
        path = self.root / f'{status}.json'
        path.write_text(json.dumps(dict(status=status, finished=True, phase='screen', **fields)))
        return path

    def replay(self, status):
        evidence = harness_replay.read_evidence('avx512skx-x16:int32', self.report(status))
        return harness_replay.replay(self.root / 'state.sqlite', status, evidence)['actions']

    def test_campaign_action_table_agrees_with_replay(self):
        # harness_campaign keeps its own table for staged rounds; it must not drift from replay.
        for status, actions in harness_campaign.STAGED_ACTIONS.items():
            with self.subTest(status=status):
                self.assertEqual(self.replay(status), list(actions))

    def test_screen_verdicts_route_like_full_protocol_verdicts(self):
        self.assertEqual(self.replay('screen_regression'), ['request_proposal'])
        self.assertEqual(self.replay('deferred_noisy_baseline'), ['defer_baseline'])

    def test_screen_that_may_proceed_is_not_a_terminal_verdict(self):
        for status in (*harness_campaign.SCREEN_PROCEEDS, 'failed'):
            with self.subTest(status=status), self.assertRaises(ValueError):
                harness_replay.read_evidence('avx512skx-x16:int32', self.report(status))

    def test_dispatch_accepts_a_staged_screen_regression(self):
        job = harness_dispatch.QueueJob(kind='queue', queue=self.root / 'queue.json', output=self.root / 'out')
        report = self.report('screen_regression')
        # request_proposal is runnable for this decision; a queue job does not match it.
        with self.assertRaisesRegex(ValueError, 'does not match a runnable action'):
            harness_dispatch.dispatch(self.root / 'state.sqlite', 'staged', 'cell', report, 'request_proposal', job)
        with self.assertRaisesRegex(ValueError, 'does not match a runnable action'):
            harness_dispatch.dispatch(self.root / 'state.sqlite', 'staged', 'cell', report, 'select_next_cell', job)


if __name__ == '__main__':
    unittest.main()
