# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Run a frozen queue of builtin evaluations, retaining each completed cell."""

import argparse
import fcntl
import json
from pathlib import Path
import sys

import evaluate
import fixture_packet
import run


def save(path, data):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, indent=2) + '\n')
    temp.replace(path)


def load_queue(path):
    jobs = json.loads(path.read_text())
    if not isinstance(jobs, list) or not jobs:
        raise ValueError('expected a nonempty queue')
    if len({job['cell'] for job in jobs}) != len(jobs):
        raise ValueError('queue cells must be unique')
    inputs = {str(path): run.sha256(path)}
    contents = []
    for job in jobs:
        request_path, policy_path = (Path(job[field]) for field in ('request', 'policy'))
        request = json.loads(request_path.read_text())
        policy = json.loads(policy_path.read_text())
        evaluate.validate_policy(policy)
        evaluate.validate_request(request)
        packet_path = Path(policy['packet'])
        packet = fixture_packet.load(packet_path, policy['packet_sha256'])
        if job['cell'] != f'{packet["manifest"]["target"]}:{policy["type"]}':
            raise ValueError('queue cell disagrees with its packet and policy')
        for file in (request_path, policy_path, Path(request['patch']), packet_path):
            inputs[str(file)] = run.sha256(file)
        contents.append((job, request, policy))
    return contents, inputs


def run_queue(queue, output):
    output.mkdir(parents=True, exist_ok=True)
    with (output / 'queue.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        jobs, inputs = load_queue(queue)
        for name in {Path(__file__).name, 'evaluate.py', *evaluate.TOOLS}:
            tool = Path(__file__).with_name(name)
            inputs[str(tool)] = run.sha256(tool)
        state_path = output / 'state.json'
        state = (json.loads(state_path.read_text()) if state_path.exists()
                 else dict(status='running', inputs=inputs, cells={}))
        if state['inputs'] != inputs:
            raise ValueError('queue inputs changed since the first run')
        state['status'] = 'running'
        save(state_path, state)
        for index, (job, request, policy) in enumerate(jobs, 1):
            name = job['cell']
            attempts = state['cells'].setdefault(name, [])
            if attempts and attempts[-1]['status'] != 'running':
                continue
            if attempts:
                previous = attempts[-1]
                report = Path(previous['report'])
                if report.is_file():
                    recovered = json.loads(report.read_text())
                    if recovered.get('finished'):
                        previous['status'] = recovered['status']
                        save(state_path, state)
                        continue
                previous['status'] = 'interrupted'
            destination = output / f'{index:02d}-attempt-{len(attempts) + 1:02d}'
            attempt = dict(status='running', report=str(destination / 'evaluation.json'))
            attempts.append(attempt)
            save(state_path, state)
            print(name, 'running', flush=True)
            try:
                result = evaluate.Evaluation(policy, request, job['worker'], destination).evaluate()
                attempt['status'] = result['status']
            except Exception as error:
                attempt.update(status='failed', error=str(error))
            print(name, attempt['status'], flush=True)
            save(state_path, state)
        state['status'] = 'complete'
        save(state_path, state)
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('queue', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        state = run_queue(args.queue.resolve(), args.output.resolve())
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(error, file=sys.stderr)
        return 1
    results = [attempts[-1]['status'] for attempts in state['cells'].values()]
    return 0 if all(status == 'confirmed_for_review' for status in results) else 2


if __name__ == '__main__':
    sys.exit(main())
