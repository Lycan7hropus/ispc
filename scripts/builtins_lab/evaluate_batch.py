# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Screen one batch against a shared policy, then confirm a bounded selection."""

import argparse
from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
import sys
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

import batch_review
import evaluate
import run
from evaluate_queue import pinned_request, save
from harness_campaign import CONFIRM_STATUSES, SCREEN_STATUSES


class BatchState(TypedDict, total=False):
    preparations: list[dict]
    screens: list[dict]
    analysis: dict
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


def run_batch(policy, requests, worker, output, *, limit, audit_slots=0, screen_only=False,
              review=None, auto_review=False, reviewer_model=None, prepare_all=False,
              prepare_only=False, measure_gate=None, aa_retries=0):
    if not 1 <= limit <= len(requests) <= 32 or not 0 <= audit_slots < limit:
        raise ValueError('require 1 <= limit <= candidates <= 32 and 0 <= audit-slots < limit')
    if (prepare_only or aa_retries) and not prepare_all:
        raise ValueError('prepare-only and A/A retries require prepare-all')
    if type(aa_retries) is not int or not 0 <= aa_retries <= 1:
        raise ValueError('A/A retries must be zero or one')
    if prepare_only and (review is not None or auto_review):
        raise ValueError('review requires completed screens')
    if screen_only and review is not None:
        raise ValueError('supply the review when proceeding to selection')
    if review is not None and auto_review:
        raise ValueError('choose either a manual or an automatic review')
    if reviewer_model is not None and not auto_review:
        raise ValueError('reviewer model requires automatic review')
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

    def gate(phase, number):
        return measure_gate(phase, number) if measure_gate is not None else nullcontext()

    def prepare_batch(_):
        preparations, prior = [], []
        for candidate in candidates:
            verify_patch(candidate)
            number, request = candidate['id'], candidate['request']
            directory = output / f'candidate-{number:02d}' / 'screen'
            if (directory / 'preparation.json').is_file():
                report = evaluate.prepared_report(directory, policy, request)
            else:
                with gate('prepare', number):
                    report = evaluate.prepare_screen(policy, request, worker, directory,
                                                     prior_evaluations=tuple(prior))
            path = directory / 'preparation.json'
            preparations.append(dict(id=number, status=report['status'], report=str(path),
                                     sha256=run.sha256(path)))
            if (directory / 'candidate-contexts/builtin-contexts').is_file():
                prior.append(path)
        retain(output / 'preparations.json', {'preparations': preparations})
        return {'preparations': preparations}

    def screen_batch(_):
        screens, prior = [], []
        for candidate in candidates:
            verify_patch(candidate)
            directory = output / f"candidate-{candidate['id']:02d}" / 'screen'
            if prepare_all:
                evaluate.time_prepared_screen(policy, candidate['request'], worker, directory,
                    aa_retries=aa_retries, timing_gate=lambda: gate('screen', candidate['id']))
            elif not directory.exists():
                with gate('screen', candidate['id']):
                    evaluate.evaluate_screen(policy, candidate['request'], worker, directory,
                                             prior_evaluations=tuple(prior))
            row = receipt(directory, 'screen', policy, candidate, SCREEN_STATUSES)
            screens.append(row)
            if (directory / 'candidate-contexts/builtin-contexts').is_file():
                prior.append(Path(row['report']))
        retain(output / 'screens.json', {'screens': screens})
        return {'screens': screens}

    def analyze(state):
        if (output / 'selection.json').exists() and not (output / 'analysis.json').exists():
            return {}
        return {'analysis': batch_review.analyze(output, policy, state['screens'], reviewer_model)}

    def choose(state):
        screens = state['screens']
        plan_path = output / 'selection.json'
        priority = json.loads(plan_path.read_bytes())['priority'] if plan_path.exists() else []
        analysis_path = output / 'analysis.json'
        if not plan_path.exists() and review is None and analysis_path.exists():
            priority = batch_review.saved_priority(analysis_path, run.sha256(output / 'screens.json'))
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
            else:
                with gate('confirmation', number):
                    evaluate.confirm_screened(policy, candidate['request'], worker, source, directory)
            confirmations.append(receipt(directory, 'confirmation', policy, candidate, CONFIRM_STATUSES))
        retain(output / 'confirmations.json', {'confirmations': confirmations})
        return {'confirmations': confirmations}

    graph = StateGraph(BatchState)
    previous = START
    if prepare_all:
        graph.add_node('prepare', prepare_batch)
        graph.add_edge(START, 'prepare')
        previous = 'prepare'
    if not prepare_only:
        graph.add_node('screen', screen_batch)
        graph.add_edge(previous, 'screen')
        previous = 'screen'
    if auto_review:
        graph.add_node('analyze', analyze)
        graph.add_edge(previous, 'analyze')
        previous = 'analyze'
    if screen_only or prepare_only:
        graph.add_edge(previous, END)
    else:
        graph.add_node('select', choose)
        graph.add_node('confirm', confirm_batch)
        graph.add_edge(previous, 'select')
        graph.add_edge('select', 'confirm')
        graph.add_edge('confirm', END)

    frozen = dict(policy=policy, worker=worker, candidates=candidates, limit=limit, audit_slots=audit_slots)
    if prepare_all:
        frozen.update(prepare_all=True, aa_retries=aa_retries)
    with evaluate.worker_lock(output / 'batch.lock'):
        retain(output / 'batch.json', frozen)
        return graph.compile().invoke({})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('requests', type=Path, nargs='+')
    parser.add_argument('--policy', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--worker', required=True)
    parser.add_argument('--limit', type=int, required=True, help='maximum confirmations including audit')
    parser.add_argument('--audit-slots', type=int, default=0, help='sample eligible candidates outside the shortlist')
    parser.add_argument('--screen-only', action='store_true', help='pause before selection (after analysis if requested)')
    parser.add_argument('--prepare-all', action='store_true', help='build the entire group before any timed benchmarks')
    parser.add_argument('--prepare-only', action='store_true', help='pause after preparing the entire group')
    parser.add_argument('--aa-retries', type=int, default=0, choices=(0, 1),
                        help='at most one repeat of a prepared screen with unstable A/A')
    parser.add_argument('--review', type=Path, help='JSON with screens_sha256 and a partial priority list')
    parser.add_argument('--auto-review', action='store_true', help='analyze the screened batch using agy')
    parser.add_argument('--reviewer-model', help='optional model for automatic review')
    args = parser.parse_args()
    try:
        run_batch(json.loads(args.policy.read_bytes()), args.requests, args.worker, args.output, limit=args.limit,
                  audit_slots=args.audit_slots, screen_only=args.screen_only, review=args.review,
                  auto_review=args.auto_review, reviewer_model=args.reviewer_model, aa_retries=args.aa_retries,
                  prepare_all=args.prepare_all or args.prepare_only, prepare_only=args.prepare_only)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        print(f'batch failed: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
