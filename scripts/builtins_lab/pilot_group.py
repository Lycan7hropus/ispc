# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Run and compare one frozen candidate group using shared short measurements."""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import signal
import time

import batch_review
import evaluate
import evaluate_batch
import finalist_validation
import fixture_packet
import run


def read(path):
    return json.loads(path.read_bytes())


class BudgetExpired(KeyboardInterrupt):
    """Stop the worker at the shared host deadline and leave resumable receipts."""


class HostBudget:
    def __init__(self, path, limit):
        self.path, self.limit = path, limit
        self.entries = read(path) if path.is_file() else []
        if self.entries and self.entries[-1]['status'] == 'running':
            self.finish(self.entries[-1], 'interrupted')

    def finish(self, entry, status):
        entry.update(status=status, seconds=min(entry['reserved'], max(0, time.time() - entry['started'])))
        evaluate_batch.save(self.path, self.entries)

    @property
    def used(self):
        return sum(entry['seconds'] for entry in self.entries if entry['status'] != 'running')

    @contextmanager
    def stage(self, phase, candidate):
        remaining = self.limit - self.used
        if remaining <= 0:
            raise BudgetExpired('measurement host budget exhausted')

        def timeout(signum, frame):
            raise BudgetExpired('measurement host budget exhausted')

        entry = dict(phase=phase, candidate=candidate, started=time.time(), reserved=remaining, status='running')
        self.entries.append(entry)
        evaluate_batch.save(self.path, self.entries)
        previous = signal.signal(signal.SIGALRM, timeout)
        signal.setitimer(signal.ITIMER_REAL, remaining)
        status = 'interrupted'
        try:
            yield
            status = 'completed'
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
            self.finish(entry, status)


def load_group(protocol_path, sources_path, target):
    protocol, sources = read(protocol_path), read(sources_path)
    if run.sha256(sources_path) != protocol['source_groups_sha256']:
        raise ValueError('source groups changed after the pilot was frozen')
    group, = (item for item in protocol['groups'] if item['target'] == target)
    policy = group['policy']
    source, = (item for item in sources['groups']
               if item['target'] == target and item['value_type'] == policy['type'])
    packet = fixture_packet.load(policy['packet'], policy['packet_sha256'])
    if (source['baseline'] != policy['baseline_revision'] or source['fixture'] != packet['sha256']
            or target != packet['manifest']['target'] or protocol['reviewer_timeout_seconds'] != 120):
        raise ValueError('source, packet, or review timeout disagrees with the frozen group')
    patches = {item['sha256']: Path(item['patch']) for item in source['candidates']}
    order = group['primary_order']
    if (len(patches) != 4 or len(order) != 4 or len(group['alternate_order']) != 4
            or set(patches) != set(order) or set(patches) != set(group['alternate_order'])
            or any(run.sha256(path) != digest for digest, path in patches.items())):
        raise ValueError('patches or orders changed after the pilot was frozen')
    return protocol, group, [patches[digest] for digest in order]


def comparison_plans(screens, orders, limits, preferred):
    plans = []
    for order_name, order in orders.items():
        by_id = {row['id']: row for row in screens}
        reordered = [by_id[number] for number in order]
        for limit in limits:
            eligible = [row['id'] for row in reordered if row['status'] in evaluate.SCREEN_PROCEEDS]
            for mode, shortlist in (
                ('sequential_queue', eligible[:limit]),
                ('batch_runner', evaluate_batch.select(reordered, limit, 0, [])['confirm']),
                ('batch_review', evaluate_batch.select(reordered, limit, 0, preferred)['confirm']),
            ):
                if mode == 'sequential_queue':
                    actions = []
                    for number in order:
                        actions.extend([('prepare', number), ('screen', number)])
                        if number in shortlist:
                            actions.append(('confirmation', number))
                            if len(shortlist) == limit and number == shortlist[-1]:
                                break
                else:
                    actions = [(phase, number) for phase in ('prepare', 'screen') for number in order]
                    if mode == 'batch_review':
                        actions.append(('review', 0))
                    actions.extend(('confirmation', number) for number in shortlist)
                plans.append(dict(order=order_name, limit=limit, mode=mode,
                                  shortlist=shortlist, actions=[list(action) for action in actions]))
    return plans


