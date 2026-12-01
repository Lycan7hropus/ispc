# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Start a builtin evaluation queue once, or read its durable status."""

import argparse
import fcntl
import json
from pathlib import Path
import subprocess
import sys
from threading import Thread

from evaluate_queue import load_queue, save


def process_running(pid, argv):
    try:
        live = (Path('/proc') / str(pid) / 'cmdline').read_bytes().rstrip(b'\x00').split(b'\x00')
        return live == [part.encode() for part in argv]
    except (FileNotFoundError, ProcessLookupError):
        return False


def start_detached(argv, log_path):
    with log_path.open('ab') as log:
        child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=subprocess.STDOUT, start_new_session=True)
    Thread(target=child.wait, daemon=True).start()
    return child.pid


def status(output, planned, argv):
    state_file = output / 'state.json'
    raw = json.loads(state_file.read_text()) if state_file.exists() else {'cells': {}}
    cells = dict(planned)
    cells.update({name: attempts[-1]['status'] for name, attempts in raw['cells'].items() if attempts})
    process_file = output / 'controller.json'
    running = False
    if process_file.is_file():
        pid = json.loads(process_file.read_text())['pid']
        running = process_running(pid, argv)
    phase = 'complete' if raw.get('status') == 'complete' else 'running' if running else 'inactive'
    return dict(state=phase, cells=cells, evidence=str(state_file))


def control(queue, output, start):
    argv = [sys.executable, '-u', str(Path(__file__).with_name('evaluate_queue.py')),
            str(queue), '--output', str(output)]
    planned = {}
    for job in json.loads(queue.read_text()):
        archives = job.get('prior_reports', {})
        archive = list(archives.values())[-1] if archives else job.get('prior_report')
        planned[job['cell']] = json.loads(Path(archive).read_text())['status'] if archive else 'pending'
    if not start:
        return status(output, planned, argv)
    output.mkdir(parents=True, exist_ok=True)
    with (output / 'launch.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        report = status(output, planned, argv)
        if report['state'] != 'inactive':
            return report
        load_queue(queue)
        pid = start_detached(argv, output / 'controller.log')
        save(output / 'controller.json', {'pid': pid})
        report['state'] = 'running'
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('start', 'status'))
    parser.add_argument('queue', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        report = control(args.queue.resolve(), args.output.resolve(), args.action == 'start')
    except (OSError, ValueError, KeyError) as error:
        print(json.dumps(dict(state='blocked', error=str(error))))
        return 1
    print(json.dumps(report))
    return 0


if __name__ == '__main__':
    sys.exit(main())
