#!/usr/bin/env python3
# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Offline cost baseline and short-profile calibration from archived POPCNT evidence.

Reads supervisor queues, their campaign rounds and evaluation reports, and the
state of the upstream PR comparison. Writes one JSON report and never writes
inside the archives.

Stage time comes from file modification times. A step's log is last written when
the step ends, so a stage lasts from the previous event to its own last write. A
silent step's time lands in the next stage, and lock waits count toward the stage
that waited. A stage that did not run has `"missing": "not_run"`. A stage that ran
without a timestamped artifact has `"missing": "unavailable"`. Neither is zero.

Calibration replays the first N archived A/B pairs of each report with the bounds
a short profile knows before timing (policy min_gain/max_regression, no A/A or
layout excursion) and compares the early decision with the archived verdict. The
discovery prefix overlaps the data behind that verdict. For known winners the
confirmation prefix is an independent sample. Upstream PR targets are finalists
and are reported separately, never pooled with campaign rounds.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import statistics

import paired
import screen

SCHEMA = 1
PROFILES = (10, 20, 40)
WINNER = 'confirmed_for_review'
LOSERS = ('regression', 'no_material_improvement')
STAGES = ('proposal', 'admission', 'setup', 'baseline_compile', 'baseline_lit', 'baseline_oracle',
          'compile', 'oracle', 'inventory', 'lit', 'functional', 'dedupe', 'layout_build',
          'checks', 'aa', 'layout', 'ab', 'confirmation', 'decision')
MEASUREMENT = ('checks', 'aa', 'layout', 'ab', 'confirmation')
STEP_STAGE = {
    'worktree': 'setup', 'patch-check': 'setup', 'submodules': 'setup', 'configure': 'setup',
    'patch-apply': 'setup', 'baseline-build': 'baseline_compile', 'baseline-lit': 'baseline_lit',
    'baseline-fixture': 'baseline_oracle', 'candidate-build': 'compile', 'candidate-fixture': 'oracle',
    'candidate-lit': 'lit', 'candidate-functional': 'functional', 'baseline-layout-pad': 'layout_build',
    'baseline-layout-link': 'layout_build', 'baseline-layout-inventory': 'layout_build',
}
PAIR_FILE = re.compile(r'^(recovery-aa|aa|layout|ab)-\d{3}-(?:first|second)\.(?:json|log)$')
CHECK_FILE = re.compile(r'^(?:recovery-)?check-\d+\.log$')


def step_stage(label):
    if label in STEP_STAGE:
        return STEP_STAGE[label]
    if label.endswith('-inventory'):
        return 'inventory'
    if label.endswith('-emission'):
        return 'dedupe'
    return 'setup'


class Archive:
    """Read-only access that records the digest of every file it parses."""

    def __init__(self):
        self.inputs = {}

    def json(self, path):
        path = Path(path)
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return None
        self.inputs[str(path)] = hashlib.sha256(raw).hexdigest()
        return json.loads(raw)


def mtime(path):
    try:
        return Path(path).stat().st_mtime
    except FileNotFoundError:
        return None


def paired_events(directory, stage=None):
    """(stage, mtime) for every pair and check file of one paired.experiment directory."""
    events = []
    if not Path(directory).is_dir():
        return events
    for entry in os.scandir(directory):
        match = PAIR_FILE.match(entry.name)
        if match:
            events.append((stage or match[1].removeprefix('recovery-'), entry.stat().st_mtime))
        elif CHECK_FILE.match(entry.name):
            events.append((stage or 'checks', entry.stat().st_mtime))
    return events


def attribute(anchor, events):
    """Charge each gap between consecutive events to the later event's stage."""
    totals, last = {}, anchor
    for when, stage in sorted((when, stage) for stage, when in events):
        totals[stage] = totals.get(stage, 0.0) + max(0.0, when - last)
        last = max(last, when)
    return totals


