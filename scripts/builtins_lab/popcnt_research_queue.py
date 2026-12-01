# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Admit runnable experiments from a POPCNT research report after fixture preflight."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

import evaluate
import fixture_packet
from harness_dispatch import digest_file
from harness_family import git, read, run, save, wait_for_predecessor


def research_experiments(report, inventory):
    variants = {f"{v['target']}:{v['type']}:{v['form']}": v for v in inventory['variants']}
    sections = re.split(r'^Priority \d+ \((H\d+)\): ', report.split('Justified Non-Target Categories', 1)[0],
                        flags=re.MULTILINE)
    experiments = {}
    for hypothesis, section in zip(sections[1::2], sections[2::2], strict=True):
        covered, = re.findall(r'^Covered Variant IDs: (.+)$', section, re.MULTILINE)
        ids = re.findall(r'[a-z0-9][a-z0-9_.-]*:int(?:32|64):varying', covered)
        title, _, _ = section.partition('\n')
        expected = int(re.search(r'\((\d+) Variants?\)$', title.strip()).group(1))
        if len(ids) != expected:
            raise ValueError(f'{hypothesis}: covered variants differ from the stated count')
        for variant in ids:
            if variant not in variants or variant in experiments:
                raise ValueError(f'{variant}: missing from inventory or listed twice')
            experiments[variant] = dict(hypothesis=hypothesis, rationale=section.strip(),
                                        host_runnable=variants[variant]['host_runnable'])
    if not experiments:
        raise ValueError('report lists no experiments')
    return experiments


def retarget_content(original, target):
    """Reuse the reviewed callers while matching the oracle buffers to the gang."""
    width = int(re.search(r'x(4|8|16|32|64)(?:-nozmm)?$', target)[1])
    content = dict(original['content'])
    if width == 16:
        return content

    def replace_once(text, old, new):
        if text.count(old) != 1:
            raise ValueError(f'unexpected POPCNT fixture template: {old}')
        return text.replace(old, new)

    cpp = content['oracle.cpp'].decode()
    mask_code = """constexpr int gang_width = WIDTH;
constexpr int mask_count = gang_width < 16 ? 1 << gang_width : 65536;

uint64_t mask_for(unsigned pattern) {
    if constexpr (gang_width <= 16)
        return pattern;
    if (pattern == 0)
        return 0;
    if (pattern == 1)
        return ~uint64_t(0);
    if (pattern == 2)
        return 0x5555555555555555ULL;
    if (pattern == 3)
        return 0xaaaaaaaaaaaaaaaaULL;
    if (pattern < 4 + gang_width)
        return uint64_t(1) << (pattern - 4);
    if (pattern < 4 + 2 * gang_width)
        return ~(uint64_t(1) << (pattern - 4 - gang_width));
    uint64_t value = uint64_t(pattern) * 0x9e3779b97f4a7c15ULL;
    value = (value ^ (value >> 30)) * 0xbf58476d1ce4e5b9ULL;
    value = (value ^ (value >> 27)) * 0x94d049bb133111ebULL;
    return value ^ (value >> 31);
}
""".replace('WIDTH', str(width))
    cpp = replace_once(cpp, 'int failures = 0;', mask_code + '\nint failures = 0;')
    for before, after in (
        ('dst(n + 16)', 'dst(n + gang_width)'),
        ('dst64(n + 16)', 'dst64(n + gang_width)'),
        ('((i / 16) >> (i % 16) & 1)', '(mask_for((i / gang_width) % mask_count) >> (i % gang_width) & 1)'),
        ('shift * 16', 'shift * gang_width'),
        ('pattern < 65536', 'pattern < mask_count'),
        ('int32_t lanes[16]', 'int32_t lanes[gang_width]'),
        ('int32_t out[16]', 'int32_t out[gang_width]'),
        ('(pattern >> lane & 1)', '(mask_for(pattern) >> lane & 1)'),
        ('(n / 16)) * 16', '(n / gang_width)) * gang_width'),
        ('pattern * 16 + lane', 'pattern * gang_width + lane'),
        ('constexpr int lanes = 16;', 'constexpr int lanes = gang_width;'),
        ('%d values, 65536 masks', '%d values, %d chain masks'),
        ('nested, reduce, chain)\\n", n)', 'nested, reduce, chain)\\n", n, mask_count)'),
        ('Every runtime mask, with one pattern per gang.', 'Runtime masks with one pattern per gang.'),
        ('Dependent chain under every mask pattern of one group.', 'Dependent chain under each selected mask.'),
    ):
        cpp = replace_once(cpp, before, after)
    if cpp.count('lane < 16') != 2:
        raise ValueError('unexpected POPCNT chain loops')
    cpp = cpp.replace('lane < 16', 'lane < gang_width')

    ispc = content['oracle.ispc'].decode()
    start = ispc.index('export void oracle_static_lane_0(')
    word = re.search(r'export void oracle_static_lane_0\(uniform (int32|int64) src', ispc[start:])[1]
    ispc = ispc[:start]
    for lane in range(width):
        ispc += f"""
export void oracle_static_lane_{lane}(uniform {word} src[], uniform int32 dst[]) {{
    {word} value = src[programIndex];
    if (programIndex == {lane})
        dst[programIndex] = popcnt(value);
}}
"""
    kernels = ', '.join(f'ispc::oracle_static_lane_{lane}' for lane in range(width))
    cpp, replacements = re.subn(r'(?<=static_kernels\[lanes\]\)\(CheckWord \*, int32_t \*\) = \{)[^}]+',
                                kernels, cpp)
    if replacements != 1:
        raise ValueError('unexpected POPCNT static lane kernel table')
    contexts = replace_once(content['contexts.cpp'].decode(), 'i % 16 == (i / 16) % 16',
                            f'i % {width} == (i / {width}) % {width}')
    content.update({'oracle.cpp': cpp.encode(), 'oracle.ispc': ispc.encode(),
                    'contexts.cpp': contexts.encode()})
    return content