def replay(plans, entries, evidence, cap, screen_ids):
    costs, completed = {}, set()
    for entry in entries:
        key = (entry['phase'], entry['candidate'])
        costs[key] = costs.get(key, 0) + entry['seconds']
        if entry['status'] == 'completed':
            completed.add(key)
    result = []
    for plan in plans:
        elapsed, won, ended = 0, [], []
        first = None
        blocker = None
        for phase, number in plan['actions']:
            # The runner has no timing work for gates rejected during preparation.
            key = phase, number
            cost = costs.get(key) if key in completed else None
            if phase == 'screen' and number not in screen_ids:
                cost = 0
            if cost is None or elapsed + cost > cap:
                blocker = dict(phase=phase, candidate=number, reason='no_complete_cost' if cost is None else 'budget')
                break
            elapsed += cost
            ended.append([phase, number])
            label = evidence.get(number, {})
            if phase != 'confirmation' or label.get('status') != 'confirmed_for_review':
                continue
            key = 'finalist', number
            cost = costs.get(key) if key in completed else None
            if cost is None or elapsed + cost > cap:
                blocker = dict(phase='finalist', candidate=number,
                               reason='no_complete_cost' if cost is None else 'budget')
                break
            elapsed += cost
            ended.append(['finalist', number])
            if label.get('validation_status') == finalist_validation.VALIDATED:
                won.append(number)
                if first is None:
                    first = elapsed
        result.append(dict(order=plan['order'], limit=plan['limit'], mode=plan['mode'],
                           host_seconds=round(elapsed, 2), completed=ended, winners=won,
                           first_validated_winner_seconds=first, stopped_before=blocker))
    return result