def stage_table(totals, expected):
    table = {}
    for stage in STAGES:
        if stage in totals:
            table[stage] = {'seconds': round(totals[stage], 3)}
        else:
            table[stage] = {'seconds': None, 'missing': 'unavailable' if stage in expected else 'not_run'}
    return table


def span(start, end):
    return None if start is None or end is None else round(end - start, 3)


def discovery_arms(report):
    """Stages a discovery report shows it ran; a failed A/A gate or a running report has no A/B."""
    return {'checks'} | {arm for arm, key in (('aa', 'aa_arm'), ('layout', 'layout_arm'), ('ab', 'cases'))
                         if key in report}


def measurement_seconds(stages):
    ran = [stages[s] for s in MEASUREMENT if stages[s].get('missing') != 'not_run']
    if not ran or any(s['seconds'] is None for s in ran):
        return None
    return round(sum(s['seconds'] for s in ran), 3)


def round_timing(round_dir, evaluation, discovery, confirmation):
    """Stage seconds for one campaign round from proposal dispatch to the written verdict."""
    proposal = round_dir / 'proposal'
    started = mtime(proposal / 'evidence' / 'task.txt')
    proposed = max((t for t in (mtime(proposal / 'evidence' / 'dispatch.json'),
                                mtime(proposal / 'agent' / 'proposals.json')) if t is not None), default=None)
    totals, expected = {}, {'proposal'}
    if started is not None and proposed is not None:
        totals['proposal'] = proposed - started
    edir = round_dir / 'evaluation'
    requested = mtime(edir / 'request.json')
    decided = mtime(edir / 'evaluation.json')
    if evaluation is not None:
        expected |= {'admission', 'decision'}
        if proposed is not None and requested is not None:
            totals['admission'] = max(0.0, requested - proposed)
        steps = evaluation.get('steps', [])
        events = [(step_stage(label), mtime(edir / f'{label}.log')) for label in steps]
        expected |= {stage for stage, _ in events}
        if discovery is not None:
            expected |= discovery_arms(discovery)
            events.append(('checks', mtime(edir / 'discovery-job.json')))
            events += paired_events(edir / 'discovery')
        if confirmation is not None:
            expected.add('confirmation')
            events.append(('confirmation', mtime(edir / 'confirmation-job.json')))
            events += paired_events(edir / 'confirmation', 'confirmation')
        events.append(('decision', decided))
        if requested is not None:
            totals.update(attribute(requested, [(s, t) for s, t in events if t is not None]))
    stages = stage_table(totals, expected)
    pairs = (discovery or {}).get('job', {}).get('pairs')
    ab = stages['ab']['seconds']
    return {
        'stages': stages,
        'evaluation_seconds': span(requested, decided),
        'proposal_to_decision_seconds': span(started, decided),
        'measurement_seconds': measurement_seconds(stages),
        'ab_seconds_per_process': round(ab / (2 * pairs), 4) if ab and pairs else None,
        'source': 'file_mtime',
    }


def reproduce(report):
    """Recompute archived case and overall verdicts from raw pairs, CIs and frozen thresholds."""
    job, problems = report['job'], []
    for row in report['cases']:
        ratios = [c / b for b, c in zip(row['baseline_seconds'], row['candidate_seconds'])]
        if abs(screen.trimmed_mean(ratios) - row['trimmed_mean_ratio']) > 1e-9:
            problems.append(f"{row['name']}: trimmed mean differs from raw pairs")
        if paired.verdict(row, row['threshold']) != row['status']:
            problems.append(f"{row['name']}: case verdict differs")
    status = paired.overall(report['cases'], job.get('control_cases', []), job.get('regression_only_cases', []))
    if status != report['status']:
        problems.append(f"overall {status} != archived {report['status']}")
    return problems


