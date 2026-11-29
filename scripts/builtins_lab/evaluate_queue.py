# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Run a frozen queue of builtin evaluations, retaining each completed cell."""

import argparse
import fcntl
import json
import re
import subprocess
from collections import Counter
from pathlib import Path
import sys

from audit_popcnt_codegen import caller_instructions
import evaluate
import fixture_packet
import official_popcnt
import run


def save(path, data):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, indent=2) + '\n')
    temp.replace(path)


def pinned_request(path, inputs):
    path = Path(path)
    request = json.loads(path.read_text())
    evaluate.validate_request(request)
    patch = Path(request['patch'])
    inputs.update({str(file): run.sha256(file) for file in (path, patch)})
    return request


def archive_report(path, request, policy, inputs, label='seed'):
    path = Path(path)
    report = json.loads(path.read_text())
    if (not report.get('finished') or not report.get('source_restored') or report['policy'] != policy
            or report['request'] != request or report['patch_sha256'] != inputs[request['patch']]):
        raise ValueError(f'{path}: archived evaluation differs from the frozen job')
    inputs[str(path)] = run.sha256(path)
    for stage in ('discovery', 'confirmation', 'official_popcnt'):
        if 'report' in report.get(stage, {}):
            evidence = Path(report[stage]['report'])
            inputs[str(evidence)] = run.sha256(evidence)
            if stage == 'official_popcnt':
                recorded = json.loads(evidence.read_text())
                for side in ('baseline', 'candidate'):
                    binary = Path(recorded['job'][side])
                    digest = run.sha256(binary)
                    if digest != recorded['binaries'][side]:
                        raise ValueError(f'{binary}: archived official benchmark changed')
                    inputs[str(binary)] = digest
    for side in ('baseline', 'candidate'):
        asm = path.parent / f'{side}-contexts/contexts.s'
        binary = path.parent / f'{side}-contexts/builtin-contexts'
        meta = json.loads((path.parent / f'{side}-validation/fixture.json').read_text())
        for file in (asm, binary):
            digest = run.sha256(file)
            if digest != meta['artifacts_sha256'][str(file)]:
                raise ValueError(f'{file}: archived artifact changed')
            inputs[str(file)] = digest
    return dict(status=report['status'], report=str(path), variant=label, archived=True)


RECOVERABLE_REGRESSION = ('regression', 'control_moved')


def official_instructions(objdump, binary, caller):
    output = subprocess.check_output([objdump, '--no-show-raw-insn',
                                      '--disassemble-symbols=' + caller, binary],
                                     text=True, timeout=30)
    if f'<{caller}>:' not in output:
        raise ValueError(f'{caller}: missing official POPCNT disassembly')
    return dict(sorted(Counter(re.findall(r'^\s*[0-9a-f]+:\s+([a-z][a-z0-9]+)\b', output, re.M)).items()))