def launch(protocol_path, sources_path, target, out, holdout):
    protocol, group, patches = load_group(protocol_path, sources_path, target)
    policy, worker = group['policy'], 'group-pilot'
    out.mkdir(parents=True, exist_ok=True)
    label_cap = protocol['host_seconds_session'] // len(protocol['groups'])
    with evaluate.worker_lock(out / 'pilot.lock'), evaluate.worker_lock(Path(protocol['host_lock'])):
        evaluate_batch.retain(out / 'protocol.json', dict(
            protocol_sha256=run.sha256(protocol_path), source_sha256=run.sha256(sources_path), target=target,
            holdout=str(holdout.resolve()), host_seconds=label_cap,
            tools={path.name: run.sha256(path) for path in
                   (Path(__file__), Path(evaluate.__file__), Path(evaluate_batch.__file__),
                    Path(finalist_validation.__file__), Path(batch_review.__file__))}))
        budget = HostBudget(out / 'host-attempts.json', label_cap)
        requests = []
        for number, patch in enumerate(patches, 1):
            request = out / f'request-{number:02d}.json'
            evaluate_batch.retain(request, dict(patch=str(patch), hypothesis=(
                f'Candidate {number} in the frozen {target} {policy["type"]} group. '
                'Compare per-case execution cost against the shared baseline.')))
            requests.append(request)
        state_path = out / 'pilot-state.json'
        status = 'failed'
        try:
            evaluate_batch.save(state_path, dict(status='screening', host_seconds=budget.used))
            batch = evaluate_batch.run_batch(
                policy, requests, worker, out, limit=max(protocol['confirmation_limits']), screen_only=True,
                prepare_all=True, measure_gate=budget.stage, aa_retries=protocol['max_a_a_retries'])
            screens = batch['screens']
            by_id = {row['id']: row for row in screens}
            evaluate_batch.save(state_path, dict(status='reviewing', host_seconds=budget.used))
            if (out / 'analysis.json').is_file():
                analysis = batch_review.analyze(out, policy, screens, None)
            else:
                with budget.stage('review', 0):
                    analysis = batch_review.analyze(out, policy, screens, None)
            preferred = batch_review.saved_priority(out / 'analysis.json', run.sha256(out / 'screens.json'))
            primary = list(range(1, len(patches) + 1))
            ids = dict(zip(group['primary_order'], primary))
            orders = dict(primary=primary, alternate=[ids[digest] for digest in group['alternate_order']])
            plans = comparison_plans(screens, orders, protocol['confirmation_limits'], preferred)
            evaluate_batch.retain(out / 'comparison-plans.json', dict(
                screens_sha256=run.sha256(out / 'screens.json'), analysis_sha256=run.sha256(out / 'analysis.json'),
                plans=plans))
            eligible = [row['id'] for row in screens if row['status'] in evaluate.SCREEN_PROCEEDS]
            rejected = [row['id'] for row in screens if row['status'] in
                        {'screen_regression', 'no_material_improvement'}
                        and ((read(Path(row['report'])).get('screen') or {}).get('aa_gate') or {}).get('passed')]
            sample = sorted(rejected, key=lambda number: evaluate.fingerprint([protocol['random_seed'], number]))[:1]
            default = next(plan['shortlist'] for plan in plans if plan['order'] == 'primary'
                           and plan['mode'] == 'batch_runner' and plan['limit'] == max(protocol['confirmation_limits']))
            deferred = sorted(set(eligible) - set(default),
                              key=lambda number: evaluate.fingerprint([protocol['random_seed'], number]))[:1]
            horizon = list(dict.fromkeys(default + deferred + eligible))
            evaluate_batch.retain(out / 'label-plan.json', dict(eligible=horizon, rejected_audit=sample,
                                                                deferred_audit=deferred))
            evidence = {}
            for number in horizon + sample:
                screen = by_id[number]
                source = Path(screen['report'])
                if run.sha256(source) != screen['sha256']:
                    raise ValueError(f'{source} changed after decisions were frozen')
                request = read(requests[number - 1])
                audit = number in sample
                phase = 'audit' if audit else 'confirmation'
                directory = source.parent.parent / phase
                evaluate_batch.save(state_path, dict(status=phase, candidate=number, host_seconds=budget.used))
                report = run_label(phase, number, policy, request, directory, budget, lambda: evaluate.confirm_screened(
                    policy, request, worker, source, directory, audit_rejected=audit))
                evidence[number] = dict(phase=phase, status=report['status'], report=str(directory / 'evaluation.json'))
                if report['status'] == ('confirmed_for_audit' if audit else 'confirmed_for_review'):
                    validation = source.parent.parent / ('audit-finalist' if audit else 'finalist')
                    output = directory / 'evaluation.json'
                    result = run_label('audit-finalist' if audit else 'finalist', number, policy, request, validation, budget, lambda: finalist_validation.validate_finalist(
                                           policy, request, worker, output, validation, holdout=holdout,
                                           host_runnable=True, audit_rejected=audit))
                    evidence[number].update(validation_status=result['status'],
                                            validation=str(validation / 'evaluation.json'))
                evaluate_batch.save(out / 'labels.json', evidence)
            replayed = replay(plans, budget.entries, evidence, protocol['host_seconds_per_group'],
                              {row['id'] for row in screens if 'screen' in read(Path(row['report']))})
            evaluate_batch.save(out / 'comparison.json', dict(
                review=analysis['status'], qualified=len(eligible), comparison_scope='replayed_from_same_measurements',
                host_seconds=round(budget.used, 2), arms=replayed, labels=evidence,
                verified_statistical_false_rejections=[
                    number for number in sample
                    if evidence[number].get('validation_status') == finalist_validation.AUDIT_VALIDATED]))
            status = 'complete'
        except BudgetExpired:
            status = 'host_budget_exhausted'
        except KeyboardInterrupt:
            status = 'interrupted'
            raise
        finally:
            evaluate_batch.save(state_path, dict(status=status, host_seconds=round(budget.used, 2)))
    return status


def run_label(phase, number, policy, request, directory, budget, action):
    receipt_phase = {'finalist': finalist_validation.PHASE,
                     'audit-finalist': finalist_validation.AUDIT_PHASE}.get(phase, phase)
    evaluate.archive_interrupted(directory, receipt_phase, policy, request)
    if directory.exists():
        return action()
    with budget.stage(phase, number):
        return action()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('protocol', type=Path)
    parser.add_argument('sources', type=Path)
    parser.add_argument('--target', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--holdout', type=Path, required=True)
    parser.add_argument('--check-inputs', action='store_true')
    args = parser.parse_args()
    if args.check_inputs:
        load_group(args.protocol, args.sources, args.target)
        if not args.holdout.is_dir():
            parser.error('holdout directory missing')
        print('Frozen group inputs verified')
        return
    def interrupt(signum, frame):
        raise KeyboardInterrupt('pilot cancellation requested')

    signal.signal(signal.SIGTERM, interrupt)
    print(launch(args.protocol, args.sources, args.target, args.output.resolve(), args.holdout), flush=True)


if __name__ == '__main__':
    main()