def early(report, pairs):
    """Decision from the first `pairs` A/B pairs under the policy bounds alone."""
    job = report['job']
    bound = {'gain': job['min_gain'], 'regression': job['max_regression']}
    controls, guard = job.get('control_cases', []), job.get('regression_only_cases', [])
    cases = {}
    for row in sorted(report['cases'], key=lambda row: row['name']):
        if len(row['baseline_seconds']) < pairs:
            return {'decision': 'insufficient_pairs', 'cases': {}}
        summary = paired.summarize({'first': row['baseline_seconds'][:pairs],
                                    'second': row['candidate_seconds'][:pairs]})
        cases[row['name']] = {'status': paired.verdict(summary, bound), 'final': row['status'],
                              'ci95': [round(x, 5) for x in summary['ci95']],
                              'trimmed_mean_ratio': round(summary['trimmed_mean_ratio'], 5)}
    rows = [{'name': name, 'status': case['status']} for name, case in cases.items()]
    hopeful = [name for name in cases if name not in controls and name not in guard]
    if paired.overall(rows, controls, guard) == 'regression':
        decision = 'reject_regression'
    elif all(cases[name]['ci95'][0] >= 1 - bound['gain'] for name in hopeful):
        decision = 'reject_no_gain'
    else:
        decision = 'advance'
    return {'decision': decision, 'cases': cases}


def calibrate(report, profiles):
    if not report or not report.get('cases'):
        return None
    return {str(n): early(report, n) for n in profiles}


def phase(report):
    if report is None:
        return None
    return {'status': report.get('status'), 'pairs': report.get('job', {}).get('pairs'),
            'cases': len(report.get('cases', [])),
            'aa_attempts': [attempt['gate']['passed'] for attempt in report.get('aa_attempts', [])],
            'reproduction_problems': reproduce(report) if report.get('cases') else []}


def campaign_rounds(archive, supervisors, profiles):
    """Every round of every campaign that the supervisors reference, once per campaign."""
    campaigns, attempts = set(), []
    for path in supervisors:
        state = archive.json(path)
        if state is None:
            raise FileNotFoundError(path)
        for key, attempt in state['attempts'].items():
            campaigns.add(attempt['campaign'])
            attempts.append({'attempt': key, **attempt})
        attempts.extend({'leader': cell, 'revision': revision} for cell, revision in state.get('leaders', {}).items())
    root = os.path.commonpath([str(Path(p).parent) for p in [*supervisors, *campaigns]])
    rounds = []
    for path in sorted(campaigns):
        campaign = archive.json(path)
        if campaign is None:
            rounds.append({'id': os.path.relpath(Path(path).parent, root), 'campaign': path,
                           'verdict': 'campaign_missing'})
            continue
        for item in campaign.get('rounds', []):
            round_dir = Path(path).parent / f"round-{item['number']:02d}"
            missing = []

            def load(reference):
                if not reference:
                    return None
                data = archive.json(reference)
                if data is None:
                    missing.append(reference)
                return data

            evaluation = load(item.get('report'))
            discovery = load(((evaluation or {}).get('discovery') or {}).get('report'))
            confirmation = load(((evaluation or {}).get('confirmation') or {}).get('report'))
            steps = (evaluation or {}).get('steps', [])
            status = (evaluation or {}).get('status')
            rounds.append({
                'id': os.path.relpath(round_dir, root),
                'cell': campaign['cell'],
                'campaign': path,
                'round': item['number'],
                'verdict': item.get('verdict') or 'undecided',
                'evaluation_status': status,
                'baseline_cache_hit': (evaluation or {}).get('baseline_cache_hit'),
                'failure_stage': (step_stage(steps[-1]) if status == 'failed' and steps
                                  else 'dedupe' if status == 'duplicate_emission' else None),
                'error': (evaluation or {}).get('error'),
                'evidence_missing': missing,
                'timing': round_timing(round_dir, evaluation, discovery, confirmation),
                'discovery': phase(discovery),
                'confirmation': phase(confirmation),
                'early': {'discovery': calibrate(discovery, profiles),
                          'confirmation': calibrate(confirmation, profiles)},
            })
    rounds.sort(key=lambda r: (r.get('cell', ''), r['id']))
    return rounds, attempts


