# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Screen one batch against a shared policy, then confirm a bounded selection."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

import evaluate
import run
from evaluate_queue import pinned_request, save
from harness_campaign import CONFIRM_STATUSES, SCREEN_STATUSES


class BatchState(TypedDict, total=False):
    screens: list[dict]
    selection: dict
    confirmations: list[dict]


def retain(path, value):
    if path.exists():
        if json.loads(path.read_bytes()) != value:
            raise ValueError(f'{path} differs from the frozen batch')
    else:
        save(path, value)


def receipt(directory, phase, policy, candidate, statuses):
    report = evaluate.finished_report(directory, phase, policy, candidate['request'])
    path = directory / 'evaluation.json'
    if (report is None or report.get('status') not in statuses
            or report.get('patch_sha256') != candidate['patch_sha256']
            or report.get('fixture_packet', {}).get('sha256') != policy['packet_sha256']):
        raise ValueError(f'{path} disagrees with the frozen batch')
    return dict(id=candidate['id'], status=report['status'], report=str(path),
                sha256=run.sha256(path))


def select(screens, limit, audit_slots, preferred):
    eligible = [row['id'] for row in screens if row['status'] in evaluate.SCREEN_PROCEEDS]
    if len(set(preferred)) != len(preferred) or not set(preferred) <= set(eligible):
        raise ValueError('review priority must list distinct eligible candidate IDs')
    default = [row['id'] for status in evaluate.SCREEN_PROCEEDS
               for row in screens if row['status'] == status]
    ordered = preferred + [candidate for candidate in default if candidate not in preferred]
    if len(ordered) <= limit:
        return dict(confirm=ordered, audit=[], deferred=[])
    shortlist = ordered[:limit - audit_slots]
    remainder = ordered[len(shortlist):]
    seed = evaluate.fingerprint(screens)
    audit = sorted(remainder, key=lambda candidate: evaluate.fingerprint([seed, candidate]))[:audit_slots]
    return dict(confirm=shortlist + audit, audit=audit,
                deferred=[candidate for candidate in remainder if candidate not in audit])


def run_batch(policy, requests, worker, output, *, limit, audit_slots=0, screen_only=False, review=None):
    if not 1 <= limit <= len(requests) <= 32 or not 0 <= audit_slots < limit:
        raise ValueError('require 1 <= limit <= candidates <= 32 and 0 <= audit-slots < limit')
    if screen_only and review is not None:
        raise ValueError('supply the review when proceeding to selection')
    evaluate.validate_policy(policy)
    if not policy.get('screen') or not policy.get('packet_sha256'):
        raise ValueError('batch requires a frozen screen profile and fixture packet')
    inputs = {}
    candidates = []
    for number, path in enumerate(requests, 1):
        request = pinned_request(path, inputs)
        candidates.append(dict(id=number, request=request, patch_sha256=inputs[request['patch']]))
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)

    def verify_patch(candidate):
        if run.sha256(Path(candidate['request']['patch'])) != candidate['patch_sha256']:
            raise ValueError(f"patch changed for candidate {candidate['id']}")

    def screen_batch(_):
        screens, prior = [], []
        for candidate in candidates:
            verify_patch(candidate)
            directory = output / f"candidate-{candidate['id']:02d}" / 'screen'
            if not directory.exists():
                evaluate.evaluate_screen(policy, candidate['request'], worker, directory,
                                         prior_evaluations=tuple(prior))
            row = receipt(directory, 'screen', policy, candidate, SCREEN_STATUSES)
            screens.append(row)
            if (directory / 'candidate-contexts/builtin-contexts').is_file():
                prior.append(Path(row['report']))
        retain(output / 'screens.json', {'screens': screens})
        return {'screens': screens}

    def choose(state):
        screens = state['screens']
        plan_path = output / 'selection.json'
        priority = json.loads(plan_path.read_bytes())['priority'] if plan_path.exists() else []
        if review is not None:
            data = json.loads(review.read_bytes())
            if (set(data) != {'screens_sha256', 'priority'} or not isinstance(data['priority'], list)
                    or any(type(candidate) is not int for candidate in data['priority'])
                    or data['screens_sha256'] != run.sha256(output / 'screens.json')):
                raise ValueError('review must name the current screens digest and a priority list')
            priority = data['priority']
        plan = dict(screens_sha256=run.sha256(output / 'screens.json'), priority=priority,
                    **select(screens, limit, audit_slots, priority))
        retain(plan_path, plan)
        return {'selection': plan}

    def confirm_batch(state):
        confirmations = []
        for number in state['selection']['confirm']:
            candidate, screen = candidates[number - 1], state['screens'][number - 1]
            verify_patch(candidate)
            source = Path(screen['report'])
            if run.sha256(source) != screen['sha256']:
                raise ValueError(f'{source} changed after selection')
            directory = source.parent.parent / 'confirmation'
            if directory.exists():
                receipt(directory, 'confirmation', policy, candidate, CONFIRM_STATUSES)
            evaluate.confirm_screened(policy, candidate['request'], worker, source, directory)
            confirmations.append(receipt(directory, 'confirmation', policy, candidate, CONFIRM_STATUSES))
        retain(output / 'confirmations.json', {'confirmations': confirmations})
        return {'confirmations': confirmations}

    graph = StateGraph(BatchState)
    graph.add_node('screen', screen_batch)
    graph.add_edge(START, 'screen')
    if screen_only:
        graph.add_edge('screen', END)
    else:
        graph.add_node('select', choose)
        graph.add_node('confirm', confirm_batch)
        graph.add_edge('screen', 'select')
        graph.add_edge('select', 'confirm')
        graph.add_edge('confirm', END)

    with evaluate.worker_lock(output / 'batch.lock'):
        retain(output / 'batch.json', dict(policy=policy, worker=worker, candidates=candidates,
                                          limit=limit, audit_slots=audit_slots))
        return graph.compile().invoke({})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('requests', type=Path, nargs='+')
    parser.add_argument('--policy', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--worker', required=True)
    parser.add_argument('--limit', type=int, required=True, help='maximum confirmations including audit')
    parser.add_argument('--audit-slots', type=int, default=0, help='sample eligible candidates outside the shortlist')
    parser.add_argument('--screen-only', action='store_true', help='pause after writing screens.json')
    parser.add_argument('--review', type=Path, help='JSON with screens_sha256 and a partial priority list')
    args = parser.parse_args()
    try:
        run_batch(json.loads(args.policy.read_bytes()), args.requests, args.worker, args.output, limit=args.limit,
                  audit_slots=args.audit_slots, screen_only=args.screen_only, review=args.review)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        print(f'batch failed: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
