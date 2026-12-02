# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Run successive, resumable passes over a prepared family campaign queue."""

import argparse
import fcntl
from itertools import count
import json
import os
from pathlib import Path
import select
import subprocess
import time

from evaluate_queue import save
from harness_campaign import PROMOTABLE, run_campaign
from harness_dispatch import digest_file


def read(path):
    return json.loads(path.read_bytes())


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), '-c', 'user.name=ISPC Builtins Lab',
                                    '-c', 'user.email=ispc-builtins-lab@localhost', *args], text=True, timeout=60).strip()


def promote(repo, baseline, row):
    patch = Path(row['request']['patch'])
    digest = row['patch_sha256']
    if digest_file(patch) != digest:
        raise ValueError('confirmed candidate changed before promotion')
    subject = 'Promote confirmed builtin candidate ' + digest[:16]
    head = git(repo, 'rev-parse', 'HEAD')
    if head != baseline:
        if git(repo, 'rev-parse', 'HEAD^') == baseline and git(repo, 'log', '-1', '--format=%s') in {
                subject, 'Promote confirmed POPCNT candidate ' + digest[:16]}:
            return head
        raise ValueError('promotion worktree advanced unexpectedly')
    if git(repo, 'status', '--porcelain'):
        git(repo, 'apply', '--reverse', '--check', '--index', str(patch))
    else:
        git(repo, 'apply', '--index', str(patch))
    git(repo, 'commit', '-m', subject,
        '-m', 'Co-authored-by: OpenBot <335604065+openbotgit[bot]@users.noreply.github.com>')
    return git(repo, 'rev-parse', 'HEAD')


def priority_jobs(jobs, leaders):
    return sorted(jobs, key=lambda job: job.get('seed') != 'stock' or job['cell'] in leaders)


def emit_event(root, name, payload):
    directory = root / 'events'
    directory.mkdir(exist_ok=True)
    save(directory / f'{name}.json', payload)


def wait_for_predecessor(root):
    launch = read(root / 'supervisor-launch.json')
    pid = launch['pid']
    expected = b'\0'.join(os.fsencode(arg) for arg in launch['argv']) + b'\0'
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return
    try:
        try:
            actual = Path(f'/proc/{pid}/cmdline').read_bytes()
        except FileNotFoundError:
            actual = b''
        if actual == expected:
            select.select([fd], [], [])
    finally:
        os.close(fd)


QUOTA_FALLBACK_SECONDS = 900


def wait_for_quota(root, state, state_path, key, directory, result, deadline, *, clock=time.time, sleep=time.sleep):
    """Set aside an attempt refused for provider quota and wait for the reset.

    The refused attempt did no work, so it is retained beside the run and the
    same attempt restarts from a fresh directory. Returns False when STOP or the
    queue budget ends the wait; the queue state then says why.
    """
    evidence = Path(result['evidence'])
    quota = read(evidence).get('quota', {}) if evidence.is_file() else {}
    wait = quota.get('retry_after_seconds') or QUOTA_FALLBACK_SECONDS
    pauses = state.setdefault('quota_pauses', [])
    aside = directory.with_name(f'{directory.name}.quota-{len(pauses) + 1:02d}')
    directory.rename(aside)
    resume_after = clock() + wait + 60
    pauses.append(dict(attempt=key, evidence=str(aside / evidence.relative_to(directory)),
                       resume_after=resume_after))
    state.update(status='provider_quota', current=key, resume_after=resume_after)
    save(state_path, state)
    emit_event(root, f"provider-quota-{len(pauses):02d}", dict(attempt=key, resume_after=resume_after))
    while clock() < resume_after:
        if (root / 'STOP').exists() or (deadline is not None and resume_after > deadline - 60):
            state.update(status='stopped' if (root / 'STOP').exists() else 'budget', current=None)
            save(state_path, state)
            emit_event(root, 'terminal', dict(status=state['status'], state=str(state_path)))
            return False
        sleep(min(30, max(1, resume_after - clock())))
    state.pop('resume_after', None)
    return True