def pr8_targets(archive, state_path, profiles):
    state = archive.json(state_path)
    if state is None:
        raise FileNotFoundError(state_path)
    base = Path(state_path).parent
    compilers = {}
    for side in ('base', 'head'):
        configured, built = mtime(base / side / 'configure.log'), mtime(base / side / 'build.log')
        compilers[side] = {'setup_seconds': span(mtime(base / side / 'submodules.log'), configured),
                           'compile_seconds': span(configured, built), 'source': 'file_mtime'}
    targets = []
    for name, entry in sorted(state['targets'].items()):
        discovery = archive.json(entry['discovery'])
        confirmation = archive.json(entry['confirmation'])
        upstream, confirm_dir = Path(entry['discovery']).parent, Path(entry['confirmation']).parent
        events = paired_events(upstream) + paired_events(confirm_dir, 'confirmation')
        expected = set()
        if discovery is not None:
            expected |= discovery_arms(discovery)
        if confirmation is not None:
            expected.add('confirmation')
        anchor = mtime(upstream / 'job.json')
        stages = stage_table(attribute(anchor, events) if anchor is not None else {}, expected)
        stages = {s: stages[s] for s in MEASUREMENT}
        stages['oracle'] = {'seconds': None, 'missing': 'unavailable'}
        targets.append({
            'target': name, 'status': entry['status'],
            'timing': {'stages': stages, 'measurement_seconds': measurement_seconds(stages), 'source': 'file_mtime'},
            'discovery': phase(discovery), 'confirmation': phase(confirmation),
            'case_status': {row['name']: row['status'] for row in (discovery or {}).get('cases', [])},
            'early': {'discovery': calibrate(discovery, profiles), 'confirmation': calibrate(confirmation, profiles)},
        })
    return {'state': str(state_path), 'status': state.get('status'), 'compilers': compilers, 'targets': targets}


def summarize_profile(items, pairs, rate_of, full_cost):
    """Early decisions against definitive classes for one group and one profile."""
    out = {'decisions': {}, 'case_agreement': {}, 'false_rejections_of_known_winners': {},
           'correct_rejections': 0, 'losers_advanced': 0}
    projected = saved = 0.0
    costed = 0
    for item in items:
        klass = item['class']
        for which in ('discovery', 'confirmation'):
            result = (item['early'][which] or {}).get(str(pairs))
            if result is None:
                continue
            key = f"{which}:{klass}:{result['decision']}"
            out['decisions'][key] = out['decisions'].get(key, 0) + 1
            for case in result['cases'].values():
                agree = f"{which}:{case['status']}->{case['final']}"
                out['case_agreement'][agree] = out['case_agreement'].get(agree, 0) + 1
            rejected = result['decision'].startswith('reject')
            if klass == 'winner' and rejected:
                out['false_rejections_of_known_winners'].setdefault(which, []).append(item['id'])
            if which == 'discovery' and klass == 'loser':
                out['correct_rejections' if rejected else 'losers_advanced'] += 1
            if which == 'discovery':
                rate, full = rate_of(item), full_cost(item)
                if rate is not None and full is not None:
                    costed += 1
                    short = 2 * pairs * rate
                    projected += short
                    saved += full if rejected and klass == 'loser' else 0.0
    out['false_rejection_count'] = sum(len(v) for v in out['false_rejections_of_known_winners'].values())
    out['projected_cost'] = {
        'rounds_costed': costed, 'short_profile_seconds': round(projected, 1),
        'skipped_full_measurement_seconds': round(saved, 1), 'net_seconds_saved': round(saved - projected, 1),
        'basis': 'short profile = 2*pairs*measured A/B seconds per process of that round; '
                 'skipped = measured checks+A/A+layout+A/B of rejected losers',
    }
    out['decisions'] = dict(sorted(out['decisions'].items()))
    out['case_agreement'] = dict(sorted(out['case_agreement'].items()))
    return out


