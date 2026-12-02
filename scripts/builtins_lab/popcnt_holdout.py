# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Seal a finalist-only POPCNT holdout and keep its contamination ledger.

The sealed directory holds a secret seed, generated kernels and a driver with
embedded expected counts, all pinned by one identity digest. Selection stages
must not see it. 03_popcnt and the strict selection oracle are search inputs and
never count as holdout. A failed result, or any result reported as used for
tuning, turns the holdout into a search case; seal a new one for the next finalist.
"""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import secrets
import tempfile

from strengthen_popcnt_oracle import (Check, CANARY, MUTANTS, lane_width, mutation_summary,
                                      native_mutation_check, native_run)

SCHEMA = 1
HEADER = 'popcnt_holdout_ispc.h'
SOURCES = ('holdout.ispc', 'holdout.cpp')
SEARCH_EXPOSED = (
    'benchmarks/01_trivial/03_popcnt.ispc: public comparison, already used in search',
    'tests/func-tests/popcnt-*.ispc: functional tests run on every candidate',
    'strict selection oracle packets: one-lane static masks, even lanes, mask_for runtime masks, '
    'period-3 tail masks',
)
CLAIMS = (
    'Every lane sees every count 0..word_bits, at random bit positions, under each static mask.',
    'Lanes in one cardinality row have distinct counts, so any lane permutation changes a count.',
    'Each foreach length 0..2*width+1 and each start residue mod width is checked with one gang '
    'of guard cells on each side.',
    'Inactive lanes are checked only through stores: masked elements and guards keep the canary. '
    'The internal result of an inactive lane and faults from masked loads are not observed.',
    'Inputs are sampled; exhaustive only over counts, not over all words.',
)
# Compile-time masks the selection oracle does not use: name, ISPC condition, lane predicate.
STATIC_MASKS = (
    ('upper_half', 'programIndex >= programCount / 2', lambda lane, width, pick: lane >= width // 2),
    ('residue_3', 'programIndex % 3 == {pick3}', lambda lane, width, pick: lane % 3 == pick % 3),
    ('all_but_one', 'programIndex != {pick}', lambda lane, width, pick: lane != pick % width),
    ('bit_1', '(programIndex & 2) != 0', lambda lane, width, pick: lane & 2 != 0),
)


class HoldoutError(ValueError):
    pass


def selection_runtime_masks(width):
    """Full-gang runtime masks the strict selection oracle executes, mirroring its mask_for()."""
    full = (1 << width) - 1
    if width <= 16:
        return set(range(1 << width))
    masks = {0, full, 0x5555555555555555 & full, 0xaaaaaaaaaaaaaaaa & full}
    masks |= {1 << lane for lane in range(width)} | {full ^ (1 << lane) for lane in range(width)}
    wrap = (1 << 64) - 1
    for pattern in range(4 + 2 * width, 65536):
        value = pattern * 0x9e3779b97f4a7c15 & wrap
        value = (value ^ (value >> 30)) * 0xbf58476d1ce4e5b9 & wrap
        value = (value ^ (value >> 27)) * 0x94d049bb133111eb & wrap
        masks.add((value ^ (value >> 31)) & full)
    masks |= {sum(1 << lane for lane in range(width) if (lane + offset) % 3 == 0) for offset in range(3)}
    return masks


def static_lane_sets(width, pick):
    """Drop masks whose lane set equals a selection mask (all, even, singletons) or an earlier one."""
    seen = {frozenset(range(width)), frozenset(range(0, width, 2))} | {frozenset([lane]) for lane in range(width)}
    masks = []
    for name, condition, predicate in STATIC_MASKS:
        lanes = frozenset(lane for lane in range(width) if predicate(lane, width, pick))
        if lanes and lanes not in seen:
            seen.add(lanes)
            masks.append((name, condition.format(pick=pick % width, pick3=pick % 3), lanes))
    return masks


def scatter(rng, weight, word_bits):
    return sum(1 << bit for bit in rng.sample(range(word_bits), weight))


def holdout_values(rng, width, word_bits):
    """Cardinality rows with seeded bit positions, boundary words, then sparse and dense random gangs."""
    span, full = word_bits + 1, (1 << word_bits) - 1
    order = rng.sample(range(span), span)
    rows = [[order[(row + lane) % span] for lane in range(width)] for row in range(span)]
    if width > span:
        rows.append([order[0] if lane < span else order[1] for lane in range(width)])
    words = [scatter(rng, weight, word_bits) for row in rows for weight in row]
    edges = [0, full, 1, 1 << (word_bits - 1), full >> 1, 0x5555555555555555 & full,
             0xaaaaaaaaaaaaaaaa & full, 0x8080808080808080 & full, 0x0101010101010101 & full,
             (1 << 31) | (1 << (word_bits // 2)), full ^ (1 << (word_bits // 2 - 1))]
    for _ in range(4):
        words += [rng.choice(edges) for _ in range(width)]
    for gang in range(24):
        for _ in range(width):
            value = rng.getrandbits(word_bits)
            if gang % 3 == 0:
                value &= rng.getrandbits(word_bits) & rng.getrandbits(word_bits)
            elif gang % 3 == 1:
                value |= rng.getrandbits(word_bits) | rng.getrandbits(word_bits)
            words.append(value)
    return tuple(words), len(rows) * width


def build(target, word_bits, seed):
    """Generate the checks and sources for one sealed holdout. Pure in (target, word_bits, seed)."""
    width = lane_width(target)
    rng = random.Random(seed)
    values, static_span = holdout_values(rng, width, word_bits)
    n = len(values)
    key_bit = rng.randrange(31)
    keys = [rng.getrandbits(31) for _ in range(n)]
    active = [key >> key_bit & 1 == 1 for key in keys]
    masks = static_lane_sets(width, rng.randrange(width))
    checks = [Check(f'static-{name}', width, values, 0, static_span,
                    tuple(i % width in lanes for i in range(static_span)), blended=False)
              for name, _, lanes in masks]
    windows = [(length, rng.randrange(width)) for length in range(2 * width + 2)]
    windows += [(rng.randrange(width, 3 * width), residue) for residue in range(width)]
    for length, residue in windows:
        start = rng.randrange((n - length - 2 * width) // width) * width + residue
        checks.append(Check(f'window-{start}-{start + length}', width, values, start, start + length,
                            tuple(active[start:start + length]), blended=False))
    selected = selection_runtime_masks(width)
    gang_masks = {sum(1 << lane for lane in range(width) if active[base + lane])
                  for check in checks if check.label.startswith('window')
                  for base in range(check.start, check.stop - width + 1, width)}
    disjoint = not gang_masks & selected
    if width > 16 and not disjoint:
        raise HoldoutError('a runtime mask repeats a selection mask; seal with another seed')

    word = f'int{word_bits}'
    ispc = [f'// Sealed POPCNT finalist holdout for {target} {word}.\n',
            f'export void holdout_window(uniform {word} src[], uniform int32 key[], uniform int32 dst[],\n'
            f'                           uniform int start, uniform int stop) {{\n'
            f'    foreach (i = start ... stop) {{\n'
            f'        if ((key[i] & {1 << key_bit}) != 0)\n'
            f'            dst[i] = popcnt(src[i]);\n'
            f'    }}\n}}\n']
    for name, condition, _ in masks:
        ispc.append(f'\nexport void holdout_static_{name}(uniform {word} src[], uniform int32 dst[]) {{\n'
                    f'    {word} value = src[programIndex];\n'
                    f'    if ({condition})\n'
                    f'        dst[programIndex] = popcnt(value);\n}}\n')
    expected, cases, offset = [], [], 0
    for index, check in enumerate(checks):
        kernel = index + 1 if index < len(masks) else 0  # static checks come first, in kernel order
        cases.append(f'{{{kernel}, {check.start}, {check.stop}, {offset}, "{check.label}"}}')
        expected += check.expected()
        offset += check.stop - check.start + 2 * width
    suffix = 'ULL' if word_bits == 64 else 'u'
    statics = ', '.join(f'ispc::holdout_static_{name}' for name, _, _ in masks)
    cpp = f"""// Sealed POPCNT finalist holdout for {target} {word}. Expected counts come from Python int.bit_count().
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <vector>

