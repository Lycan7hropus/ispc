# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Build a POPCNT family research snapshot from the codegen and evaluator archives."""

import argparse
import hashlib
import json
import re
from pathlib import Path

from campaign_research import FamilyState


def load(path):
    return json.loads(path.read_bytes())


def evaluation_attempt(path, report):
    policy = report['policy']
    request = report.get('request', {})
    attempt = dict(status=report['status'], evidence=str(path),
                   baseline_revision=policy.get('baseline_revision'),
                   llvm=Path(policy.get('llvm', '')).parent.name,
                   hypothesis=request.get('hypothesis'), patch_sha256=report.get('patch_sha256'))
    stage = report.get('confirmation') or report.get('discovery') or {}
    if stage.get('aa_gate') is not None:
        attempt['aa_gate'] = stage['aa_gate']
    if stage.get('report'):
        stage_path = Path(stage['report'])
        if stage_path.is_file():
            measured = load(stage_path)
            attempt['measurement'] = dict(
                evidence=str(stage_path), phase=measured.get('phase'),
                metric=measured.get('job', {}).get('metric'),
                cases=[{key: case[key] for key in ('name', 'status', 'trimmed_mean_ratio', 'ci95')
                        if key in case} for case in measured.get('cases', [])],
            )
    if report['status'] == 'confirmed_for_review' and attempt['patch_sha256']:
        for patch in (path.parent / 'candidate.patch', Path(request.get('patch') or '/dev/null')):
            if patch.is_file():
                raw = patch.read_bytes()
                if hashlib.sha256(raw).hexdigest() == attempt['patch_sha256']:
                    attempt['implementation_excerpt'] = raw[:4500].decode('utf-8', errors='replace')
                    attempt['excerpt_truncated'] = len(raw) > 4500
                    break
    return attempt


def legacy_cases(cases):
    return {name: {key: stats[key] for key in ('status', 'median', 'ci95') if key in stats}
            for name, stats in cases.items()}


def historical_attempts(archive):
    for path in sorted(archive.glob('popcnt-*/**/summary.json')):
        config_path = path.with_name('config.json')
        if not config_path.is_file():
            continue
        config = load(config_path)
        summary = load(path)
        for case in config.get('cases', []):
            result = summary.get(case['id'], {})
            if 'ab' not in result:
                continue
            kind = re.search(r'(?:^|-)i(32|64)(?:-|$)', case['id'])
            if kind is None:
                raise ValueError(f'unknown POPCNT type for {case["id"]} in {path}')
            type_name = 'int' + kind[1]
            target = case['target']
            # The compiler accepts the old sse4-* spelling for SSE4.2.
            if target.startswith('sse4-'):
                target = 'sse4.2-' + target.removeprefix('sse4-')
            yield (target, type_name, 'varying'), dict(
                status=result['disposition'], evidence=str(path), case=case['id'],
                baseline=case['baseline'], candidate=case['candidate'],
                control_valid=result['control_valid'], measured_cases=legacy_cases(result['ab'] or {}),
            )

    official = archive / 'popcnt-official-avx2-x16-001/timing-001/report.json'
    if official.is_file():
        result = load(official)
        cases = legacy_cases(result['arms']['ab']['cases'])
        for form in ('uniform', 'varying'):
            for type_name in ('int32', 'int64'):
                measured = {key: value for key, value in cases.items()
                            if key.startswith(f'popcnt_stdlib_{form}_{type_name}_')}
                if measured:
                    yield ('avx2-i32x16', type_name, form), dict(
                        status='official_comparison', evidence=str(official),
                        control_valid=result['control_valid'], measured_cases=measured,
                    )


def family_state(inventory_path, archive, historical_archive=None):
    inventory = load(inventory_path)
    rows = {}
    for target, entry in sorted(inventory['targets'].items()):
        for cell, codegen in sorted(entry['cells'].items()):
            form, kind = cell.split('_')
            type_name = 'int' + kind[1:]
            baseline = dict(
                source=entry[f'{form}_builtin_source'],
                default_cpu=entry['default_cpu'],
                host_reason=entry['runnable_reason'],
                lowering={key: value for key, value in codegen.items() if key.startswith('class')},
                instruction_counts={key: value['total'] for key, value in codegen.items()
                                    if isinstance(value, dict) and 'total' in value},
            )
            rows[target, type_name, form] = dict(
                target=target, type=type_name, form=form, baseline=baseline, attempts=[],
                host_runnable=entry['native_runnable_on_host'],
                status='codegen_only' if entry['native_runnable_on_host'] else 'host_unsupported',
            )
    for path in sorted(archive.glob('popcnt-*/**/evaluation.json')):
        report = load(path)
        policy = report.get('policy', {})
        packet = report.get('fixture_packet', {}).get('manifest')
        if not packet and policy.get('packet') and Path(policy['packet']).is_file():
            packet = load(Path(policy['packet']))
        if not packet or not packet['name'].startswith('popcnt_'):
            continue
        target, type_name = packet['target'], policy['type']
        row = rows.setdefault((target, type_name, 'varying'), dict(
            target=target, type=type_name, form='varying', host_runnable=None,
            status='evaluation_recorded', attempts=[],
        ))
        row['attempts'].append(evaluation_attempt(path, report))
        if report['status'] == 'confirmed_for_review':
            row['status'] = 'confirmed_for_review'
        elif row['status'] == 'codegen_only':
            row['status'] = 'evaluation_recorded'
    if historical_archive is not None:
        for key, attempt in historical_attempts(historical_archive):
            row = rows[key]
            row['attempts'].append(attempt)
            if row['status'] == 'codegen_only':
                row['status'] = 'evaluation_recorded'
    context = {key: value for key, value in inventory.items() if key != 'targets'}
    context['inventory'] = str(inventory_path)
    context['coverage'] = (
        'Each x86 inventory row records baseline code generation. codegen_only means no matching '
        'evaluation or historical comparison was found in the supplied archives. '
        'confirmed_for_review is a local evaluator verdict tied to its baseline, toolchain '
        'and caller cases. Historical outcomes use earlier protocols and are kept with '
        'their original verdicts and caller ratios. Treat historical priorities as leads.'
    )
    return FamilyState(family='popcnt', variants=list(rows.values()), context=context)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inventory', type=Path)
    parser.add_argument('archive', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--historical-archive', type=Path)
    args = parser.parse_args()
    state = family_state(args.inventory.resolve(), args.archive.resolve(), args.historical_archive)
    with args.output.open('x', encoding='utf-8') as handle:
        handle.write(state.model_dump_json(indent=2) + '\n')


if __name__ == '__main__':
    main()
