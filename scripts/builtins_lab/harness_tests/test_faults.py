# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

LAB = Path(__file__).resolve().parents[1]
DISPATCH = LAB / 'harness_dispatch.py'


class FaultTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.output = self.root / 'delivery'
        self.started = self.root / 'started'
        self.release = self.root / 'release'
        self.exited = self.root / 'exited'
        self.database = self.root / 'state.sqlite'
        self.report = self.root / 'evaluation.json'
        self.report.write_text(json.dumps({'status': 'confirmed_for_review', 'finished': True}))
        task = self.root / 'prompt.txt'
        task.write_text('Review the archived evidence.')
        self.job = self.root / 'job.json'
        self.job.write_text(json.dumps({
            'kind': 'agent', 'task': str(task), 'repo': str(LAB.parents[1]), 'output': str(self.output),
        }))
        executable = self.root / 'agy'
        executable.write_text(
            '#!/usr/bin/env python3\n'
            'import json, time\n'
            'from pathlib import Path\n'
            f'with Path({str(self.started)!r}).open("a") as f:\n'
            '    f.write("started\\n")\n'
            f'release = Path({str(self.release)!r})\n'
            'deadline = time.monotonic() + 20\n'
            'while not release.exists():\n'
            '    if time.monotonic() >= deadline:\n'
            '        raise SystemExit("test did not release agent")\n'
            '    time.sleep(0.03)\n'
            'Path("review.md").write_text("Reviewed offline.\\n")\n'
            'print(json.dumps({"event":"result","result":{"status":"SUCCESS"}}), flush=True)\n'
            f'Path({str(self.exited)!r}).touch()\n')
        executable.chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ['PATH'])

    def command(self, *, run_id='review', action='request_review'):
        return [sys.executable, str(DISPATCH), '--database', str(self.database), '--run-id', run_id,
                '--cell', 'avx2-i32x8:int32', '--action', action, '--job', str(self.job), str(self.report)]

    def run_dispatch(self, **kwargs):
        return subprocess.run(self.command(**kwargs), env=self.env, capture_output=True, text=True, timeout=20)

    def read_status(self, **kwargs):
        result = self.run_dispatch(**kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)['status']

    def launch(self):
        return subprocess.Popen(self.command(), env=self.env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)

    def finish(self, process):
        self.release.touch()
        if process.poll() is None:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        process.communicate(timeout=5)

    def wait_for_file(self, path, process=None):
        deadline = time.monotonic() + 15
        while not path.exists():
            if process is not None and process.poll() is not None:
                self.fail(f'worker exited before {path.name}: {process.communicate()[1]}')
            if time.monotonic() >= deadline:
                self.fail(f'timed out waiting for {path.name}')
            time.sleep(0.03)

    def test_two_controllers_launch_same_cold_job_at_most_once(self):
        first = self.launch()
        self.addCleanup(self.finish, first)
        second = self.launch()
        self.addCleanup(self.finish, second)
        self.wait_for_file(self.started)
        deadline = time.monotonic() + 10
        while first.poll() is None and second.poll() is None:
            if time.monotonic() >= deadline:
                self.fail('second controller did not return while the agent was active')
            time.sleep(0.03)
        self.assertEqual(self.started.read_text().splitlines(), ['started'])
        self.release.touch()
        for process in (first, second):
            stdout, stderr = process.communicate(timeout=20)
            self.assertEqual(process.returncode, 0, stderr)
            self.assertIn(json.loads(stdout)['status'], ('received', 'running', 'dispatch_unverified'))
        self.assertEqual(self.read_status(), 'received')
        self.assertEqual(self.started.read_text().splitlines(), ['started'])

    def test_kill_while_agent_is_running_leaves_unverified_delivery(self):
        process = self.launch()
        self.addCleanup(self.finish, process)
        self.wait_for_file(self.started, process)
        self.assertEqual(self.read_status(), 'running')
        process.kill()
        process.communicate(timeout=5)
        self.release.touch()
        self.wait_for_file(self.exited)
        self.assertEqual(self.read_status(), 'dispatch_unverified')
        self.assertEqual(self.started.read_text().splitlines(), ['started'])

    def test_lost_queue_start_reply_keeps_existing_worker(self):
        cell = 'avx2-i32x16:int32'
        queue = self.root / 'queue.json'
        queue.write_text(json.dumps([{'cell': cell}]))
        self.job.write_text(json.dumps({'kind': 'queue', 'queue': str(queue), 'output': str(self.output)}))
        evaluator = self.root / 'evaluate_queue.py'
        evaluator.write_text(
            'import json, sys, time\n'
            'from pathlib import Path\n'
            f'with Path({str(self.started)!r}).open("a") as f:\n'
            '    f.write("started\\n")\n'
            f'release = Path({str(self.release)!r})\n'
            'deadline = time.monotonic() + 20\n'
            'while not release.exists():\n'
            '    if time.monotonic() >= deadline:\n'
            '        raise SystemExit("test did not release queue")\n'
            '    time.sleep(0.03)\n'
            'output = Path(sys.argv[sys.argv.index("--output") + 1])\n'
            'pending = output / "state.tmp"\n'
            f'pending.write_text(json.dumps({{"status":"complete","cells":'
            f'{{{cell!r}:[{{"status":"confirmed_for_review"}}]}}}}))\n'
            'pending.replace(output / "state.json")\n')
        boilerplate = (
            'import os, sys\n'
            f'sys.path.insert(0, {str(LAB)!r})\n'
            'import harness_dispatch as harness\n'
            f'harness.queue_control.__file__ = {str(self.root / "queue_control.py")!r}\n'
            'harness.queue_control.load_queue = lambda path: None\n')
        interrupted_start = boilerplate + (
            'start = harness.start\n'
            'def lose_start_reply(*args):\n'
            '    start(*args)\n'
            '    os._exit(70)\n'
            'harness.start = lose_start_reply\n'
            'harness.main()\n')
        args = self.command(action='select_next_cell')[2:]
        failed = subprocess.run([sys.executable, '-c', interrupted_start, *args], env=self.env,
                                capture_output=True, text=True, timeout=20)
        self.addCleanup(self.release.touch)
        self.assertEqual(failed.returncode, 70, failed.stderr)
        self.wait_for_file(self.started)
        reply = [sys.executable, '-c', boilerplate + 'harness.main()\n', *args]
        result = json.loads(subprocess.check_output(reply, env=self.env, text=True, timeout=20))
        self.assertEqual(result['status'], 'running')
        self.release.touch()
        self.wait_for_file(self.output / 'state.json')
        result = json.loads(subprocess.check_output(reply, env=self.env, text=True, timeout=20))
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['cells'], {cell: 'confirmed_for_review'})
        self.assertEqual(self.started.read_text().splitlines(), ['started'])

    def test_unsafe_verdicts_cannot_start_an_adapter(self):
        cases = (
            ('truncated', '{"status":"confirmed_for_review"', 'Invalid JSON'),
            ('unfinished', '{"status":"confirmed_for_review","finished":false}', 'terminal archived verdict'),
            ('exhausted', '{"status":"budget","finished":true}', 'literal_error'),
            ('unstable', '{"status":"aa_gate_failed","aa_gate":{"passed":false}}', 'runnable action'),
        )
        for run_id, raw, message in cases:
            with self.subTest(run_id=run_id):
                self.report.write_text(raw)
                result = self.run_dispatch(run_id=run_id)
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
        self.assertFalse(self.output.exists())
        self.assertFalse(self.started.exists())