#include "{HEADER}"

namespace {{
using Word = {word}_t;
using Bits = u{word}_t;
constexpr int width = {width};
constexpr int32_t canary = {CANARY:#x};
const Bits values[] = {{{', '.join(f'{v:#x}{suffix}' for v in values)}}};
const int32_t keys[] = {{{', '.join(map(str, keys))}}};
const int32_t expected[] = {{{', '.join(map(str, expected))}}};
struct Case {{
    int kernel, start, stop, expected;
    const char *label;
}};
const Case cases[] = {{{', '.join(cases)}}};
void (*const static_kernels[])(Word *, int32_t *) = {{{statics}}};
}} // namespace

int main() {{
    const int n = sizeof(values) / sizeof(values[0]);
    std::vector<Word> src(values, values + n);
    std::vector<int32_t> key(keys, keys + n), out(n + 2 * width);
    int32_t *dst = out.data() + width;
    int failures = 0, observed = 0;
    for (const Case &c : cases) {{
        std::fill(out.begin(), out.end(), canary);
        if (c.kernel == 0)
            ispc::holdout_window(src.data(), key.data(), dst, c.start, c.stop);
        else
            for (int g = c.start; g < c.stop; g += width)
                static_kernels[c.kernel - 1](src.data() + g, dst + g);
        for (int i = c.start - width; i < c.stop + width; ++i, ++observed) {{
            const int32_t want = expected[c.expected + i - c.start + width];
            if (dst[i] != want && failures++ < 20)
                std::printf("FAIL %s at %d: %d != %d\\n", c.label, i, dst[i], want);
        }}
    }}
    if (failures) {{
        std::printf("popcnt holdout: %d failures\\n", failures);
        return 1;
    }}
    std::printf("popcnt holdout passed (%d cases, %d observed elements)\\n",
                int(sizeof(cases) / sizeof(cases[0])), observed);
    return 0;
}}
"""
    sources = {'holdout.ispc': ''.join(ispc).encode(), 'holdout.cpp': cpp.encode()}
    facts = dict(width=width, key_bit=key_bit, static_masks=[name for name, _, _ in masks],
                 runtime_masks_disjoint=disjoint, cases=len(checks))
    return checks, sources, facts


def inside_repository(path):
    return any((parent / '.git').exists() for parent in (path, *path.parents))


def seal(directory, target, word_bits, seed=None):
    """Write a new sealed holdout outside any repository and return its identity."""
    directory = Path(directory).absolute()
    if inside_repository(directory.parent):
        raise HoldoutError('seal the holdout outside any repository a candidate can read')
    for attempt in range(8):
        chosen = seed or secrets.token_hex(16)
        try:
            checks, sources, facts = build(target, word_bits, chosen)
            break
        except HoldoutError:
            if seed or attempt == 7:
                raise
    self_test = mutation_summary(checks)
    if self_test['faithful'] or not all(self_test[mutant] for mutant in MUTANTS):
        raise HoldoutError(f'holdout cases do not separate the mutants: {self_test}')
    manifest = dict(schema=SCHEMA, family='popcnt', role='finalist_holdout', target=target,
                    word_bits=word_bits, seed=chosen, **facts, search_exposed=list(SEARCH_EXPOSED),
                    claims=list(CLAIMS),
                    sources={name: hashlib.sha256(raw).hexdigest() for name, raw in sources.items()})
    raw = (json.dumps(manifest, indent=2, sort_keys=True) + '\n').encode()
    directory.mkdir(mode=0o700)
    for name, data in [('manifest.json', raw), *sources.items()]:
        (directory / name).write_bytes(data)
        os.chmod(directory / name, 0o400)
    identity = hashlib.sha256(raw).hexdigest()
    append(directory, dict(event='sealed', identity=identity, simulated_self_test=self_test))
    return identity


def load(directory):
    """Return the manifest and sources after checking them against the sealed identity."""
    directory = Path(directory)
    raw = (directory / 'manifest.json').read_bytes()
    manifest = json.loads(raw)
    events = read_ledger(directory)
    if not events or events[0]['event'] != 'sealed' or events[0]['identity'] != hashlib.sha256(raw).hexdigest():
        raise HoldoutError('holdout manifest differs from its sealed identity')
    sources = {name: (directory / name).read_bytes() for name in SOURCES}
    if any(hashlib.sha256(data).hexdigest() != manifest['sources'][name] for name, data in sources.items()):
        raise HoldoutError('holdout source differs from its sealed identity')
    return manifest, sources, events


def read_ledger(directory):
    path = Path(directory) / 'ledger.jsonl'
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def append(directory, event):
    path = Path(directory) / 'ledger.jsonl'
    with path.open('a') as ledger:
        ledger.write(json.dumps(event, sort_keys=True) + '\n')
        ledger.flush()
        os.fsync(ledger.fileno())
    os.chmod(path, 0o600)


def state(directory):
    """Reduce the ledger: whether the holdout is still independent, why not, and recorded results."""
    manifest, _, events = load(directory)
    results = {}
    contamination = []
    for event in events[1:]:
        if event['event'] == 'evaluated':
            results[event['candidate']] = event
        elif event['event'] == 'contaminated':
            contamination.append(event)
    return dict(identity=events[0]['identity'], target=manifest['target'], word_bits=manifest['word_bits'],
                independent=not contamination, role='finalist_holdout' if not contamination else 'search',
                contamination=contamination, results=results)


@contextmanager
def ledger_lock(directory):
    with (Path(directory) / 'ledger.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def contaminate(directory, reason, by):
    """Record that a holdout result informed tuning. The holdout then counts as a search case."""
    with ledger_lock(directory):
        current = state(directory)
        append(directory, dict(event='contaminated', identity=current['identity'], reason=reason, by=by))
    return state(directory)


def evaluate(directory, candidate, runner):
    """Run one finalist once. A repeated call returns the recorded result without running again.

