# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

LAB = Path(__file__).resolve().parents[1]
CLI = LAB / 'harness_dispatch.py'


class DispatchTests(unittest.TestCase):
    def test_reconciles_agent_delivery_after_process_exits_before_reply(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            output = root / 'review-delivery'
            calls = root / 'agent-calls'
            stub = root / 'agy'
            stub.write_text(
                '#!/usr/bin/env python3\n'
                'import json\n'
                'from pathlib import Path\n'
                f'with Path({str(calls)!r}).open("a") as f:\n'
                '    f.write("started\\n")\n'
                'Path("review.md").write_text("Reviewed offline.\\n")\n'
                'print(json.dumps({"event":"result","result":{"status":"SUCCESS"}}))\n')
            stub.chmod(0o755)
            task = root / 'prompt.txt'
            task.write_text('Review the recorded source and write only review.md.')
            report = root / 'evaluation.json'
            report.write_text(json.dumps({'status': 'confirmed_for_review', 'finished': True}))
            job = root / 'job.json'
            job.write_text(json.dumps({'kind': 'agent', 'task': str(task),
                                       'repo': str(LAB.parents[1]), 'output': str(output)}))

            args = ['--database', str(root / 'state.sqlite'), '--run-id', 'archived-win',
                    '--cell', 'avx2-i32x8:int32', '--action', 'request_review',
                    '--job', str(job), str(report)]
            before_exit = (
                'import os, sys\n'
                f'sys.path.insert(0, {str(LAB)!r})\n'
                'import harness_dispatch as harness\n'
                'start = harness.start\n'
                'def stop_after_dispatch(*args):\n'
                '    start(*args)\n'
                '    os._exit(70)\n'
                'harness.start = stop_after_dispatch\n'
                'harness.main()\n')
            env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ['PATH'])
            process = subprocess.run([sys.executable, '-c', before_exit, *args],
                                     env=env, capture_output=True, text=True)
            self.assertEqual(process.returncode, 70, process.stderr)
            resumed = json.loads(subprocess.check_output([sys.executable, str(CLI), *args], env=env, text=True))
            self.assertEqual(resumed['status'], 'received')
            self.assertEqual(calls.read_text().splitlines(), ['started'])

            # A different run interrupted between claim and acknowledgement
            # cannot prove whether an agent was launched, so it never resends.
            unknown = root / 'unknown-delivery'
            unknown_job = root / 'unknown.json'
            unknown_job.write_text(json.dumps({'kind': 'agent', 'task': str(task),
                                               'repo': str(LAB.parents[1]), 'output': str(unknown)}))
            unknown_args = list(args)
            unknown_args[unknown_args.index('--run-id') + 1] = 'unknown-delivery'
            unknown_args[unknown_args.index('--job') + 1] = str(unknown_job)
            no_receipt = before_exit.replace('    start(*args)\n', '')
            process = subprocess.run([sys.executable, '-c', no_receipt, *unknown_args],
                                     env=env, capture_output=True, text=True)
            self.assertEqual(process.returncode, 70, process.stderr)
            recovered = json.loads(subprocess.check_output([sys.executable, str(CLI), *unknown_args],
                                                            env=env, text=True))
            self.assertEqual(recovered['status'], 'dispatch_unverified')
            self.assertFalse(unknown.exists())
            self.assertEqual(calls.read_text().splitlines(), ['started'])
            digest = hashlib.sha256(Path(resumed['artifact']).read_bytes()).hexdigest()
            self.assertEqual(resumed['artifact_sha256'], digest)

            task.write_text('Changed after delivery.')
            changed = subprocess.run([sys.executable, str(CLI), *args], env=env,
                                     capture_output=True, text=True)
            self.assertNotEqual(changed.returncode, 0)
            self.assertIn('different dispatch job', changed.stderr)
            self.assertEqual(calls.read_text().splitlines(), ['started'])


if __name__ == '__main__':
    unittest.main()
