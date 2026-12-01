#!/usr/bin/env python3
# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Build and compare the unmodified upstream POPCNT Google Benchmark."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

import paired
import run as runner


TARGET = 'avx2-i32x8'
PACKETS = {
    (TARGET, 'int32'): 'popcnt_i32_avx2_v1',
    (TARGET, 'int64'): 'popcnt_i64_avx2_v1',
    ('avx512skx-x16', 'int32'): 'popcnt_i32_skx_x16_v1',
    ('avx512skx-x16', 'int64'): 'popcnt_i64_skx_x16_v1',
}
CASES = sorted(f'popcnt_stdlib_{mode}_{width}_{mask}/8192'
               for mode in ('uniform', 'varying') for width in ('int32', 'int64')
               for mask in ('all', 'even'))


LEGACY_PROFILE_KEYS = {'combined_popcnt'}


def validate_profile(policy, manifest=None):
    if 'combined_popcnt' not in policy:
        return
    flag = policy['combined_popcnt']
    if type(flag) is not bool or (flag and policy.get('protocol') != 'paired'):
        raise ValueError('combined_popcnt must be a boolean and requires paired T1 when enabled')
    if flag and manifest is not None:
        target = manifest['target']
        if target != 'avx512skx-x16' or manifest['name'] != PACKETS.get((target, policy['type'])):
            raise ValueError('combined_popcnt requires a matching reviewed SKX x16 packet')


def regression_only_cases(policy, controls):
    if not policy.get('combined_popcnt'):
        return []
    other_type = 'int64' if policy['type'] == 'int32' else 'int32'
    return [case for case in controls if case.startswith(f'control_{other_type}/')]


def oracle_flags(manifest):
    return ['-mno-popcnt'] if manifest['name'].startswith('popcnt_') else []


def options(policy):
    return {'combined': policy.get('combined_popcnt', False)}


