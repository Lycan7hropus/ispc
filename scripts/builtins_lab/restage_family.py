#!/usr/bin/env python3
# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Stage a stopped family queue as a new staged queue with requalified packets.

Screen selectors come from the operator. Each must match one packet case
label or short name (the part before '/'), and can use glob syntax. If configured, the
reviewed holdout adapter prepares each cell's sealed validation suite.
The old queue must be stopped. Start the new queue with harness_family.py.
"""

import argparse
import fcntl
from fnmatch import fnmatchcase
import json
from pathlib import Path
import shutil
import sys
import time

import evaluate
import fixture_packet
import holdout_adapters
from evaluate_queue import save
from harness_dispatch import digest_file

def read(path):
    return json.loads(Path(path).read_bytes())


def screen_cases(cases, selectors):
    chosen = []
    for selector in selectors:
        matches = [case for case in cases
                   if fnmatchcase(case, selector) or fnmatchcase(case.split('/', 1)[0], selector)]
        if len(matches) != 1:
            raise ValueError(f'screen selector {selector!r} must match exactly one packet case')
        chosen.extend(matches)
    return chosen


def holdout_for(directory, adapter, manifest, policy, ispc):
    proof = directory.with_name(directory.name + '.selftest.json')
    cxx = Path(policy['llvm']) / 'clang++'
    inputs = dict(ispc_sha256=digest_file(ispc), cxx_sha256=digest_file(cxx))
    if proof.exists():
        verdict = read(proof)
    else:
        results = adapter.prepare(directory, manifest['target'], policy['type'], ispc, cxx)
        verdict = dict(inputs=inputs, identity=adapter.state(directory)['identity'], results=results)
        save(proof, verdict)
    current = adapter.state(directory)
    adapter.validate_scope(current, manifest['target'], policy['type'])
    if (verdict['inputs'] != inputs or verdict['identity'] != current['identity']
            or not verdict['results']['accepted'] or not current['independent']):
        raise ValueError(f'holdout self-test or independence failed: {directory}')
    return directory


def restage(old, packets, root, screen, *, controls=None, holdout_adapter=None, holdouts=None, ispc=None):
    state = read(old / 'supervisor.json')
    if not (old / 'STOP').exists() and state['status'] == 'running':
        raise ValueError('stop the old queue first')
    if (root / 'supervisor.json').exists():
        raise ValueError('new queue already started')
    plan = read(old / 'plan.json')
    requalified = read(packets / 'requalified.json')
    adapter = holdout_adapters.get(holdout_adapter) if holdout_adapter else None
    if adapter:
        holdouts.mkdir(parents=True, exist_ok=True)
    jobs, summary = [], {}
    for job in plan['jobs']:
        cell = job['cell']
        entry = requalified.get(cell, {})
        if entry.get('status') != 'qualified':
            raise ValueError(f'{cell}: packet is not requalified')
        config = read(job['config'])
        policy = read(Path(job['config']).parent / config['policy'])
        if entry['source_packet_sha256'] != policy['packet_sha256']:
            raise ValueError(f'{cell}: requalification is for a different source packet')
        manifest = fixture_packet.load(entry['packet'], entry['packet_sha256'])['manifest']
        directory = root / 'cells' / cell
        directory.mkdir(parents=True, exist_ok=True)
        policy.update(packet=entry['packet'], packet_sha256=entry['packet_sha256'],
                      screen=dict(pairs=screen['pairs'], cases=screen_cases(manifest['cases'], screen['cases'])))
        if controls is not None:
            policy['control_cases'] = screen_cases(manifest['cases'], controls)
        evaluate.validate_policy(policy)
        finalist = {}
        if adapter:
            holdout = holdout_for(holdouts / f'{cell}-001', adapter, manifest, policy, ispc)
            finalist.update(holdout=str(holdout), holdout_adapter=holdout_adapter, host_runnable=True)
        prompt = directory / 'prompt.txt'
        shutil.copyfile(Path(job['config']).parent / config['prompt'], prompt)
        save(directory / 'policy.json', policy)
        config.update(policy=str(directory / 'policy.json'), prompt=str(prompt), staged=True,
                      finalist=finalist)
        save(directory / 'config.json', config)
        jobs.append(dict(job, config=str(directory / 'config.json'), evidence=entry['packet']))
        summary[cell] = dict(packet_sha256=entry['packet_sha256'], finalist=finalist, screen=policy['screen'])
    new_plan = dict(plan, jobs=jobs, restaged_from=str(old))
    new_plan.pop('continue_from', None)
    save(root / 'plan.json', new_plan)
    history = {f'v1-{key}': attempt for key, attempt in state['attempts'].items()
               if attempt.get('finished') and attempt.get('status') != 'failed'}
    save(root / 'restage.json', dict(old=str(old), cells=summary, history=len(history),
                                     dropped=len(state['attempts']) - len(history)))
    save(root / 'supervisor.json', dict(
        started=time.time(), plan_sha256=digest_file(root / 'plan.json'), attempts=history,
        leaders=dict(state['leaders']), proposal_protocol=state.get('proposal_protocol', 2),
        status='ready', current=None, cycle=1))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ('old', 'packets', 'root', 'profile'):
        parser.add_argument('--' + name, required=True, type=Path)
    parser.add_argument('--holdouts', type=Path)
    parser.add_argument('--ispc', type=Path, help='baseline compiler for native holdout self-tests')
    args = parser.parse_args()
    old, packets, root = (path.resolve() for path in (args.old, args.packets, args.root))
    if root == old:
        parser.error('the new queue must use a different directory')
    profile = read(args.profile)
    adapter = profile.get('holdout_adapter')
    if adapter and (args.holdouts is None or args.ispc is None):
        parser.error('the holdout adapter requires --holdouts and --ispc')
    if not adapter and (args.holdouts is not None or args.ispc is not None):
        parser.error('--holdouts and --ispc require a holdout adapter in the profile')
    root.mkdir(parents=True, exist_ok=True)
    plan = read(old / 'plan.json')
    with ((old / 'supervisor.lock').open('a') as old_lock,
          (root / 'supervisor.lock').open('a') as new_lock,
          Path(plan['host_lock']).open('a') as host):
        for lock in (old_lock, new_lock, host):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = restage(old, packets, root, profile['screen'], controls=profile.get('control_cases'),
                         holdout_adapter=adapter,
                         holdouts=args.holdouts and args.holdouts.resolve(),
                         ispc=args.ispc and args.ispc.resolve(strict=True))
    print(f'Prepared {len(result)} campaign cells in {root}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