def regression_feedback(attempt, cases):
    path = Path(attempt['report'])
    report = json.loads(path.read_text())
    phase = next((stage for stage in ('discovery', 'confirmation', 'official_popcnt')
                  if report.get(stage, {}).get('status') in RECOVERABLE_REGRESSION), None)
    if phase is None:
        return None
    evidence = Path(report[phase]['report'])
    stage_report = json.loads(evidence.read_text())
    rows = stage_report['cases']
    failures = {row['name']: row for row in rows if row['status'] == 'regression'}
    if not failures or not failures.keys() <= cases.keys():
        return None
    result = dict(phase=phase, report=str(evidence), regressions={})
    for name, row in failures.items():
        caller = cases[name]
        data = dict(caller=caller, ratio=row['trimmed_mean_ratio'], ci95=row['ci95'])
        if phase == 'official_popcnt':
            objdump = Path(report['policy']['llvm']) / 'llvm-objdump'
            data['instructions'] = {side: official_instructions(objdump, stage_report['job'][side], caller)
                                    for side in ('baseline', 'candidate')}
        else:
            data['instructions'] = {side: caller_instructions(path.parent / f'{side}-contexts/contexts.s', [caller])[caller]
                                    for side in ('baseline', 'candidate')}
        result['regressions'][name] = data
    return result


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
        request = pinned_request(request_path, inputs)
        policy = json.loads(policy_path.read_text())
        evaluate.validate_policy(policy)
        packet_path = Path(policy['packet'])
        packet = fixture_packet.load(packet_path, policy['packet_sha256'])
        if job['cell'] != f'{packet["manifest"]["target"]}:{policy["type"]}':
            raise ValueError('queue cell disagrees with its packet and policy')
        for file in (policy_path, packet_path):
            inputs[str(file)] = run.sha256(file)
        job = dict(job)
        fallback = job.get('on_regression')
        if fallback:
            cases = fallback['cases']
            if (not cases or not isinstance(cases, dict)
                    or any(case not in set(packet['manifest']['cases']) | set(official_popcnt.CASES) or not caller.isidentifier()
                           for case, caller in cases.items())):
                raise ValueError('fallback cases must name benchmark cases and their caller symbols')
            alternatives = fallback['requests']
            if not 1 <= len(alternatives) <= 2:
                raise ValueError('a cell may have one or two fallback candidates')
            job['on_regression'] = dict(cases=cases, requests=[pinned_request(item, inputs) for item in alternatives])
            patches = [inputs[item['patch']] for item in [request, *job['on_regression']['requests']]]
            if len(set(patches)) != len(patches):
                raise ValueError('fallback patch duplicates an earlier patch')
        archive_paths = job.get('prior_reports', {})
        if 'prior_report' in job:
            if archive_paths:
                raise ValueError('use prior_report or prior_reports, not both')
            archive_paths = {'seed': job['prior_report']}
        variants = {'seed': request}
        variants.update({f'fallback-{i}': alt
                         for i, alt in enumerate(job.get('on_regression', {}).get('requests', []), 1)})
        if not archive_paths.keys() <= variants.keys():
            raise ValueError('archived attempt has no matching variant')
        if list(archive_paths) != list(variants)[:len(archive_paths)]:
            raise ValueError('archive must cover a contiguous prefix of attempts in order')
        if archive_paths:
            job['archives'] = [archive_report(item, variants[label], policy, inputs, label)
                               for label, item in archive_paths.items()]
        contents.append((job, request, policy))
    return contents, inputs


def run_queue(queue, output):
    output.mkdir(parents=True, exist_ok=True)
    with (output / 'queue.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        jobs, inputs = load_queue(queue)
        for name in {Path(__file__).name, 'audit_popcnt_codegen.py', *evaluate.TOOLS}:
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
            if not attempts:
                attempts.extend(job.get('archives', []))
                save(state_path, state)
            fallback = job.get('on_regression', {})
            variants = [request, *fallback.get('requests', [])]
            for variant, candidate in enumerate(variants):
                prior = [item for item in attempts if item.get('variant', 'seed') ==
                         ('seed' if variant == 0 else f'fallback-{variant}')]
                label = 'seed' if variant == 0 else f'fallback-{variant}'
                if prior and prior[-1]['status'] == 'running':
                    previous = prior[-1]
                    report = Path(previous['report'])
                    recovered = json.loads(report.read_text()) if report.is_file() else {}
                    previous['status'] = recovered['status'] if recovered.get('finished') else 'interrupted'
                    save(state_path, state)
                if prior and prior[-1]['status'] != 'interrupted':
                    continue
                if variant:
                    terminal = [item for item in attempts if item['status'] not in ('interrupted', 'running')]
                    last = terminal[-1]
                    source = next((item for item in reversed(terminal) if item['status'] in RECOVERABLE_REGRESSION), None)
                    if last['status'] not in (*RECOVERABLE_REGRESSION, 'duplicate_emission') or source is None:
                        break
                    feedback = regression_feedback(source, fallback['cases'])
                    if not feedback:
                        break
                    feedback_path = output / f'{index:02d}-{label}-feedback.json'
                    save(feedback_path, feedback)
                destination = output / f'{index:02d}-attempt-{len(attempts) + 1:02d}'
                attempt = dict(status='running', report=str(destination / 'evaluation.json'), variant=label)
                if variant:
                    attempt['feedback'] = str(feedback_path)
                attempts.append(attempt)
                save(state_path, state)
                print(name, label, 'running', flush=True)
                try:
                    evaluation = evaluate.Evaluation(policy, candidate, job['worker'], destination)
                    if variant:
                        evaluation.prior_evaluations = tuple(Path(item['report']) for item in terminal)
                    attempt['status'] = evaluation.evaluate()['status']
                except Exception as error:
                    attempt.update(status='failed', error=str(error))
                print(name, label, attempt['status'], flush=True)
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