def stage_packet(root, target, kind, template, stock_files):
    directory = root / 'cells' / f'{target}-{kind}'
    directory.mkdir(parents=True, exist_ok=True)
    packet = Path(template['packet'])
    original = fixture_packet.load(packet, template['packet_sha256'])
    source_target = re.sub(r'^sse4\.[12]-', 'sse4-', target).replace('avx10.2', 'avx10_2', 1)
    source = f'builtins/target-{source_target}.ll'
    if source not in stock_files:
        raise ValueError(f'missing builtin source {source}')
    name = 'popcnt_' + re.sub(r'[^a-zA-Z0-9_]', '_', f'{target}_{kind}')
    content = retarget_content(original, target)
    hashes = {name: hashlib.sha256(raw).hexdigest() for name, raw in content.items()}
    manifest = dict(original['manifest'], name=name, target=target, allowed_paths=[source], sources=hashes)
    staged = directory / 'packet' / 'packet.json'
    if not staged.exists():
        fixture_packet.freeze(dict(original, content=content, raw=(json.dumps(manifest, indent=2) + '\n').encode()),
                              staged.parent)
    if fixture_packet.load(staged)['manifest'] != manifest:
        raise ValueError(f'{target}:{kind}: staged packet changed')
    return staged


def preflight(packet, cache, llvm, compile_only):
    directory = packet.parents[1]
    packet_sha256 = digest_file(packet)
    expected = 'compile_only_runtime_unverified' if compile_only else 'verified'
    for previous in sorted(directory.glob('preflight-*/oracle/fixture.json')):
        proof = read(previous)
        if proof['status'] == expected and proof['packet_sha256'] == packet_sha256:
            return previous
    index = len(list(directory.glob('preflight-*'))) + 1
    output = directory / f'preflight-{index:02d}'
    fixture_packet.compile_packet(packet, cache / 'baseline-ispc', Path(llvm) / 'clang++',
                                  cache / 'build', cache / 'source', output / 'oracle',
                                  output / 'contexts', timeout=90, compile_only=compile_only)
    return output / 'oracle/fixture.json'


def request_handoff(old, root):
    state = read(old / 'supervisor.json')
    if state['current'] is not None or state['status'] == 'running':
        launch = read(old / 'supervisor-launch.json')
        pid = launch['pid']
        expected = b'\0'.join(os.fsencode(arg) for arg in launch['argv']) + b'\0'
        if Path(f'/proc/{pid}/cmdline').read_bytes() != expected:
            raise ValueError('predecessor process identity changed')
    stop = old / 'STOP'
    token = f'research-coverage-handoff:{root}\n'
    try:
        with stop.open('x') as owned:
            owned.write(token)
    except FileExistsError:
        if stop.read_text() != token:
            raise ValueError('existing STOP belongs to another operation')
    wait_for_predecessor(old)
    if stop.read_text() != token:
        raise ValueError('handoff marker changed')
    state = read(old / 'supervisor.json')
    if state['status'] not in {'stopped', 'complete', 'budget'} or state['current'] is not None:
        raise ValueError('predecessor did not finish its in-flight attempt')
    return state


