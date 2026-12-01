# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPLAY = Path(__file__).resolve().parents[1] / 'harness_replay.py'


class ReplayTests(unittest.TestCase):
    def test_restarts_across_processes_for_each_verdict(self):
        cases = (
            ({'status': 'confirmed_for_review', 'finished': True}, ['request_review', 'select_next_cell']),
            ({'status': 'regression', 'finished': True}, ['request_proposal']),
            ({'status': 'control_moved', 'finished': True}, ['request_proposal']),
            ({'status': 'duplicate_emission', 'finished': True}, ['request_proposal']),
            ({'status': 'no_material_improvement', 'finished': True}, ['request_proposal']),
            ({'status': 'inconclusive', 'finished': True}, ['select_next_cell']),
            ({'status': 'aa_gate_failed', 'aa_gate': {'passed': False}}, ['defer_baseline']),
        )
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            for report, actions in cases:
                status = report['status']
                with self.subTest(verdict=status):
                    source = directory / f'{status}.json'
                    source.write_text(json.dumps(report))
                    command = [sys.executable, str(REPLAY), '--database', str(directory / 'state.sqlite'),
                               '--run-id', status, '--cell', 'avx512skx-x16:int32', str(source)]
                    paused = self.invoke(command + ['--pause'])
                    self.assertEqual((paused['state'], paused['actions']), ('paused', []))
                    completed = self.invoke(command)
                    self.assertEqual((completed['state'], completed['actions']), ('complete', actions))
                    self.assertEqual(completed, self.invoke(command))

                    source.write_text(json.dumps(report, indent=2))
                    changed = subprocess.run(command, capture_output=True, text=True)
                    self.assertEqual(changed.returncode, 1)
                    self.assertIn('different evidence', changed.stderr)

    def invoke(self, command):
        return json.loads(subprocess.check_output(command, text=True))


if __name__ == '__main__':
    unittest.main()