    The caller learns only pass or fail; the detailed log stays in the sealed directory.
    A failure reveals a counterexample, so it contaminates the holdout. An attempt that
    stopped before its result was recorded runs again in a new directory.
    """
    directory = Path(directory)
    with ledger_lock(directory):
        current = state(directory)
        if candidate in current['results']:
            return current['results'][candidate]
        if not current['independent']:
            raise HoldoutError('holdout is contaminated: ' + current['contamination'][0]['reason'])
        runs = directory / 'runs'
        runs.mkdir(mode=0o700, exist_ok=True)
        digest = hashlib.sha256(candidate.encode()).hexdigest()[:16]
        attempt = len(list(runs.glob(digest + '-*'))) + 1
        passed = runner(directory, runs / f'{digest}-{attempt:02d}')
        event = dict(event='evaluated', identity=current['identity'], candidate=candidate, passed=bool(passed))
        append(directory, event)
        if not passed:
            append(directory, dict(event='contaminated', identity=current['identity'], by=candidate,
                                   reason='failed finalist result can steer tuning'))
        return event


def native_runner(ispc, cxx):
    """Compile the sealed sources with a finalist compiler and run them on this host."""
    def run(directory, output):
        manifest, sources, _ = load(directory)
        return native_run(sources['holdout.ispc'].decode(), sources['holdout.cpp'].decode(), HEADER,
                          output, ispc, cxx, manifest['target'])
    return run


def native_self_test(directory, ispc, cxx, output):
    """Show on real code generation that the sealed driver rejects each caller-level mutant."""
    manifest, sources, _ = load(directory)
    return native_mutation_check(sources['holdout.ispc'].decode(), sources['holdout.cpp'].decode(), HEADER,
                                 output, ispc, cxx, manifest['target'])


def word_bits_for(element_type):
    if element_type not in {'int32', 'int64'}:
        raise HoldoutError(f'unsupported POPCNT holdout type: {element_type}')
    return int(element_type[3:])


def validate_scope(current, target, element_type):
    if current['target'] != target:
        raise ValueError(f"holdout target {current['target']} differs from packet target {target}")
    if current['word_bits'] != word_bits_for(element_type):
        raise ValueError('holdout element type differs from the measured case')


def prepare(directory, target, element_type, ispc, cxx):
    if not directory.exists():
        seal(directory, target, word_bits_for(element_type))
    current = state(directory)
    validate_scope(current, target, element_type)
    if not current['independent']:
        raise HoldoutError(f'holdout is no longer independent: {directory}')
    output = Path(tempfile.mkdtemp(prefix=directory.name + '-selftest-', dir=directory.parent))
    return native_self_test(directory, ispc, cxx, output)


def exposure(directory, contexts=(), readable_roots=()):
    """Reasons a candidate context could see this holdout; empty means none were found."""
    directory = Path(directory).resolve()
    manifest, _, events = load(directory)
    markers = dict(seed=manifest['seed'], identity=events[0]['identity'], path=str(directory))
    leaks = [f'context names the holdout {kind}' for text in contexts
             for kind, marker in markers.items() if marker in text]
    leaks += [f'holdout is readable under {root}' for root in readable_roots
              if directory.is_relative_to(Path(root).resolve())]
    return leaks


def availability(directory, compiler=None, host_runnable=False):
    """Which holdout stages can run now. Final validation needs all of compile, runtime and independence."""
    current = state(directory)
    stages = dict(
        simulated_self_test=dict(available=True, validates_candidates=False),
        compile=dict(available=compiler is not None and Path(compiler).is_file(),
                     reason=None if compiler else 'no finalist compiler'),
        runtime=dict(available=bool(host_runnable),
                     reason=None if host_runnable else f"host cannot run {current['target']}"),
        holdout=dict(available=current['independent'],
                     reason=None if current['independent'] else current['contamination'][0]['reason']),
    )
    stages['final_validation'] = dict(available=all(stages[name]['available']
                                                    for name in ('compile', 'runtime', 'holdout')))
    return stages


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('seal', 'status', 'evaluate', 'contaminate', 'self-test'):
        command = commands.add_parser(name)
        command.add_argument('--directory', required=True, type=Path)
    commands.choices['seal'].add_argument('--target', required=True)
    commands.choices['seal'].add_argument('--word-bits', required=True, type=int, choices=(32, 64))
    commands.choices['status'].add_argument('--compiler', type=Path)
    commands.choices['status'].add_argument('--host-runnable', action='store_true')
    for name in ('evaluate', 'self-test'):
        commands.choices[name].add_argument('--ispc', required=True, type=Path)
        commands.choices[name].add_argument('--cxx', required=True, type=Path)
    commands.choices['evaluate'].add_argument('--candidate', required=True)
    commands.choices['self-test'].add_argument('--output', required=True, type=Path)
    commands.choices['contaminate'].add_argument('--reason', required=True)
    commands.choices['contaminate'].add_argument('--by', required=True)
    args = parser.parse_args()
    if args.command == 'seal':
        result = dict(identity=seal(args.directory, args.target, args.word_bits))
    elif args.command == 'status':
        result = dict(state(args.directory), stages=availability(args.directory, args.compiler, args.host_runnable))
    elif args.command == 'evaluate':
        result = evaluate(args.directory, args.candidate, native_runner(args.ispc, args.cxx))
    elif args.command == 'self-test':
        result = native_self_test(args.directory, args.ispc, args.cxx, args.output)
    else:
        result = contaminate(args.directory, args.reason, args.by)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