def prepare_and_run(old, research, root, canonical, cache, inspect=False):
    plan_path = root / 'plan.json'
    if not inspect and (root / 'supervisor.json').exists():
        run(plan_path)
        return
    old_plan = read(old / 'plan.json')
    existing = {job['cell']: job for job in old_plan['jobs']}
    earlier_coverage = read(Path(old_plan['research_coverage'])) if 'research_coverage' in old_plan else {}
    report = research / 'gemini-report.md'
    snapshot = read(research / 'family-state.json')
    experiments = research_experiments(report.read_text(), snapshot)
    template_configs = {kind: read(Path(existing[f'avx2-i32x16-{kind}']['config']))
                        for kind in ('int32', 'int64')}
    templates = {kind: read(Path(config['policy'])) for kind, config in template_configs.items()}
    stock, = {policy['baseline_revision'] for policy in templates.values()}
    files = set(git(canonical, 'ls-tree', '-r', '--name-only', stock, 'builtins').splitlines())
    coverage = {}
    for variant, experiment in experiments.items():
        target, kind, _ = variant.split(':')
        job = existing.get(f'{target}-{kind}')
        coverage[variant] = dict(hypothesis=experiment['hypothesis'],
                                 status='existing_queue' if job else 'preflight_pending',
                                 host_runnable=experiment['host_runnable'])
        if job:
            continue
        earlier = earlier_coverage.get(variant, {})
        if earlier.get('status') == 'baseline_compile_only':
            coverage[variant] = earlier
            continue
        if inspect:
            continue
        entry = coverage[variant]
        try:
            packet = stage_packet(root, target, kind, templates[kind], files)
        except (OSError, ValueError) as error:
            entry.update(status='fixture_failed', reason=str(error))
        else:
            entry['packet'] = str(packet)
    if inspect:
        counts = {label: sum(item['host_runnable'] == supported for item in coverage.values())
                  for label, supported in [('host_runnable', True), ('host_unsupported', False)]}
        print(json.dumps(dict(**counts, existing=sum(c['status']=='existing_queue' for c in coverage.values()))))
        return
    coverage_path = root / 'research-coverage.json'
    save(coverage_path, coverage)
    print('Waiting for current attempt to finish', flush=True)
    state = request_handoff(old, root)
    print(f"Inherited {len(state['attempts'])} attempts and {len(state['leaders'])} leaders", flush=True)
    new_jobs = []
    with Path(old_plan['host_lock']).open('a') as host:
        fcntl.flock(host, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for variant, entry in sorted(coverage.items(), key=lambda row: not row[1]['host_runnable']):
            if entry['status'] != 'preflight_pending' or 'packet' not in entry:
                continue
            if (root / 'STOP').exists():
                print('Stopped before admitting more fixtures', flush=True)
                return
            target, kind, _ = variant.split(':')
            packet = Path(entry['packet'])
            directory = packet.parents[1]
            policy = dict(templates[kind])
            try:
                proof = preflight(packet, cache, policy['llvm'], compile_only=not entry['host_runnable'])
                entry['evidence'] = str(proof)
                if entry['host_runnable']:
                    repo = directory / 'source'
                    if not repo.exists():
                        git(canonical, 'worktree', 'add', '--detach', str(repo), stock)
                    if git(repo, 'rev-parse', 'HEAD') != stock or git(repo, 'status', '--porcelain'):
                        raise ValueError(f'preflight worktree changed: {repo}')
                    policy.update(repo=str(repo), packet=str(packet), packet_sha256=digest_file(packet))
                    evaluate.validate_policy(policy)
                    save(directory / 'policy.json', policy)
                    research_config = template_configs[kind]['research']
                    (directory / 'prompt.txt').write_text(
                        f'Implement a single testable POPCNT change for {variant}, starting at the pinned baseline. '
                        f'Use the following Gemini experiment as evidence. Verify relevant caller assembly and '
                        'preserve the other type, active lanes, partial masks, and tails. A combined change must '
                        'first be split into independently testable per-type changes for this fixture. '
                        'The frozen runner decides whether to promote the result.\n\n'
                        + experiments[variant]['rationale'] + '\n', encoding='utf-8')
                    config = dict(template_configs[kind], policy=str(directory / 'policy.json'),
                                  prompt=str(directory / 'prompt.txt'), research=research_config)
                    save(directory / 'config.json', config)
                    new_jobs.append(dict(cell=f'{target}-{kind}', config=str(directory / 'config.json'),
                                         seed='stock', evidence=str(proof)))
                    entry['status'] = 'admitted'
                else:
                    entry['status'] = 'baseline_compile_only'
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                entry.update(status='fixture_failed', reason=str(error))
            save(coverage_path, coverage)
            print(variant, entry['status'], flush=True)
    plan = dict(old_plan, jobs=[*new_jobs, *existing.values()], research_coverage=str(coverage_path))
    plan.pop('continue_from', None)
    save(plan_path, plan)
    state.update(status='running', current=None, plan_sha256=digest_file(plan_path))
    save(root / 'supervisor.json', state)
    run(plan_path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('old', 'research', 'root', 'canonical', 'cache'):
        parser.add_argument('--' + name, required=True, type=Path)
    parser.add_argument('--inspect', action='store_true')
    args = parser.parse_args()
    args.root.mkdir(parents=True, exist_ok=True)
    with (args.root / 'admission.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        prepare_and_run(**vars(args))


if __name__ == '__main__':
    main()
