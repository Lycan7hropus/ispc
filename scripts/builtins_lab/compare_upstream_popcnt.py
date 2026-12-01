# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Measure a pinned ISPC revision pair using the upstream POPCNT benchmark."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess

import fixture_packet
from harness_dispatch import digest_file
from harness_family import git, read, save
import official_popcnt
import paired
from popcnt_research_queue import request_handoff


BENCHMARK_INPUTS = (
    'benchmarks/01_trivial/03_popcnt.cpp',
    'benchmarks/01_trivial/03_popcnt.ispc',
    'benchmarks/common.h',
    'benchmarks/vendor/google/benchmark',
    'benchmarks/config.h.in',
)


def validate(plan):
    repo = Path(plan['repo'])
    base, head, upstream = (plan[name] for name in ('base', 'head', 'upstream'))
    for revision in (base, head, upstream):
        if git(repo, 'rev-parse', revision) != revision:
            raise ValueError(f'not a pinned revision: {revision}')
    changes = set(git(repo, 'diff', '--name-only', base, head).splitlines())
    expected = {f'builtins/target-{target}.ll' for target in plan['targets']}
    if not expected or changes != expected:
        raise ValueError(f'PR changed file inventory differs from plan: {changes}')
    for path in BENCHMARK_INPUTS:
        upstream_object = git(repo, 'rev-parse', f'{upstream}:{path}')
        base_object = git(repo, 'rev-parse', f'{base}:{path}')
        if git(repo, 'rev-parse', f'{head}:{path}') != base_object:
            raise ValueError(f'PR changes benchmark input: {path}')
        if path in BENCHMARK_INPUTS[-2:] and base_object != upstream_object:
            raise ValueError(f'benchmark build dependency differs from upstream: {path}')
    for target, packets in plan['targets'].items():
        if not packets or not set(packets) <= {'int32', 'int64'}:
            raise ValueError(f'invalid changed widths for {target}')
        for record in packets.values():
            if fixture_packet.load(record['packet'], record['sha256'])['manifest']['target'] != target:
                raise ValueError(f'mismatched correctness fixture for {target}')


def build_compiler(root, plan, side):
    source, build = root / side / 'source', root / side / 'build'
    work = source.parent
    work.mkdir(exist_ok=True)
    revision = plan[side]
    repo, llvm = Path(plan['repo']), Path(plan['llvm'])
    binary = build / 'bin/ispc'
    marker = work / 'compiler.json'

    def command(label, args):
        print(f'{side}: {label}', flush=True)
        with (work / f'{label}.log').open('ab') as log:
            subprocess.run([str(x) for x in args], stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=3600)

    if not source.exists():
        git(repo, 'worktree', 'add', '--detach', str(source), revision)
    if git(source, 'rev-parse', 'HEAD') != revision or git(source, 'status', '--porcelain'):
        raise ValueError(f'{side} worktree differs from the frozen source')
    if marker.exists():
        recorded = read(marker)
        if recorded['revision'] != revision or recorded['ispc_sha256'] != digest_file(binary):
            raise ValueError(f'{side} compiler differs from recorded build')
        return source, build, binary

    command('submodules', ['git', '-C', source, 'submodule', 'update', '--init', '--recursive'])
    command('configure', ['cmake', '-S', source, '-B', build, '-G', 'Ninja',
            '-DCMAKE_BUILD_TYPE=Release', f'-DCMAKE_C_COMPILER={llvm / "clang"}',
            f'-DCMAKE_CXX_COMPILER={llvm / "clang++"}',
            f'-DLLVM_CONFIG_EXECUTABLE={llvm / "llvm-config"}', '-DARM_ENABLED=OFF',
            '-DISPC_INCLUDE_EXAMPLES=OFF', '-DISPC_INCLUDE_RT=OFF', '-DISPC_LIBRARY=OFF',
            '-DISPC_LIBRARY_JIT=OFF', '-DISPC_INCLUDE_BENCHMARKS=ON'])
    command('build', ['cmake', '--build', build, '--target', 'ispc', 'benchmark',
                      '-j', plan['build_jobs']])
    save(marker, dict(revision=revision, ispc_sha256=digest_file(binary),
                      submodules=git(source, 'submodule', 'status')))
    return source, build, binary