def run(plan_path):
    plan = read(plan_path)
    root = plan_path.parent
    state_path = root / 'supervisor.json'
    with (root / 'supervisor.lock').open('a') as lock, Path(plan['host_lock']).open('a') as host:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        inherited = {}
        if not state_path.exists() and plan.get('continue_from'):
            predecessor = Path(plan['continue_from'])
            wait_for_predecessor(predecessor)
            inherited = read(predecessor / 'supervisor.json')
            if inherited['status'] not in {'budget', 'complete'} or (predecessor / 'STOP').exists():
                state = dict(status='stopped', current=None, reason='predecessor did not finish normally')
                emit_event(root, 'terminal', state)
                return
        state = read(state_path) if state_path.exists() else dict(
            started=time.time(), plan_sha256=digest_file(plan_path),
            attempts=inherited.get('attempts', {}), leaders=inherited.get('leaders', {}),
            proposal_protocol=2,
        )
        if state['plan_sha256'] != digest_file(plan_path):
            raise ValueError('family plan changed')
        fcntl.flock(host, fcntl.LOCK_EX | fcntl.LOCK_NB)
        argv = Path('/proc/self/cmdline').read_bytes().rstrip(b'\0').split(b'\0')
        save(root / 'supervisor-launch.json', dict(pid=os.getpid(), argv=[os.fsdecode(arg) for arg in argv]))
        from_cycle = int(state.get('cycle', inherited.get('cycle', 1)))
        if not plan['jobs']:
            raise ValueError('family plan requires at least one prepared case')
        budget = plan['budget_seconds']
        deadline = state['started'] + budget if budget is not None else None
        cycles = plan['cycles']
        for cycle in count(from_cycle) if cycles is None else range(from_cycle, cycles + 1):
            for job in priority_jobs(plan['jobs'], state['leaders']):
                cell = job['cell']
                key = f'{cycle:02d}/{cell}'
                if state['attempts'].get(key, {}).get('finished'):
                    continue
                remaining = int(deadline - time.time()) if deadline is not None else None
                expired = remaining is not None and remaining < 60
                if expired or (root / 'STOP').exists():
                    state.update(status='stopped' if (root / 'STOP').exists() else 'budget', current=None)
                    save(state_path, state)
                    emit_event(root, 'terminal', dict(status=state['status'], state=str(state_path)))
                    return
                directory = root / 'runs' / key
                directory.mkdir(parents=True, exist_ok=True)
                config_path = directory / 'config.json'
                policy_path = directory / 'policy.json'
                seed = read(Path(job['config']))
                if not config_path.exists():
                    policy = read(Path(seed['policy']))
                    policy['baseline_revision'] = state['leaders'].get(cell, policy['baseline_revision'])
                    if remaining is not None:
                        policy['timeout'] = min(remaining, policy['timeout'])
                        seed['budget_seconds'] = min(remaining, seed['budget_seconds'])
                    save(policy_path, policy)
                    history = []
                    for previous, attempt in reversed(list(state['attempts'].items())):
                        campaign = attempt.get('campaign')
                        if previous.split('/', 1)[1] == cell and campaign:
                            for row in reversed(read(Path(campaign))['rounds']):
                                if row.get('report_sha256'):
                                    history.append(row['report'])
                            if len(history) >= 8:
                                break
                    seed.update(policy=str(policy_path), prior_evaluations=history[:8])
                    save(config_path, seed)
                policy = read(policy_path)
                state.update(status='running', current=key, cycle=cycle)
                save(state_path, state)
                try:
                    result = run_campaign(config_path, directory / 'campaign',
                                          proposal_protocol=state.get('proposal_protocol', 1))
                    while result['status'] == 'provider_quota':
                        if not wait_for_quota(root, state, state_path, key, directory, result, deadline):
                            return
                        state.update(status='running', current=key)
                        save(state_path, state)
                        result = run_campaign(config_path, directory / 'campaign',
                                              proposal_protocol=state.get('proposal_protocol', 1))
                    outcome = dict(status=result['status'], campaign=str(directory / 'campaign' / 'campaign.json'),
                                   evidence=result.get('evidence'))
                    finalist = seed.get('finalist') or {}
                    can_promote = (result['status'] == 'validated_for_review' if finalist.get('holdout')
                                   else result['status'] in PROMOTABLE)
                    if can_promote:
                        head = promote(Path(policy['repo']), policy['baseline_revision'], result['rounds'][-1])
                        state['leaders'][cell] = head
                        outcome['promoted_revision'] = head
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                    outcome = dict(status='failed', reason=str(error))
                state['attempts'][key] = dict(outcome, finished=True)
                save(state_path, state)
                emit_event(root, key.replace('/', '-'), dict(cell=cell, cycle=cycle, **outcome))
        state.update(status='complete', current=None)
        save(state_path, state)
        emit_event(root, 'terminal', dict(status=state['status'], state=str(state_path)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan', type=Path)
    run(parser.parse_args().plan.resolve())