def evaluate(source, build, llvm, baseline, candidate, oracles, out, *,
             cpu, pairs=80, min_time=0.1, min_gain=0.03, max_regression=0.03, timeout=300,
             aa_recovery_cpu=None, target=TARGET, element_type='int64', combined=False,
             comparison_types=None, benchmark_source=None):
    if comparison_types is None:
        if (target, element_type) not in PACKETS or (combined and target != 'avx512skx-x16'):
            raise ValueError('unsupported official POPCNT target/type')
    elif (not re.fullmatch(r'[a-z0-9][a-z0-9_.-]*', target)
          or not comparison_types or not set(comparison_types) <= {'int32', 'int64'}):
        raise ValueError('invalid official POPCNT comparison scope')
    # The varying int64 workload starts with int64 and then calls int32 seven times.
    # Its movement cannot promote an int32 patch, but a slowdown blocks the patch.
    mixed = [case for case in CASES if not combined and element_type == 'int32' and '_varying_int64_' in case]
    if comparison_types is not None:
        # The int64 caller includes int32 operations when the chain narrows.
        # Uniform operations and int32 cases with an int64-only patch are controls.
        mixed = []
        controls = [case for case in CASES if '_uniform_' in case
                    or ('int32' not in comparison_types and '_varying_int32_' in case)]
    elif combined:
        controls = [case for case in CASES if '_uniform_' in case]
    else:
        controls = [case for case in CASES if f'_varying_{element_type}_' not in case and case not in mixed]
    out.mkdir(parents=True, exist_ok=False)
    benchmark_source = source if benchmark_source is None else benchmark_source
    benchmark = benchmark_source / 'benchmarks/01_trivial/03_popcnt'
    common = benchmark_source / 'benchmarks/common.h'
    config = build / 'benchmarks/config.h'
    include = source / 'benchmarks/vendor/google/benchmark/include'
    library = build / 'benchmarks/vendor/google/benchmark/src/libbenchmark.a'
    cxx, nm = llvm / 'clang++', llvm / 'llvm-nm'
    sources = [benchmark.with_suffix('.cpp'), benchmark.with_suffix('.ispc'), common, config]
    inputs = [*sources, library, baseline, candidate, *oracles, cxx, nm]
    hashes = {str(path): runner.sha256(path) for path in inputs}
    commands = []
    manifest = dict(target=target, element_type=element_type, combined=combined, sha256=hashes, commands=commands)
    manifest_path = out / 'build.json'

    def stage(label, argv):
        command = [str(arg) for arg in argv]
        commands.append(command)
        manifest_path.write_text(json.dumps(manifest, indent=2) + '\n')
        runner.execute(command, out / f'{label}.log', timeout)

    def addresses(path, kind):
        result = subprocess.check_output([str(nm), '--defined-only', str(path)],
                                         text=True, timeout=timeout)
        return {parts[2]: int(parts[0], 16) for row in result.splitlines()
                if len(parts := row.split()) == 3 and parts[1] == kind}

    with runner.host_access(exclusive=False):
        binaries = {}
        for label, compiler in (('baseline', baseline), ('candidate', candidate)):
            side = out / label
            side.mkdir()
            stage(f'{label}-ispc', [compiler, sources[1], f'--target={target}', '-O3', '--woff',
                                    '-h', side / '03_popcnt_ispc.h', '-o', side / 'callers.o'])
            binaries[label] = side / '03_popcnt'
        # Compile the same upstream C++ once. Both compilers must expose the same host ABI.
        def declarations(label):
            header = (out / label / '03_popcnt_ispc.h').read_text()
            return [line.strip() for line in header.splitlines() if re.match(r'\s*extern void popcnt_', line)]

        exports = declarations('baseline')
        if len(exports) != len(CASES) or exports != declarations('candidate'):
            raise ValueError('stock and patched ISPC benchmark declarations differ')
        harness = out / 'harness.o'
        stage('harness', [cxx, '-O3', '-std=c++17', '-I', include, '-I', config.parent,
                          '-I', out / 'baseline', f'-DBENCHMARKS_ISPC_TARGETS="{target}"',
                          '-DBENCHMARKS_ISPC_FLAGS="-O3 --woff"', '-c', sources[0], '-o', harness])
        layout = out / 'baseline-layout'
        layout.mkdir()
        pad = layout / 'pad.S'
        pad.write_text('    .text\n    .fill 48, 1, 0xcc\n    .section .note.GNU-stack,"",@progbits\n')
        pad_object = layout / 'pad.o'
        stage('layout-pad', [cxx, '-c', pad, '-o', pad_object])
        binaries['layout_baseline'] = layout / '03_popcnt'
        for label, binary in binaries.items():
            callers = (out / ('baseline' if label == 'layout_baseline' else label)) / 'callers.o'
            extra = [pad_object] if label == 'layout_baseline' else []
            stage(f'{label}-link', [cxx, '-no-pie', harness, *extra, callers, library, '-pthread', '-o', binary])
        symbols = addresses(out / 'baseline/callers.o', 'T')
        stock = addresses(binaries['baseline'], 'T')
        shifted = addresses(binaries['layout_baseline'], 'T')
        if not symbols or not symbols.keys() <= stock.keys() & shifted.keys():
            raise ValueError('official workload symbols missing from layout comparison')
        deltas = {shifted[name] - stock[name] for name in symbols}
        if len(deltas) != 1 or next(iter(deltas)) % 64 == 0:
            raise ValueError(f'baseline layout control did not shift all ISPC entries: {deltas}')
        manifest['layout_shift'] = next(iter(deltas))
        for label, binary in binaries.items():
            stage(f'{label}-inventory', [binary, '--benchmark_list_tests=true',
                                         '--benchmark_filter=^popcnt_stdlib_'])
            inventory = sorted(line for line in (out / f'{label}-inventory.log').read_text().splitlines()
                               if line.startswith('popcnt_stdlib_'))
            if inventory != CASES:
                raise ValueError(f'{label} upstream POPCNT inventory differs from the pinned cases')
        if any(runner.sha256(Path(name)) != sha for name, sha in hashes.items()):
            raise ValueError('upstream benchmark inputs changed during preparation')
        manifest_path.write_text(json.dumps(manifest, indent=2) + '\n')

    scope = (' and '.join(sorted(comparison_types)) if comparison_types is not None
             else 'int32 and int64' if combined else element_type)
    job = dict(hypothesis=f'Patched ISPC improves the official varying {scope} POPCNT benchmark',
               baseline_revision=hashes[str(baseline)], candidate_revision=hashes[str(candidate)],
               cpu=cpu, pairs=pairs, min_time=min_time, min_gain=min_gain, max_regression=max_regression,
               timeout=timeout, metric='cpu_time', expected_cases=CASES, control_cases=controls,
               filter='^(' + '|'.join(re.escape(case) for case in CASES) + ')$',
               checks=[[str(oracle)] for oracle in oracles],
               **{label: str(binary) for label, binary in binaries.items()})
    if mixed:
        job['regression_only_cases'] = mixed
    if aa_recovery_cpu is not None:
        job['aa_recovery_cpu'] = aa_recovery_cpu
    (out / 'job.json').write_text(json.dumps(job, indent=2) + '\n')
    return paired.experiment(job, out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ('source', 'build', 'llvm', 'baseline', 'candidate', 'output'):
        parser.add_argument('--' + option, type=Path, required=True)
    parser.add_argument('--oracle', type=Path, action='append', required=True)
    parser.add_argument('--cpu', type=int, required=True)
    parser.add_argument('--aa-recovery-cpu', type=int)
    parser.add_argument('--pairs', type=int, default=80)
    parser.add_argument('--min-time', type=float, default=0.1)
    args = parser.parse_args()
    if len(args.oracle) != 2:
        parser.error('provide one oracle per compiler')
    try:
        report = evaluate(args.source.resolve(), args.build.resolve(), args.llvm.resolve(),
                          args.baseline.resolve(), args.candidate.resolve(),
                          [path.resolve() for path in args.oracle], args.output.resolve(),
                          cpu=args.cpu, pairs=args.pairs, min_time=args.min_time, aa_recovery_cpu=args.aa_recovery_cpu)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        return 1
    print(report['status'])
    return 0 if report['status'] == 'candidate_for_confirmation' else 2


if __name__ == '__main__':
    sys.exit(main())
