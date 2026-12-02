#!/usr/bin/env python3
# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Evaluate a worker's builtin patch against a maintainer-pinned shuffle policy.

python3 scripts/builtins_lab/evaluate.py request.json --policy policy.json \
    --worker worker-1 --output /absolute/new/attempt

The default (--stage full) runs every gate in one attempt. The two-stage path
for packet policies with paired T1 rejects cheaply first:

  --stage screen   build, compile-only fixtures, emission dedup, independent
                   oracle, then the policy's bounded "screen" timing profile.
  --stage confirm  --screen-report SCREEN/evaluation.json: full discovery,
                   confirmation and benchmark gate on the hash-verified
                   binaries retained by a screen_pass or screen_uncertain screen.

Neither stage runs the full compiler suite; that is finalist validation.
"""

import argparse
from contextlib import contextmanager, nullcontext
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import run as runner
import fixture_packet
import benchmark_gate
import paired

ALLOWED = ('builtins/target-avx2-i32x8.ll',)
TOOLS = ('run.py', 'validate_shuffle.py', 'build_shuffle_bench.py', 'evaluate.py', 'fixture_packet.py',
         'paired.py', 'screen.py', *benchmark_gate.source_files())
POLICY_KEYS = {'repo', 'baseline_revision', 'llvm', 'cache', 'type', 'cpu',
               'runs', 'repetitions', 'min_gain', 'max_regression', 'jobs', 'timeout',
               'packet', 'packet_sha256', 'protocol', 'pairs', 'layout_pad', 'benchmark_gate', 'aa_recovery_cpu',
               'screen', 'control_cases', *benchmark_gate.LEGACY_KEYS}
LIBRARY = 'benchmarks/vendor/google/benchmark/src/libbenchmark.a'
# Screen dispositions that may proceed to confirm_screened; every other screen status is final.
SCREEN_PROCEEDS = ('screen_pass', 'screen_uncertain')
AUDIT_REJECTIONS = ('screen_regression', 'no_material_improvement')
SCREEN_STATUS = {'candidate_for_confirmation': 'screen_pass', 'regression': 'screen_regression',
                 'aa_gate_failed': 'deferred_noisy_baseline'}
# Report fields a confirmation must share with the screen it continues.
FROZEN_FIELDS = ('policy', 'request', 'patch_sha256', 'toolchain', 'shared_libraries',
                 'evaluator_sha256', 'worker', 'fixture_packet')
RETAINED_DIRECTORIES = ('baseline-validation', 'baseline-contexts', 'candidate-validation', 'candidate-contexts')
REQUIRED_ARTIFACTS = frozenset({'candidate.patch', 'candidate-ispc', 'baseline-validation/fixture.json',
                                'baseline-validation/validate-builtin', 'candidate-validation/validate-builtin',
                                'baseline-contexts/contexts.o', 'baseline-contexts/builtin-contexts',
                                'candidate-contexts/builtin-contexts'})
LIT_RESULT = re.compile(r'^(FAIL|XPASS|TIMEOUT|UNRESOLVED): ispc :: (\S+)', re.MULTILINE)
# utils/lit prints 'Testing Time:' and then one count per non-empty status once every test has run.
LIT_DONE = re.compile(r'^Testing Time: ', re.MULTILINE)
LIT_BAD_COUNT = re.compile(r'^  (Failed|Timed Out|Unexpectedly Passed|Unresolved)\s*:\s*(\d+)\s*$', re.MULTILINE)


def lit_failures(log):
    """Failing lit test names from a completed check-all log; an incomplete run is an error."""
    text = Path(log).read_text(errors='replace')
    done = list(LIT_DONE.finditer(text))
    if not done:
        raise ValueError(f'lit did not complete: {log}')
    names = sorted({match.group(2) for match in LIT_RESULT.finditer(text)})
    counted = sum(int(match.group(2)) for match in LIT_BAD_COUNT.finditer(text, done[-1].end()))
    if counted != len(names):
        raise ValueError(f'lit summary counts {counted} failing tests but {len(names)} are listed: {log}')
    return names


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def shared_libraries(executables):
    paths = set()
    for executable in executables:
        result = subprocess.run(['ldd', str(executable)], capture_output=True, text=True)
        if 'not found' in result.stdout:
            raise ValueError(f'missing shared library for {executable}')
        if result.returncode and 'not a dynamic executable' not in result.stderr + result.stdout:
            raise ValueError(f'cannot inspect dynamic dependencies: {executable}')
        for line in result.stdout.splitlines():
            match = re.search(r'(/[^\s]+)', line)
            if match:
                paths.add(Path(match.group(1)).resolve())
    return {str(path): runner.sha256(path) for path in sorted(paths)}


def validate_policy(policy):
    if not isinstance(policy, dict) or set(policy) - POLICY_KEYS:
        raise ValueError('unknown policy fields')
    for key in ('repo', 'llvm', 'cache'):
        if not isinstance(policy.get(key), str) or not Path(policy[key]).is_absolute():
            raise ValueError(f'{key} must be an absolute path')
    if ('packet' in policy) != ('packet_sha256' in policy):
        raise ValueError('packet and packet_sha256 must be supplied together')
    if 'packet' in policy:
        if not isinstance(policy['packet'], str) or not Path(policy['packet']).is_absolute():
            raise ValueError('packet must be an absolute manifest path')
        if not isinstance(policy['packet_sha256'], str) or not re.fullmatch('[0-9a-f]{64}', policy['packet_sha256']):
            raise ValueError('packet_sha256 must pin the manifest')
    benchmark_gate.selected(policy)
    if not re.fullmatch('[0-9a-f]{40}', policy.get('baseline_revision', '')):
        raise ValueError('baseline_revision must be a full commit SHA')
    element_type = policy.get('type')
    if 'packet' in policy:
        if not isinstance(element_type, str) or not re.fullmatch(r'[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,39}', element_type):
            raise ValueError('packet element type must be a nonempty identifier')
    elif element_type not in ('int16', 'int64', 'double'):
        raise ValueError('type must be one of int16, int64, double')
    if type(policy.get('cpu')) is not int or policy['cpu'] not in os.sched_getaffinity(0):
        raise ValueError('cpu must be available to this process')
    if 'aa_recovery_cpu' in policy:
        recovery_cpu = policy['aa_recovery_cpu']
        if (policy.get('protocol') != 'paired' or type(recovery_cpu) is not int
                or recovery_cpu == policy['cpu'] or recovery_cpu not in os.sched_getaffinity(0)):
            raise ValueError('aa_recovery_cpu must be a different available CPU with paired T1')
    for key, minimum in (('runs', 3), ('repetitions', 2), ('jobs', 1), ('timeout', 1)):
        if type(policy.get(key)) is not int or policy[key] < minimum:
            raise ValueError(f'{key} must be an integer >= {minimum}')
    for key in ('min_gain', 'max_regression'):
        value = policy.get(key)
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value < 1:
            raise ValueError(f'{key} must be between zero and one')
    if {'protocol', 'pairs', 'layout_pad'} & set(policy):
        if policy.get('protocol') != 'paired':
            raise ValueError("protocol must be 'paired' (or omitted for run.py)")
        if 'packet' not in policy:
            raise ValueError('paired protocol requires a fixture packet')
        if type(policy.get('pairs')) is not int or not 20 <= policy['pairs'] <= 400:
            raise ValueError('pairs must be an integer in 20..400')
        pad = policy.get('layout_pad')
        if type(pad) is not int or not 1 <= pad <= 4096 or pad % 64 == 0:
            raise ValueError('layout_pad must be 1..4096 bytes and not a multiple of 64')
    if 'control_cases' in policy:
        if policy.get('protocol') != 'paired':
            raise ValueError('control_cases requires paired T1')
        fixture_packet.names(policy['control_cases'], 'control_cases')
    if 'screen' in policy:
        profile = policy['screen']
        if policy.get('protocol') != 'paired':
            raise ValueError('screen profile requires paired T1')
        if not isinstance(profile, dict) or not {'pairs', 'cases'} <= set(profile) <= {
                'pairs', 'cases', 'process_repetitions'}:
            raise ValueError('screen profile must contain pairs and cases, and optionally process_repetitions')
        repetitions = profile.get('process_repetitions', 1)
        if type(repetitions) is not int or repetitions not in range(1, 16, 2):
            raise ValueError('screen process_repetitions must be an odd integer from 1 to 15')
        if type(profile['pairs']) is not int or not paired.MIN_PAIRS <= profile['pairs'] <= policy['pairs']:
            raise ValueError(f'screen pairs must be an integer from {paired.MIN_PAIRS} to the policy pairs')
        cases = profile['cases']
        if (not isinstance(cases, list) or len(cases) < 2 or len(set(cases)) != len(cases)
                or not all(isinstance(case, str) and case for case in cases)):
            raise ValueError('screen cases must declare at least two distinct labels')


def screen_disposition(measurement, min_gain):
    """Map a short paired screen to a disposition; anything inconclusive defers to confirmation."""
    status = measurement['status']
    if status in SCREEN_STATUS:
        return SCREEN_STATUS[status]
    eligible = [row for row in measurement['cases']
                if not row['control'] and row['name'] not in measurement['regression_only_cases']]
    # Reject as neutral only when every eligible CI rules out even the smallest frozen gain.
    if status == 'no_material_improvement' and eligible and all(row['ci95'][0] > 1 - min_gain for row in eligible):
        return 'no_material_improvement'
    return 'screen_uncertain'


def validate_request(request):
    if not isinstance(request, dict) or set(request) != {'hypothesis', 'patch'}:
        raise ValueError('request must contain only hypothesis and patch')
    if not isinstance(request['hypothesis'], str) or not request['hypothesis'].strip():
        raise ValueError('hypothesis must be nonempty')
    if not isinstance(request['patch'], str) or not Path(request['patch']).is_absolute():
        raise ValueError('patch must be an absolute path')


def changed_paths(repo, patch, allowed=ALLOWED):
    summary = subprocess.run(['git', '-C', str(repo), 'apply', '--summary', str(patch)],
                             capture_output=True, check=True)
    if summary.stdout.strip():
        raise ValueError('patch must modify existing file content without mode changes or renames')
    result = subprocess.run(['git', '-C', str(repo), 'apply', '--numstat', '-z', str(patch)],
                            capture_output=True, check=True)
    paths = []
    for record in result.stdout.split(b'\0'):
        if not record:
            continue
        parts = record.decode('utf-8').split('\t')
        if len(parts) != 3 or not parts[0].isdigit() or not parts[1].isdigit():
            raise ValueError('binary or renamed patch entries are not supported')
        if parts[2] not in allowed or parts[2] in paths:
            raise ValueError(f'patch changes a protected or duplicate path: {parts[2]}')
        paths.append(parts[2])
    if not paths:
        raise ValueError('patch contains no builtin change')
    return paths


def expected_cases(confirmation=False):
    MODES = ('dynamic1', 'dynamic2', 'constant', 'masked')
    CONTEXTS = ('latency', 'throughput', 'stream')
    return sorted(f'{mode}/{context}/p{pattern}/min_time:0.100'
                  for mode in MODES for context in CONTEXTS
                  for pattern in (range(1 if mode == 'constant' else 5)
                                  if confirmation else (0,) if mode == 'constant' else (2,)))


def case_filter(cases):
    # Google Benchmark may use POSIX ERE, which has no non-capturing groups.
    return '^(' + '|'.join(re.escape(case) for case in cases) + ')$'


@contextmanager
def worker_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def write_json(path, value):
    draft = path.with_suffix('.json.tmp')
    draft.write_text(json.dumps(value, indent=2) + chr(10))
    draft.replace(path)


class Evaluation:
    def __init__(self, policy, request, worker, out, *, resume=False):
        self.out = out.resolve()
        self.report = dict(status='failed', policy=policy, request=request, commands=[], steps=[])
        if not resume:
            self.out.mkdir(parents=True, exist_ok=False)
            self.save()
            for name, value in (('policy.json', policy), ('request.json', request)):
                (self.out / name).write_text(json.dumps(value, indent=2) + '\n')
        try:
            with runner.host_access(exclusive=False):
                self.initialize(policy, request, worker, resume=resume)
        except Exception as error:
            if not resume:
                self.report['error'] = str(error)
                self.save()
            raise

    def initialize(self, policy, request, worker, *, resume=False):
        validate_policy(policy)
        validate_request(request)
        if not re.fullmatch('[a-zA-Z0-9_-]{1,40}', worker):
            raise ValueError('invalid worker name')
        self.policy, self.request = policy, request
        self.repo, self.llvm = Path(policy['repo']), Path(policy['llvm'])
        self.packet = (fixture_packet.load(policy['packet'], policy['packet_sha256'])
                       if 'packet' in policy else None)
        self.target = self.packet['manifest']['target'] if self.packet else 'avx2-i32x8'
        self.gate = benchmark_gate.selected(policy)
        if self.packet:
            benchmark_gate.validate_packet(self.gate, self.packet['manifest'], policy)
        if 'control_cases' in policy and not set(policy['control_cases']) <= set(self.cases(confirmation=True)):
            raise ValueError('control_cases must be packet cases')
        if 'screen' in policy:
            labels = set(policy['screen']['cases'])
            if not labels <= set(self.packet['manifest']['cases']) or labels <= set(self.control_cases(labels)):
                raise ValueError('screen cases must be packet cases including a non-control label')
        self.patch = self.out / 'candidate.patch'
        if resume:
            if runner.sha256(self.patch) != runner.sha256(Path(request['patch'])):
                raise ValueError('submitted patch differs from retained preparation')
        else:
            shutil.copyfile(request['patch'], self.patch)
        allowed = self.packet['manifest']['allowed_paths'] if self.packet else ALLOWED
        self.paths = changed_paths(self.repo, self.patch, allowed)
        self.tools = self.out / 'evaluator'
        if not resume:
            self.tools.mkdir()
        for name in TOOLS:
            source = Path(__file__).parent / name
            if resume:
                if runner.sha256(source) != runner.sha256(self.tools / name):
                    raise ValueError(f'evaluator source changed since preparation: {name}')
            else:
                shutil.copyfile(source, self.tools / name)
        frozen_names = list(TOOLS)
        if self.packet:
            if not resume:
                fixture_packet.freeze(self.packet, self.tools / 'packet')
            frozen_names += ['packet/packet.json', *['packet/' + name for name in self.packet['content']]]
        toolchain = {name: runner.sha256(self.llvm / name)
                     for name in ('llvm-config', 'clang', 'clang++', 'llvm-as')}
        libraries = shared_libraries(self.llvm / name for name in toolchain)
        evaluator_hashes = {name: runner.sha256(self.tools / name) for name in frozen_names}
        self.configure_flags = ['-DCMAKE_BUILD_TYPE=Release',
            f'-DCMAKE_C_COMPILER={self.llvm / "clang"}', f'-DCMAKE_CXX_COMPILER={self.llvm / "clang++"}',
            f'-DLLVM_CONFIG_EXECUTABLE={self.llvm / "llvm-config"}', '-DARM_ENABLED=OFF',
            '-DISPC_INCLUDE_EXAMPLES=OFF', '-DISPC_INCLUDE_RT=OFF', '-DISPC_LIBRARY=OFF',
            '-DISPC_LIBRARY_JIT=OFF', '-DISPC_INCLUDE_BENCHMARKS=ON']
        identity = dict(repo=str(self.repo.resolve()), revision=policy['baseline_revision'],
                        llvm=str(self.llvm.absolute()), toolchain=toolchain,
                        shared_libraries=libraries,
                        cmake_flags=self.configure_flags,
                        build_schema=1, jobs=policy['jobs'])
        self.key = fingerprint(identity)
        self.home = Path(policy['cache']) / self.key / worker
        if not (self.home / 'worker.json').exists():
            # Earlier development versions keyed compiler caches by evaluator
            # hashes too. Reuse one only when every compiler input is identical;
            # fixtures and candidate correctness are always regenerated below.
            for marker in Path(policy['cache']).glob(f'*/{worker}/worker.json'):
                existing = json.loads(marker.read_text())
                existing.pop('evaluator', None)
                if existing == identity:
                    self.home = marker.parent
                    break
        self.source, self.build = self.home / 'source', self.home / 'build'
        self.identity = identity
        self.report = dict(status='failed', policy=policy, request=request,
                           patch_sha256=runner.sha256(self.patch), toolchain=toolchain,
                           shared_libraries=libraries,
                           evaluator_sha256=evaluator_hashes,
                           worker=str(self.home), commands=[], steps=[])
        self.originals = {}
        if self.packet:
            self.report['fixture_packet'] = dict(sha256=self.packet['sha256'], manifest=self.packet['manifest'])
        if not resume:
            for name, value in (('policy.json', policy), ('request.json', request)):
                (self.out / name).write_text(json.dumps(value, indent=2) + '\n')

    def git(self, *args, cwd=None):
        return subprocess.check_output(['git', '-C', str(cwd or self.source), *args], text=True).strip()

    def stage(self, label, argv, cwd=None, timeout=None, environment=None):
        print(label, flush=True)
        record = dict(label=label, argv=[str(a) for a in argv], cwd=str(cwd or self.source))
        self.report['commands'].append(record)
        self.report['steps'].append(label)
        self.save()
        env = dict(os.environ)
        # Ubuntu's multiarch libc headers are needed by the unknown-unknown
        # triples used when generating ISPC bitcode; this is part of provenance.
        env['CPATH'] = '/usr/include/x86_64-linux-gnu'
        env.update(environment or {})
        record['environment'] = {'CPATH': env['CPATH'], **(environment or {})}
        started = time.monotonic()
        try:
            runner.execute(record['argv'], self.out / f'{label}.log',
                           timeout or self.policy['timeout'], cwd=cwd or self.source, env=env)
        finally:
            record['seconds'] = round(time.monotonic() - started, 3)

    def stage_lit(self, label):
        """check-all that may fail only by listed lit tests; returns their sorted names."""
        try:
            self.stage(label, ['cmake', '--build', self.build, '--target', 'check-all',
                               '-j', str(self.policy['jobs'])])
            failed = False
        except subprocess.CalledProcessError:
            failed = True
        failures = lit_failures(self.out / f'{label}.log')
        if failed and not failures:
            raise ValueError(f'{label} failed without failing lit tests; see {label}.log')
        self.report.setdefault('lit_failures', {})[label] = failures
        return failures

    def save(self):
        self.report['build_environment'] = {'CPATH': '/usr/include/x86_64-linux-gnu'}
        write_json(self.out / 'evaluation.json', self.report)

    def check_worker(self):
        existing = json.loads((self.home / 'worker.json').read_text())
        existing.pop('evaluator', None)
        if existing != self.identity:
            raise ValueError('worker identity differs')
        if self.git('rev-parse', 'HEAD') != self.policy['baseline_revision']:
            raise ValueError('worker checkout moved from pinned baseline')
        if self.git('status', '--porcelain', '--untracked-files=normal'):
            raise ValueError('worker checkout has changes; inspect before reusing it')

    def prepare(self):
        marker = self.home / 'worker.json'
        if not marker.exists():
            if self.source.exists():
                raise ValueError('refusing to reuse an unowned checkout')
            self.stage('worktree', ['git', '-C', self.repo, 'worktree', 'add', '--detach',
                                   self.source, self.policy['baseline_revision']], cwd=self.repo)
            marker.write_text(json.dumps(self.identity, indent=2) + '\n')
        self.check_worker()
        self.originals = {name: (self.source / name).read_bytes() for name in self.paths}
        self.stage('patch-check', ['git', '-C', self.source, 'apply', '--check', self.patch])
        ready = self.home / 'baseline.json'
        if ready.exists():
            metadata = json.loads(ready.read_text())
            if runner.sha256(self.home / 'baseline-ispc') != metadata['ispc_sha256']:
                raise ValueError('cached baseline binary changed')
            if runner.sha256(self.build / 'CMakeCache.txt') != metadata['cmake_cache_sha256']:
                raise ValueError('cached build configuration changed')
            self.report['baseline_cache_hit'] = True
            self.report['baseline'] = metadata
            return
        self.stage('submodules', ['git', '-C', self.source, 'submodule', 'update', '--init', '--recursive'])
        self.stage('configure', ['cmake', '-S', self.source, '-B', self.build, '-G', 'Ninja',
                                 *self.configure_flags])
        self.stage('baseline-build', ['cmake', '--build', self.build, '--target', 'ispc', 'benchmark',
                                      '-j', str(self.policy['jobs'])])
        # Pre-existing baseline lit failures are recorded, not fatal; the candidate may add none.
        baseline_failures = self.stage_lit('baseline-lit')
        shutil.copy2(self.build / 'bin/ispc', self.home / 'baseline-ispc')
        metadata = dict(ispc_sha256=runner.sha256(self.home / 'baseline-ispc'), lit_failures=baseline_failures,
                        cmake_cache_sha256=runner.sha256(self.build / 'CMakeCache.txt'),
                        submodules=self.git('submodule', 'status'), prepared_in=str(self.out),
                        lit_log_sha256=runner.sha256(self.out / 'baseline-lit.log'))
        temporary = self.home / 'baseline.json.tmp'
        temporary.write_text(json.dumps(metadata, indent=2) + '\n')
        temporary.replace(ready)
        self.report['baseline_cache_hit'] = False
        self.report['baseline'] = metadata

    def cases(self, confirmation=False):
        if getattr(self, 'packet', None):
            return sorted(self.packet['manifest']['cases' if confirmation else 'discovery_cases'])
        return expected_cases(confirmation)

    def control_cases(self, cases):
        if 'control_cases' in self.policy:
            return sorted(set(cases) & set(self.policy['control_cases']))
        return [case for case in cases if case.startswith('control_')]

    def artifact(self, name):
        """Compiled fixtures live in this attempt, or in the screen a confirmation continues."""
        return getattr(self, 'fixture_root', self.out) / name

    def benchmark_binary(self, label):
        name = 'builtin-contexts' if getattr(self, 'packet', None) else 'shuffle-contexts'
        return self.artifact(f'{label}-contexts') / name

    def oracle_binary(self, label):
        name = 'validate-builtin' if getattr(self, 'packet', None) else 'validate-shuffle'
        return self.artifact(f'{label}-validation') / name

    def packet_command(self, compiler, validation, contexts, target=None, compile_only=False):
        command = ['python3', self.tools / 'fixture_packet.py', '--packet', self.tools / 'packet/packet.json',
                   '--ispc', compiler, '--cxx', self.llvm / 'clang++', '--build', self.build,
                   '--source-root', self.source, '--validation', validation, '--contexts', contexts,
                   '--target', target or self.target, '--timeout', str(self.policy['timeout'])]
        return command + (['--compile-only'] if compile_only else [])

    def fixtures(self, label, compiler, compile_only=False):
        if self.packet:
            self.stage(f'{label}-fixture', self.packet_command(compiler,
                self.out / f'{label}-validation', self.out / f'{label}-contexts', compile_only=compile_only))
            if compile_only:
                return
        else:
            self.stage(f'{label}-oracle', ['python3', self.tools / 'validate_shuffle.py',
                '--ispc', compiler, '--cxx', self.llvm / 'clang++',
                '--output', self.out / f'{label}-validation'])
            self.stage(f'{label}-contexts', ['python3', self.tools / 'build_shuffle_bench.py',
                '--ispc', compiler, '--cxx', self.llvm / 'clang++', '--build', self.build,
                '--source-root', self.source, '--type', self.policy['type'],
                '--output', self.out / f'{label}-contexts'])
        self.check_inventory(label, self.out / f'{label}-contexts/preflight.log')

    def run_fixture(self, label):
        """Runtime half of a compile-only packet fixture: the independent oracle, then the inventory."""
        self.stage(f'{label}-oracle-run', [self.oracle_binary(label)], cwd=self.out)
        self.stage(f'{label}-preflight', [self.benchmark_binary(label), '--benchmark_list_tests=true'],
                   cwd=self.out)
        self.check_inventory(label, self.out / f'{label}-preflight.log')

    def check_inventory(self, label, preflight):
        rows = preflight.read_text().splitlines()
        if sorted(rows) != self.cases(True):
            raise ValueError(f'{label}: benchmark inventory differs from fixed evaluator')
        for confirmation in (False, True):
            phase = 'confirmation' if confirmation else 'discovery'
            cases = self.cases(confirmation)
            inventory_label = f'{label}-{phase}-inventory'
            self.stage(inventory_label, [self.benchmark_binary(label),
                '--benchmark_list_tests=true', '--benchmark_filter=' + case_filter(cases)])
            if sorted((self.out / f'{inventory_label}.log').read_text().splitlines()) != cases:
                raise ValueError(f'{label}: {phase} filter changes fixed inventory')

    def compile_candidate(self):
        if runner.sha256(self.patch) != self.report['patch_sha256']:
            raise ValueError('submitted patch changed after validation')
        self.stage('patch-apply', ['git', '-C', self.source, 'apply', self.patch])
        if sorted(self.git('diff', '--name-only').splitlines()) != sorted(self.paths):
            raise ValueError('applied patch changes unexpected paths or no content')
        if self.git('diff', '--summary'):
            raise ValueError('applied patch changes file metadata')
        self.stage('candidate-build', ['cmake', '--build', self.build, '--target', 'ispc',
                                      '-j', str(self.policy['jobs'])])
        shutil.copy2(self.build / 'bin/ispc', self.out / 'candidate-ispc')

    def build_candidate(self):
        self.compile_candidate()
        self.fixtures('candidate', self.out / 'candidate-ispc')
        self.compile_inherited()
        self.check_harness_sources()
        self.compiler_tests()

    def compile_inherited(self):
        if self.packet:
            for inherited in fixture_packet.INHERITED_TARGETS.get(self.target, ()):
                self.stage('candidate-vnni-compile', self.packet_command(self.out / 'candidate-ispc',
                    self.out / 'candidate-vnni-unverified', self.out / 'candidate-vnni-contexts',
                    inherited, True))
        else:
            self.stage('candidate-vnni-compile', ['python3', self.tools / 'validate_shuffle.py',
                '--ispc', self.out / 'candidate-ispc', '--cxx', self.llvm / 'clang++',
                '--target', 'avx2vnni-i32x8', '--compile-only',
                '--output', self.out / 'candidate-vnni-unverified'])

    def check_harness_sources(self):
        for name in ('contexts.ispc', 'contexts.cpp'):
            if runner.sha256(self.out / 'baseline-contexts' / name) != runner.sha256(self.out / 'candidate-contexts' / name):
                raise ValueError('baseline and candidate harness sources differ')

    def compiler_tests(self):
        known =self.report.get('baseline', {}).get('lit_failures', [])
        new_failures = sorted(set(self.stage_lit('candidate-lit')) - set(known))
        if new_failures:
            raise ValueError('candidate introduces lit failures: ' + ', '.join(new_failures))
        patterns = self.packet['manifest']['functional_globs'] if self.packet else ['shuffle*.ispc']
        tests = sorted({path for pattern in patterns for path in self.source.glob('tests/func-tests/' + pattern)})
        if not tests:
            raise ValueError('no functional tests for the selected builtin family')
        self.report['functional_test_sha256'] = {str(p.relative_to(self.source)): runner.sha256(p) for p in tests}
        self.stage('candidate-functional', ['python3', self.source / 'scripts/run_tests.py',
            '--target=' + self.target, '--compiler=clang++',
            '--jobs=' + str(self.policy['jobs']), '--non-interactive', *tests],
            timeout=self.policy['timeout'], environment={'ISPC_HOME': str(self.build / 'bin'),
                'PATH': str(self.llvm) + os.pathsep + os.environ.get('PATH', '')})

    def measure(self, confirmation=False, screen=None):
        """Paired discovery, confirmation or a bounded screen (discovery protocol on the profile's labels)."""
        label = 'screen' if screen else 'confirmation' if confirmation else 'discovery'
        print(label, flush=True)
        started = time.monotonic()
        job = {key: self.policy[key] for key in ('cpu', 'runs', 'repetitions', 'min_gain', 'max_regression')}
        cases = sorted(screen['cases']) if screen else self.cases(confirmation)
        job.update(hypothesis=self.request['hypothesis'], baseline_revision=self.policy['baseline_revision'],
                   candidate_revision=self.policy['baseline_revision'] + '+patch-' + self.report['patch_sha256'],
                   baseline=str(self.benchmark_binary('baseline')),
                   candidate=str(self.benchmark_binary('candidate')), metric='cpu_time',
                   timeout=self.policy['timeout'], expected_cases=cases,
                   filter=case_filter(cases),
                   checks=[[str(self.oracle_binary(name))] for name in ('baseline', 'candidate')])
        paired_protocol = self.policy.get('protocol') == 'paired'
        if paired_protocol:
            for key in ('runs', 'repetitions'):
                job.pop(key)
            controls = self.control_cases(cases)
            regression_only = benchmark_gate.regression_only_cases(self.policy, controls)
            if regression_only:
                job['regression_only_cases'] = regression_only
            job.update(pairs=screen['pairs'] if screen else self.policy['pairs'],
                       control_cases=[case for case in controls if case not in regression_only])
            if screen:
                # A CI narrows with sqrt(pairs): widen the A/A bounds so the short screen
                # tests the same host stability as the full gate, not a stricter one.
                job['aa_bound_scale'] = (self.policy['pairs'] / screen['pairs']) ** 0.5
                if screen.get('process_repetitions', 1) > 1:
                    job['process_repetitions'] = screen['process_repetitions']
            if confirmation:
                job['cpu'] = self.report['discovery']['measurement_cpu']
            else:
                layout = self.report.get('prepared_layout') if screen else None
                job['layout_baseline'] = str(self.artifact(layout) if layout else self.layout_binary())
                if 'aa_recovery_cpu' in self.policy:
                    job['aa_recovery_cpu'] = self.policy['aa_recovery_cpu']
        job_path = self.out / f'{label}-job.json'
        directory = getattr(self, 'screen_attempt_directory', self.out / label)
        report_path = directory / 'report.json'
        if screen and hasattr(self, 'screen_attempt_directory') and report_path.is_file():
            result = json.loads(report_path.read_bytes())
            binaries = {name: runner.sha256(Path(job[name]))
                        for name in ('baseline', 'candidate', 'layout_baseline')}
            if (result.get('job') != job or result.get('binaries') != binaries
                    or json.loads(job_path.read_bytes()) != job or result.get('phase') != 'discovery'
                    or result.get('protocol') != paired.PROTOCOL):
                raise ValueError(f'completed paired screen disagrees with frozen input: {report_path}')
            seconds = (report_path.stat().st_mtime_ns - job_path.stat().st_mtime_ns) / 1e9
            if seconds < 0:
                raise ValueError(f'completed paired screen predates its frozen job: {report_path}')
        else:
            timing_gate = getattr(self, 'screen_timing_gate', nullcontext) if screen else nullcontext
            with timing_gate():
                job_path.write_text(json.dumps(job, indent=2) + '\n')
                directory.mkdir(parents=True)
                if paired_protocol:
                    thresholds = self.report.get('frozen_thresholds') if confirmation else None
                    result = paired.experiment(job, directory, thresholds)
                    if label == 'discovery' and 'thresholds' in result:
                        self.report['frozen_thresholds'] = result['thresholds']
                else:
                    result = runner.experiment(job, directory)
            seconds = time.monotonic() - started
        self.report[label] = dict(status=result['status'], report=str(report_path), seconds=round(seconds, 3))
        if paired_protocol:
            self.report[label].update(measurement_cpu=result['measurement_cpu'],
                                      aa_gate=result.get('aa_gate'), aa_attempts=[
                                          dict(cpu=attempt['cpu'], **attempt['gate'])
                                          for attempt in result.get('aa_attempts', [])])
        if screen:
            self.report[label].update(regression_only_cases=job.get('regression_only_cases', []), cases=[
                {key: row[key] for key in ('name', 'status', 'control', 'trimmed_mean_ratio', 'ci95')}
                for row in result.get('cases', [])])
        self.save()
        return result['status']

    def layout_binary(self):
        """Baseline contexts relinked with layout_pad bytes in front of the ISPC object."""
        fixture = json.loads(self.artifact('baseline-validation/fixture.json').read_text())
        links = [command['argv'] for command in fixture['commands'] if command['label'] == 'contexts-link']
        if len(links) != 1:
            raise ValueError('cannot find the baseline contexts link command')
        argv, contexts = list(links[0]), self.artifact('baseline-contexts')
        directory = self.out / 'baseline-layout'
        directory.mkdir()
        pad = directory / 'layout_pad.S'
        pad.write_text('    .text\n    .globl lab_layout_pad\n    .type lab_layout_pad, @function\n'
                       f"lab_layout_pad:\n    .fill {self.policy['layout_pad']}, 1, 0xcc\n"
                       '    .size lab_layout_pad, .-lab_layout_pad\n    .section .note.GNU-stack,"",@progbits\n')
        self.stage('baseline-layout-pad', [self.llvm / 'clang++', '-c', pad, '-o', directory / 'layout_pad.o'],
                   cwd=directory)
        ispc_object = str(contexts / 'contexts.o')
        if argv.count(ispc_object) != 1 or argv.count('-o') != 1:
            raise ValueError('unexpected baseline contexts link command')
        argv.insert(argv.index(ispc_object), str(directory / 'layout_pad.o'))
        binary = directory / self.benchmark_binary('baseline').name
        argv[argv.index('-o') + 1] = str(binary)
        self.stage('baseline-layout-link', argv, cwd=directory)
        # The ISPC code must actually move off its 64-byte phase, with identical instructions.
        nm = self.llvm / 'llvm-nm'
        symbols = [line.split()[-1] for line in subprocess.check_output(
            [str(nm), '--defined-only', ispc_object], text=True).splitlines() if line.split()[1:2] == ['T']]

        def addresses(path):
            table = {}
            for line in subprocess.check_output([str(nm), '--defined-only', str(path)], text=True).splitlines():
                parts = line.split()
                if len(parts) == 3:
                    table[parts[2]] = int(parts[0], 16)
            return table

        original, shifted = addresses(self.benchmark_binary('baseline')), addresses(binary)
        deltas = {name: shifted[name] - original[name] for name in symbols if name in original and name in shifted}
        if not deltas or len(set(deltas.values())) != 1 or next(iter(deltas.values())) % 64 == 0:
            raise ValueError(f'layout padding did not shift the ISPC code off its 64-byte phase: {deltas}')
        self.stage('baseline-layout-inventory', [binary, '--benchmark_list_tests=true',
                                                 '--benchmark_filter=' + case_filter(self.cases())], cwd=directory)
        if sorted((self.out / 'baseline-layout-inventory.log').read_text().splitlines()) != self.cases():
            raise ValueError('layout baseline inventory differs')
        self.report['layout_control'] = dict(pad_bytes=self.policy['layout_pad'], ispc_code_shift=next(iter(deltas.values())),
                                             symbols=len(deltas), binary_sha256=runner.sha256(binary))
        return binary

    def measure_official(self):
        name, adapter = self.gate
        directory = self.out / name.replace('_', '-')
        print(directory.name, flush=True)
        self.report[name] = dict(status='running', report=str(directory / 'report.json'))
        self.save()
        cpu = self.report['confirmation']['measurement_cpu']
        recovery_cpu = self.policy.get('aa_recovery_cpu')
        try:
            result = adapter.evaluate(
                self.source, self.build, self.llvm, self.home / 'baseline-ispc', self.artifact('candidate-ispc'),
                [self.oracle_binary(label) for label in ('baseline', 'candidate')], directory,
                cpu=cpu, aa_recovery_cpu=recovery_cpu if recovery_cpu != cpu else None,
                target=self.target, element_type=self.policy['type'],
                min_gain=self.policy['min_gain'],
                max_regression=self.policy['max_regression'], timeout=self.policy['timeout'],
                **adapter.options(self.policy))
        except Exception:
            self.report[name]['status'] = 'failed'
            raise
        self.report[name].update(
            status=result['status'], aa_gate=result['aa_gate'], measurement_cpu=result['measurement_cpu'],
            aa_attempts=[dict(cpu=attempt['cpu'], **attempt['gate'])
                         for attempt in result.get('aa_attempts', [])],
            cases=[{key: row[key] for key in ('name', 'status', 'control', 'trimmed_mean_ratio', 'ci95')}
                   for row in result.get('cases', [])])
        return result['status']

    def replay_emission(self, trial):
        image = self.out / f'{trial[0]}-emission.bin'
        self.stage(f'{trial[0]}-emission', [self.llvm / 'llvm-objcopy', '-O', 'binary',
            '--only-section=.text', '--only-section=.rodata', trial[1], image])
        if not image.stat().st_size:
            raise ValueError('benchmark emitted no executable image')
        return runner.sha256(image)

    def check_prior_emissions(self, *, check_baseline=False):
        archives = getattr(self, 'prior_evaluations', ())
        if not archives and not check_baseline:
            return None
        trials = [('baseline', self.benchmark_binary('baseline')),
                  ('candidate', self.benchmark_binary('candidate'))]
        for index, path in enumerate(archives, 1):
            trials.append((f'prior-{index}', path.parent / 'candidate-contexts/builtin-contexts'))
        hashes = {label: self.replay_emission((label, binary)) for label, binary in trials}
        self.report['emission_sha256'] = hashes
        other = {label for label, value in hashes.items() if label != 'candidate' and value == hashes['candidate']}
        return sorted(other) or None

    def emission_verdict(self, *, check_baseline=False):
        """duplicate_emission or no_material_improvement when timing cannot show anything new."""
        self.report['caller_assembly_sha256'] = {
            label: runner.sha256(self.out / f'{label}-contexts/contexts.s') for label in ('baseline', 'candidate')}
        duplicates = self.check_prior_emissions(check_baseline=check_baseline)
        if duplicates:
            self.report['duplicates'] = duplicates
            return 'duplicate_emission'
        if len(set(self.report['caller_assembly_sha256'].values())) == 1:
            self.report['reason'] = 'No change in final caller assembly; no speedup claimed'
            return 'no_material_improvement'
        return None

    def promote(self):
        status = self.measure()
        if status == 'candidate_for_confirmation':
            status = self.measure(confirmation=True)
            if status == 'candidate_for_confirmation' and getattr(self, 'gate', None):
                status = self.measure_official()
        return 'confirmed_for_review' if status == 'candidate_for_confirmation' else status

    @contextmanager
    def owned_worker(self):
        with worker_lock(self.home / 'worker.lock'):
            try:
                yield
            finally:
                # Only restore exact files owned by this dedicated worker.
                # Retained candidate binaries and patches remain reviewable.
                for name, content in self.originals.items():
                    (self.source / name).write_bytes(content)
                self.report['source_restored'] = bool(self.originals)

    def conclude(self, body):
        try:
            body()
        except Exception as error:
            self.report['status'] = 'failed'
            self.report['error'] = str(error)
            raise
        except KeyboardInterrupt:
            self.report['status'] = 'interrupted'
            raise
        finally:
            self.report['finished'] = self.report['status'] != 'interrupted'
            self.save()
        return self.report

    def skip_gate(self):
        gate = getattr(self, 'gate', None)
        if gate:
            self.report[gate[0]] = dict(status='skipped', reason='requires a qualifying T1 confirmation')

    def evaluate(self):
        self.skip_gate()

        def body():
            with self.owned_worker():
                with runner.host_access(exclusive=False):
                    self.prepare()
                    self.fixtures('baseline', self.home / 'baseline-ispc')
                    self.build_candidate()
                    shutil.copy2(self.build / 'CMakeCache.txt', self.out / 'CMakeCache.txt')
                    verdict = self.emission_verdict()
                self.report['status'] = verdict or self.promote()
        return self.conclude(body)

    def retain(self):
        names = ['candidate.patch', 'candidate-ispc', *(
            path.relative_to(self.out).as_posix() for directory in RETAINED_DIRECTORIES
            for path in sorted((self.out / directory).rglob('*')) if path.is_file())]
        if 'prepared_layout' in self.report:
            names.append(self.report['prepared_layout'])
        self.report['retained_artifacts'] = {name: runner.sha256(self.out / name) for name in names}
        self.save()

    def screen(self, *, prepare_only=False):
        """Build and qualify a screen, optionally leaving timing for its own stage."""
        self.report['phase'] = 'screen_preparation' if prepare_only else 'screen'

        def body():
            if not getattr(self, 'packet', None) or self.policy.get('protocol') != 'paired':
                raise ValueError('the screen stage requires a fixture packet and paired T1')
            with self.owned_worker():
                with runner.host_access(exclusive=False):
                    self.prepare()
                    self.fixtures('baseline', self.home / 'baseline-ispc', compile_only=True)
                    self.compile_candidate()
                    self.fixtures('candidate', self.out / 'candidate-ispc', compile_only=True)
                    self.compile_inherited()
                    self.check_harness_sources()
                    shutil.copy2(self.build / 'CMakeCache.txt', self.out / 'CMakeCache.txt')
                    self.retain()
                    # No candidate binary is executed until emission is known to be new.
                    verdict = self.emission_verdict(check_baseline=prepare_only)
                    if verdict is None:
                        self.run_fixture('baseline')
                        try:
                            self.run_fixture('candidate')
                        except subprocess.SubprocessError as error:
                            self.report['error'] = f"candidate rejected at {self.report['steps'][-1]}: {error}"
                            verdict = 'failed'
                    if verdict is None and prepare_only:
                        self.report['prepared_layout'] = self.layout_binary().relative_to(self.out).as_posix()
                        self.retain()
                self.report['status'] = verdict or ('prepared' if prepare_only else self.screen_timing())
        return self.conclude(body)

    def time_prepared_screen(self, prepared, attempts, aa_retries):
        for key in FROZEN_FIELDS:
            if prepared.get(key) != json.loads(json.dumps(self.report.get(key))):
                raise ValueError(f'preparation report {key} differs from this screen')
        self.report = dict(prepared, phase='screen', finished=False, screen_attempts=list(attempts))

        def body():
            if prepared['status'] != 'prepared':
                return
            with self.owned_worker():
                with runner.host_access(exclusive=False):
                    self.check_worker()
                    self.verify_retained(prepared)
                    if prepared.get('prepared_layout') not in prepared['retained_artifacts']:
                        raise ValueError('preparation has no retained layout control')
                attempt_root = self.out / 'screen-attempts'
                for _ in range(len(attempts), aa_retries + 1):
                    previous_directories = sorted(attempt_root.glob('attempt-*'))
                    last = previous_directories[-1] if previous_directories else None
                    last_report = last / 'report.json' if last is not None else None
                    previous_reports = {attempt['measurement']['report'] for attempt in self.report['screen_attempts']}
                    if (last_report is not None and last_report.is_file() and str(last_report) not in previous_reports
                            and json.loads(last_report.read_bytes()).get('status') not in ('running', 'failed')):
                        self.screen_attempt_directory = last
                    else:
                        self.screen_attempt_directory = attempt_root / f'attempt-{len(previous_directories) + 1:03d}'
                    self.report.pop('reason', None)
                    self.report['status'] = self.screen_timing()
                    self.report['screen_attempts'].append(dict(status=self.report['status'],
                                                               measurement=self.report['screen']))
                    self.save()
                    if self.report['status'] != 'deferred_noisy_baseline':
                        break
        return self.conclude(body)

    def screen_timing(self):
        profile = self.policy.get('screen')
        if profile is None:
            self.report['screen'] = dict(status='deferred', reason='policy has no frozen screen profile')
            self.report['reason'] = 'No screen profile; confirmation decides'
            return 'screen_uncertain'
        self.measure(screen=profile)
        disposition = screen_disposition(self.report['screen'], self.policy['min_gain'])
        if disposition == 'screen_uncertain':
            self.report['reason'] = f"Screen was inconclusive ({self.report['screen']['status']}); confirmation decides"
        elif disposition == 'no_material_improvement':
            self.report['reason'] = 'Every eligible screen CI excludes the minimum gain'
        return disposition

    def verify_screen(self, screen_report, *, audit_rejected=False):
        raw = screen_report.read_bytes()
        screened = json.loads(raw)
        self.report['screened'] = dict(report=str(screen_report), sha256=hashlib.sha256(raw).hexdigest(),
                                       status=screened.get('status'))
        if screened.get('phase') != 'screen' or screened.get('finished') is not True:
            raise ValueError('confirmation requires a finished screen report')
        if audit_rejected:
            timing = screened.get('screen') or {}
            if (screened['status'] not in AUDIT_REJECTIONS or not timing.get('cases')
                    or (timing.get('aa_gate') or {}).get('passed') is not True):
                raise ValueError('audit requires a measured rejected screen with passing A/A')
        elif screened['status'] not in SCREEN_PROCEEDS:
            raise ValueError(f"screen status {screened['status']} cannot proceed to confirmation")
        for key in FROZEN_FIELDS:
            if screened.get(key) != json.loads(json.dumps(self.report.get(key))):
                raise ValueError(f'screen report {key} differs from this confirmation')
        self.fixture_root = screen_report.parent
        return screened

    def verify_retained(self, screened):
        manifest = screened.get('retained_artifacts', {})
        missing = sorted(REQUIRED_ARTIFACTS - manifest.keys())
        if missing:
            raise ValueError('screen retained no ' + ', '.join(missing))
        for name, digest in manifest.items():
            path = self.artifact(name)
            if path.is_symlink() or not path.is_file() or runner.sha256(path) != digest:
                raise ValueError(f'retained screen artifact changed or missing: {name}')
        if runner.sha256(self.home / 'baseline-ispc') != screened['baseline']['ispc_sha256']:
            raise ValueError('cached baseline compiler changed since the screen')
        fixture = json.loads(self.artifact('baseline-validation/fixture.json').read_text())
        if runner.sha256(self.build / LIBRARY) != fixture['library_sha256']:
            raise ValueError('benchmark library changed since the screen')

    def confirm(self, screen_report, *, audit_rejected=False):
        """Full paired discovery and confirmation using retained screen binaries."""
        self.report['phase'] = 'audit' if audit_rejected else 'confirmation'
        self.skip_gate()

        def body():
            screened = self.verify_screen(Path(screen_report).resolve(), audit_rejected=audit_rejected)
            with self.owned_worker():
                with runner.host_access(exclusive=False):
                    self.check_worker()
                    self.verify_retained(screened)
                self.report.update({key: screened[key] for key in (
                    'baseline', 'caller_assembly_sha256', 'emission_sha256') if key in screened})
                self.report['status'] = self.promote()
                if self.report['status'] == 'confirmed_for_review' and audit_rejected:
                    self.report['status'] = 'confirmed_for_audit'
                if self.report['status'] == 'confirmed_for_review':
                    self.report['finalist_validation'] = dict(
                        status='pending', reason='full lit and functional suites run only for finalists')
        return self.conclude(body)


def finished_report(out, phase, policy, request):
    """A finished report of this phase for the same frozen inputs, or None when out is new."""
    path = Path(out) / 'evaluation.json'
    if not path.is_file():
        return None
    report = json.loads(path.read_text())
    if (report.get('phase') != phase or report.get('finished') is not True
            or report.get('policy') != policy or report.get('request') != request):
        raise ValueError(f'{out} holds an unfinished or different evaluation; use a new output')
    return report


def evaluate_screen(policy, request, worker, out, *, prior_evaluations=()):
    """Screen stage; returns the persisted report. A finished screen is returned without new effects."""
    existing = finished_report(out, 'screen', policy, request)
    if existing:
        return existing
    evaluation = Evaluation(policy, request, worker, Path(out))
    evaluation.prior_evaluations = tuple(Path(path) for path in prior_evaluations)
    return evaluation.screen()


def prepared_report(out, policy, request):
    path = Path(out) / 'preparation.json'
    if path.is_file():
        prepared = json.loads(path.read_bytes())
        if (prepared.get('phase') != 'screen_preparation' or prepared.get('finished') is not True
                or prepared.get('policy') != policy or prepared.get('request') != request
                or prepared.get('patch_sha256') != runner.sha256(Path(request['patch']))):
            raise ValueError(f'{path} disagrees with the frozen screen preparation')
        return prepared
    return finished_report(out, 'screen_preparation', policy, request)


def archive_interrupted(out, phase, policy, request):
    """Keep the original receipts before restarting an unfinished stage at its original path."""
    out = Path(out)
    path = out / 'evaluation.json'
    if not path.is_file():
        return
    report = json.loads(path.read_bytes())
    if (report.get('finished') is True or report.get('phase') not in (phase, None)
            or report.get('policy') != policy or report.get('request') != request
            or report.get('status') not in ('failed', 'interrupted')):
        return
    attempts = sorted(out.parent.glob(f'{out.name}-interrupted-*'))
    out.rename(out.with_name(f'{out.name}-interrupted-{len(attempts) + 1:03d}'))


def prepare_screen(policy, request, worker, out, *, prior_evaluations=()):
    """Build and qualify the candidate without performing any timed benchmark."""
    out = Path(out)
    if not (out / 'preparation.json').is_file():
        archive_interrupted(out, 'screen_preparation', policy, request)
    existing = prepared_report(out, policy, request)
    if existing is None:
        evaluation = Evaluation(policy, request, worker, out)
        evaluation.prior_evaluations = tuple(Path(path) for path in prior_evaluations)
        existing = evaluation.screen(prepare_only=True)
    path = out / 'preparation.json'
    if not path.exists():
        write_json(path, existing)
    return existing


def time_prepared_screen(policy, request, worker, out, *, aa_retries=0, timing_gate=nullcontext):
    """Time verified prepared fixtures, preserving completed attempts on resume."""
    out = Path(out)
    prepared = prepared_report(out, policy, request)
    if prepared is None or not (out / 'preparation.json').is_file():
        raise ValueError(f'{out} has no retained preparation')
    path = out / 'evaluation.json'
    previous = json.loads(path.read_bytes())
    attempts = previous.get('screen_attempts', [])
    if previous.get('phase') == 'screen':
        if (previous.get('policy') != policy or previous.get('request') != request
                or previous.get('patch_sha256') != prepared['patch_sha256']):
            raise ValueError(f'{out} holds a different prepared screen')
        if previous.get('finished') is True:
            if previous.get('status') != 'deferred_noisy_baseline' or len(attempts) > aa_retries:
                return previous
        if attempts and (attempts[-1]['status'] != 'deferred_noisy_baseline' or len(attempts) > aa_retries):
            # The last benchmark and its receipt were completed, even if the
            # process ended before conclude() could mark the wrapper finished.
            previous.update(status=attempts[-1]['status'], finished=True)
            write_json(path, previous)
            return previous
    if prepared['status'] != 'prepared':
        result = dict(prepared, phase='screen', screen_attempts=[])
        write_json(path, result)
        return result
    evaluation = Evaluation(policy, request, worker, out, resume=True)
    evaluation.screen_timing_gate = timing_gate
    return evaluation.time_prepared_screen(prepared, attempts, aa_retries)


def confirm_screened(policy, request, worker, screen_report_path, out, *, audit_rejected=False):
    """Confirm an eligible result, or independently audit a measured rejection."""
    screen_report_path = Path(screen_report_path).resolve()
    phase = 'audit' if audit_rejected else 'confirmation'
    existing = finished_report(out, phase, policy, request)
    if existing:
        screened = existing.get('screened', {})
        if (screened.get('report') != str(screen_report_path)
                or screened.get('sha256') != runner.sha256(screen_report_path)):
            raise ValueError(f'{out} confirmed a different screen report')
        return existing
    return Evaluation(policy, request, worker, Path(out)).confirm(screen_report_path, audit_rejected=audit_rejected)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('request', type=Path)
    parser.add_argument('--policy', required=True, type=Path)
    parser.add_argument('--worker', default='worker-1')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--stage', choices=('full', 'screen', 'confirm'), default='full')
    parser.add_argument('--screen-report', type=Path, help='finished screen evaluation.json (confirm stage)')
    parser.add_argument('--prior', type=Path, action='append', default=[],
                        help='earlier evaluation.json whose emission a screened candidate must not repeat')
    args = parser.parse_args()
    if (args.stage == 'confirm') != (args.screen_report is not None):
        parser.error('--screen-report is required with, and only with, --stage confirm')
    if args.prior and args.stage != 'screen':
        parser.error('--prior applies to --stage screen')
    try:
        policy, request = json.loads(args.policy.read_text()), json.loads(args.request.read_text())
        if args.stage == 'screen':
            result = evaluate_screen(policy, request, args.worker, args.output, prior_evaluations=args.prior)
        elif args.stage == 'confirm':
            result = confirm_screened(policy, request, args.worker, args.screen_report, args.output)
        else:
            result = Evaluation(policy, request, args.worker, args.output).evaluate()
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        print(f'evaluation failed: {error}', file=sys.stderr)
        return 1
    print(result['status'])
    passing = SCREEN_PROCEEDS if args.stage == 'screen' else ('confirmed_for_review', 'no_material_improvement')
    return 0 if result['status'] in passing else 2


if __name__ == '__main__':
    sys.exit(main())