def measure_target(out, plan, target, compilers, benchmark_source):
    out.mkdir(parents=True)
    llvm = Path(plan['llvm'])
    checks = []
    for side, (source, build, compiler) in compilers.items():
        for width, spec in plan['targets'][target].items():
            folder = out / 'correctness' / side / width
            fixture_packet.compile_packet(spec['packet'], compiler, llvm / 'clang++',
                                          build, source, folder / 'oracle',
                                          folder / 'contexts', timeout=180)
            checks.append(folder / 'oracle/validate-builtin')
    source, build, baseline = compilers['base']
    _, _, head = compilers['head']
    discovery = out / 'upstream'
    outcome = official_popcnt.evaluate(source, build, llvm, baseline, head, checks, discovery,
                                       comparison_types=tuple(plan['targets'][target]),
                                       target=target, benchmark_source=benchmark_source, **plan['timing'])
    confirmation = None
    if outcome.get('aa_gate', {}).get('passed') and outcome.get('cases'):
        destination = out / 'confirmation'
        destination.mkdir()
        job = read(discovery / 'job.json')
        job['cpu'] = outcome['measurement_cpu']
        job.pop('aa_recovery_cpu', None)
        confirmation = paired.experiment(job, destination, thresholds=outcome['thresholds'])
    return dict(status=(confirmation or outcome)['status'], discovery=str(discovery / 'report.json'),
                confirmation=str(out / 'confirmation/report.json') if confirmation else None)


def resume_campaign(root, old):
    marker = old / 'STOP'
    own = f'research-coverage-handoff:{root}\n'
    if not marker.exists() or marker.read_text() != own:
        return
    status = read(old / 'supervisor.json')
    if status['status'] != 'stopped' or status['current'] is not None:
        return
    launch_path = old / 'supervisor-launch.json'
    launch = read(launch_path)
    marker.unlink()
    with (old / 'supervisor.log').open('ab') as log:
        process = subprocess.Popen(launch['argv'], cwd=Path(__file__).resolve().parents[2],
                                   stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                   start_new_session=True)
    launch['pid'] = process.pid
    save(launch_path, launch)
    print('Resumed the tuning campaign after upstream measurement', flush=True)


def run(plan_path):
    root, plan = plan_path.parent, read(plan_path)
    validate(plan)
    old = Path(plan['campaign'])
    state_path = root / 'state.json'
    digest = digest_file(plan_path)
    with (root / 'suite.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = read(state_path) if state_path.exists() else dict(plan_sha256=digest, targets={})
        if state['plan_sha256'] != digest:
            raise ValueError('benchmark plan changed')
        if state.get('status') in {'complete', 'complete_with_errors'}:
            return
        state.update(status='waiting_for_campaign', current=None)
        save(state_path, state)
        request_handoff(old, root)
        try:
            with Path(plan['host_lock']).open('a') as host:
                fcntl.flock(host, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os.environ['CPATH'] = '/usr/include/x86_64-linux-gnu'
                state.update(status='building')
                save(state_path, state)
                benchmark_source = root / 'upstream-source'
                if not benchmark_source.exists():
                    git(Path(plan['repo']), 'worktree', 'add', '--detach',
                        str(benchmark_source), plan['upstream'])
                if (git(benchmark_source, 'rev-parse', 'HEAD') != plan['upstream']
                        or git(benchmark_source, 'status', '--porcelain')):
                    raise ValueError('upstream benchmark source differs from the frozen revision')
                compilers = {side: build_compiler(root, plan, side) for side in ('base', 'head')}
                for target in plan['targets']:
                    if target in state['targets']:
                        continue
                    if (root / 'STOP').exists():
                        state['status'] = 'stopped'
                        break
                    state.update(status='benchmarking', current=target)
                    save(state_path, state)
                    print(f'{target}: upstream POPCNT', flush=True)
                    target_root = root / 'targets' / target
                    attempt = target_root / f'attempt-{len(list(target_root.glob("attempt-*"))) + 1:02d}'
                    try:
                        result = measure_target(attempt, plan, target, compilers, benchmark_source)
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                        result = dict(status='failed', reason=str(error), path=str(attempt))
                    state['targets'][target] = result
                    save(state_path, state)
                    print(f'{target}: {result["status"]}', flush=True)
                else:
                    failed = any(row.get('confirmation') is None for row in state['targets'].values())
                    state['status'] = 'complete_with_errors' if failed else 'complete'
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            state.update(status='failed', reason=str(error))
            raise
        finally:
            state['current'] = None
            save(state_path, state)
            resume_campaign(root, old)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan', type=Path)
    parser.add_argument('--check-plan', action='store_true')
    args = parser.parse_args()
    if args.check_plan:
        validate(read(args.plan))
        print('Verified the exact PR revisions, upstream sources, and correctness fixtures')
    else:
        run(args.plan.resolve())