def classify(verdict):
    return 'winner' if verdict in (WINNER, 'candidate_for_confirmation') else 'loser' if verdict in LOSERS else 'other'


def stage_summary(rounds):
    """Per definitive verdict and stage: observed rounds, unavailable rounds, total and median seconds."""
    table = {}
    for item in rounds:
        stages = item.get('timing', {}).get('stages', {})
        for stage, value in stages.items():
            row = table.setdefault(item['verdict'], {}).setdefault(stage, {'observed': [], 'unavailable': 0})
            if value['seconds'] is not None:
                row['observed'].append(value['seconds'])
            elif value['missing'] == 'unavailable':
                row['unavailable'] += 1
    for verdict, stages in table.items():
        for stage, row in list(stages.items()):
            seen = row.pop('observed')
            if not seen and not row['unavailable']:
                del stages[stage]
                continue
            row.update(rounds_observed=len(seen), total_seconds=round(sum(seen), 1),
                       median_seconds=round(statistics.median(seen), 1) if seen else None)
    counts = {}
    for item in rounds:
        counts[item['verdict']] = counts.get(item['verdict'], 0) + 1
    return {'rounds_by_verdict': dict(sorted(counts.items())),
            'stages_by_verdict': {v: table[v] for v in sorted(table)}}


def recommend(summary, winners, profiles):
    winners_seen = summary['denominators']['winners_with_discovery_ab']
    eligible = [n for n in profiles if summary['profiles'][str(n)]['false_rejection_count'] == 0
                and summary['profiles'][str(n)]['correct_rejections'] > 0]
    if not eligible:
        return {'pairs': None, 'reason': 'every replayed profile rejected a known winner or rejected no loser'}
    pairs = min(eligible)
    chosen = summary['profiles'][str(pairs)]
    return {
        'pairs': pairs,
        'bound': 'policy min_gain/max_regression; no A/A or layout excursion before the short run',
        'reject_when': 'any non-control case CI_low > 1 + max_regression, or every non-control case '
                       'CI_low >= 1 - min_gain; otherwise run the full frozen protocol',
        'correct_rejections': chosen['correct_rejections'],
        'losers_advanced': chosen['losers_advanced'],
        'false_rejections_of_known_winners': 0,
        'known_winners_checked': winners_seen,
        'false_rejection_rate_upper95': round(1 - 0.05 ** (1 / winners_seen), 3) if winners_seen else None,
        'finalist_false_rejections': winners.get(str(pairs)),
        'projected_cost': chosen['projected_cost'],
        'limitations': [
            'in-sample: the discovery prefix is part of the data behind the archived verdict',
            'confirmation prefixes are independent but exist only for winners',
            'pairs come from runs that were preceded by A/A and layout arms on a warm host',
            'thresholds and profiles were fixed before this replay; no T0 screen data is used',
        ],
    }


def build_report(supervisors, pr8_state, profiles=PROFILES):
    archive = Archive()
    rounds, attempts = campaign_rounds(archive, supervisors, profiles)
    pr8 = pr8_targets(archive, pr8_state, profiles) if pr8_state else None
    for item in rounds:
        item['class'] = classify(item['verdict'])
    with_ab = [r for r in rounds if r.get('early', {}).get('discovery')]

    def rate_of(item):
        return item['timing']['ab_seconds_per_process']

    def full_cost(item):
        stages = item['timing']['stages']
        parts = [stages[s]['seconds'] for s in ('checks', 'aa', 'layout', 'ab')
                 if stages[s].get('missing') != 'not_run']
        return None if not parts or None in parts else sum(parts)

    calibration = {
        'denominators': {
            'rounds': len(rounds),
            'rounds_with_discovery_ab': len(with_ab),
            'winners_with_discovery_ab': sum(r['class'] == 'winner' for r in with_ab),
            'losers_with_discovery_ab': sum(r['class'] == 'loser' for r in with_ab),
            'winners_with_confirmation_ab': sum(r['class'] == 'winner' and bool(r['early']['confirmation'])
                                                for r in with_ab),
        },
        'profiles': {str(n): summarize_profile(with_ab, n, rate_of, full_cost) for n in profiles},
    }
    finalists = {}
    if pr8:
        items = [{'id': t['target'], 'class': classify(t['status']), 'early': t['early']} for t in pr8['targets']]
        for n in profiles:
            finalists[str(n)] = summarize_profile(items, n, lambda _: None, lambda _: None)
        pr8['calibration'] = finalists
        cases = [s for t in pr8['targets'] for s in t['case_status'].values()]
        pr8['discovery_cases'] = {'total': len(cases), 'improvement': cases.count('improvement'),
                                  'regression': cases.count('regression')}
    reproduction = [f"{r['id']}:{which}:{p}" for r in rounds for which in ('discovery', 'confirmation')
                    for p in (r.get(which) or {}).get('reproduction_problems', [])]
    if pr8:
        reproduction += [f"pr8/{t['target']}:{which}:{p}" for t in pr8['targets']
                         for which in ('discovery', 'confirmation')
                         for p in (t.get(which) or {}).get('reproduction_problems', [])]
    confirmed = {a['promoted_revision'] for a in attempts if a.get('status') == WINNER and a.get('promoted_revision')}
    leaders = [a for a in attempts if 'leader' in a]
    return {
        'schema': SCHEMA,
        'profiles': list(profiles),
        'checks': {
            'archived_verdict_reproduction_problems': reproduction,
            'leaders_without_confirmed_attempt': sorted(f"{a['leader']}={a['revision']}" for a in leaders
                                                        if a['revision'] not in confirmed),
            'leaders': len({(a['leader'], a['revision']) for a in leaders}),
            'rounds_with_failed_aa_attempt': [r['id'] for r in rounds
                                              if False in ((r.get('discovery') or {}).get('aa_attempts') or [])],
        },
        'cost': stage_summary(rounds),
        'calibration': calibration,
        'recommendation': recommend(calibration, {k: v['false_rejection_count'] for k, v in finalists.items()},
                                    profiles),
        'pr8_upstream': pr8,
        'rounds': rounds,
        'inputs': dict(sorted(archive.inputs.items())),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--supervisor', action='append', required=True, type=Path,
                        help='supervisor.json of a POPCNT family queue; repeat for several')
    parser.add_argument('--pr8-state', type=Path, help='state.json of the upstream PR comparison')
    parser.add_argument('--profiles', type=int, nargs='+', default=list(PROFILES),
                        help='early A/B pair counts to replay (even numbers keep AB/BA balance)')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    if any(n < 2 or n % 2 for n in args.profiles):
        parser.error('profiles must be even pair counts of at least 2')
    report = build_report(args.supervisor, args.pr8_state, tuple(sorted(set(args.profiles))))
    output = args.output.resolve()
    archived = {Path(p).resolve().parent for p in report['inputs']}
    if any(output.is_relative_to(directory) for directory in archived):
        parser.error(f'refusing to write inside an archive directory: {output}')
    draft = output.with_suffix(output.suffix + '.tmp')
    draft.write_text(json.dumps(report, indent=1, sort_keys=True) + '\n')
    draft.replace(output)
    rec = report['recommendation']
    print(json.dumps({'output': str(output), 'rounds': report['calibration']['denominators'],
                      'recommended_pairs': rec['pairs'],
                      'reproduction_problems': len(report['checks']['archived_verdict_reproduction_problems'])}))


if __name__ == '__main__':
    main()
