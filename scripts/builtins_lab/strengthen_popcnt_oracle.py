# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Prepare a stricter, hash-pinned POPCNT packet and its single-count correctness cases.

A `Check` is one kernel call observed element by element, guard cells included.
The generated C++ driver, the simulated backend below and the finalist holdout
use the same cases. The simulated backend models gangs, masks and stores. It
shows that a case set rejects a mutation, not that a compiled lowering is
correct; `native_mutation_check` compiles source-level mutants for that.
"""

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess

import fixture_packet

CANARY = 0x5a5a5a5a
MAX_WIDTH = 64
MUTANTS = ('zero_test', 'lane_permutation', 'out_of_bounds_store')


def lane_width(target):
    match = re.search(r'x(4|8|16|32|64)(?:-nozmm)?$', target)
    if match is None:
        raise ValueError(f'{target}: unknown gang width')
    return int(match[1])


def rotated_run(weight, rotate, word_bits):
    low = (1 << weight) - 1
    return ((low << rotate) | (low >> (word_bits - rotate))) & ((1 << word_bits) - 1)


def cardinality_table(word_bits):
    """Rows of MAX_WIDTH words. In any gang prefix, every lane sees every count 0..word_bits
    and every two lanes differ in some row, so any lane permutation changes a count."""
    span = word_bits + 1
    weights = [[(row + lane) % span for lane in range(MAX_WIDTH)] for row in range(span)]
    weights.append([0 if lane < span else word_bits for lane in range(MAX_WIDTH)])
    return [[rotated_run(weight, lane * 7 % word_bits, word_bits) for lane, weight in enumerate(row)]
            for row in weights]


@dataclass(frozen=True)
class Check:
    """One call over elements [start, stop) in gangs of `width` from `start`.

    `active[i - start]` selects the elements whose count is stored. A blended store
    writes -1 to inactive elements in range; a masked store leaves them untouched.
    Every other element in the guard band of one gang on each side must keep CANARY.
    """
    label: str
    width: int
    values: tuple
    start: int
    stop: int
    active: tuple
    blended: bool

    def expected(self):
        out = []
        for i in range(self.start - self.width, self.stop + self.width):
            if not self.start <= i < self.stop:
                out.append(CANARY)
            elif self.active[i - self.start]:
                out.append(self.values[i].bit_count())
            else:
                out.append(-1 if self.blended else CANARY)
        return out


def execute(check, mutant=None):
    """Simulated backend: lower each gang with an optional mutation and apply the store."""
    if mutant not in (None, *MUTANTS):
        raise ValueError(f'unknown mutant {mutant}')
    width, stored = check.width, {}
    for base in range(check.start, check.stop, width):
        words = [check.values[i] if i < len(check.values) else 0 for i in range(base, base + width)]
        if mutant == 'zero_test':
            counts = [int(word != 0) for word in words]
        elif mutant == 'lane_permutation':
            counts = [words[(lane + 1) % width].bit_count() for lane in range(width)]
        else:
            counts = [word.bit_count() for word in words]
        for lane, count in enumerate(counts):
            i = base + lane
            if i < check.stop and check.active[i - check.start]:
                stored[i] = count
            elif mutant == 'out_of_bounds_store':
                stored[i] = -1 if check.blended else count
            elif check.blended and i < check.stop:
                stored[i] = -1
    return [stored.get(i, CANARY) for i in range(check.start - width, check.stop + width)]


def rejected(checks, mutant):
    return [check.label for check in checks if execute(check, mutant) != check.expected()]


def selection_checks(width, word_bits):
    """The strict fixture's cases: each compile-time one-lane mask over every cardinality row,
    then every runtime tail length 0..2*width at every start offset in a gang."""
    values = tuple(word for row in cardinality_table(word_bits) for word in row[:width])
    checks = [Check(f'static-lane-{lane}', width, values, 0, len(values),
                    tuple(i % width == lane for i in range(len(values))), blended=False)
              for lane in range(width)]
    for count in range(2 * width + 1):
        for offset in range(width):
            start = width * (word_bits // 2) + offset
            checks.append(Check(f'runtime-tail-{count}-{offset}', width, values, start, start + count,
                                tuple((i + offset) % 3 == 0 for i in range(count)), blended=True))
    return checks


def mutation_summary(checks):
    """Count rejected checks per mutation; the faithful lowering must reject none."""
    return {mutant or 'faithful': len(rejected(checks, mutant)) for mutant in (None, *MUTANTS)}


STORE = re.compile(r'^(\s*)(dst\[[^\]\n]+\] = [^;\n]+;)$', re.MULTILINE)
PERMUTED = """static inline int32 lab_permuted_popcnt(int32 x) { return popcnt(rotate(x, 1)); }
static inline int32 lab_permuted_popcnt(int64 x) { return popcnt(rotate(x, 1)); }
#define popcnt(x) lab_permuted_popcnt(x)
"""


def mutate_ispc(source, mutant):
    """A caller-level mutant that imitates a wrong builtin count, lane or store."""
    if mutant == 'zero_test':
        return '#define popcnt(x) ((x) != 0 ? 1 : 0)\n' + source
    if mutant == 'lane_permutation':
        return PERMUTED + source
    if mutant == 'out_of_bounds_store':
        mutated, stores = STORE.subn(r'\1unmasked { \2 }', source)
        if not stores:
            raise ValueError('no output store to mutate')
        return mutated
    raise ValueError(f'unknown mutant {mutant}')


def native_run(ispc_source, driver, header, directory, ispc, cxx, target, timeout=120):
    """Compile and run one kernel and driver pair. A build failure raises; it is not a rejection."""
    directory = Path(directory)
    directory.mkdir(parents=True)
    kernels, source = directory / 'kernels.ispc', directory / 'driver.cpp'
    kernels.write_text(ispc_source)
    source.write_text(driver)
    obj, exe = directory / 'kernels.o', directory / 'driver'
    for argv in ([ispc, kernels, f'--target={target}', '--arch=x86-64', '-O2', '-o', obj,
                  '-h', directory / header],
                 [cxx, '-std=c++17', '-O2', '-mno-popcnt', source, obj, f'-I{directory}', '-o', exe]):
        subprocess.run([str(arg) for arg in argv], check=True, capture_output=True, timeout=timeout)
    result = subprocess.run([str(exe)], capture_output=True, text=True, timeout=timeout)
    (directory / 'run.log').write_text(result.stdout + result.stderr)
    return result.returncode == 0


def native_mutation_check(ispc_source, driver, header, directory, ispc, cxx, target):
    """The faithful build must pass and every mutant build must fail at run time."""
    directory = Path(directory)
    verdict = {'faithful': native_run(ispc_source, driver, header, directory / 'faithful', ispc, cxx, target)}
    for mutant in MUTANTS:
        verdict[mutant] = native_run(mutate_ispc(ispc_source, mutant), driver, header,
                                     directory / mutant, ispc, cxx, target)
    verdict['accepted'] = verdict['faithful'] and not any(verdict[mutant] for mutant in MUTANTS)
    return verdict


def cpp_table(word_bits):
    suffix = 'ULL' if word_bits == 64 else 'u'
    rows = (', '.join(f'{word:#x}{suffix}' for word in row) for row in cardinality_table(word_bits))
    return ',\n        '.join('{' + row + '}' for row in rows)


def strengthen(packet_path, destination):
    packet = fixture_packet.load(packet_path)
    manifest = packet['manifest']
    lanes = lane_width(manifest['target'])
    ispc = packet['content']['oracle.ispc'].decode()
    if 'oracle_static_lane_0' in ispc:
        raise ValueError('the parent fixture is already strengthened')
    match = re.search(r'export void oracle_all\(uniform (int32|int64) src', ispc)
    if match is None:
        raise ValueError('unexpected parent POPCNT oracle')
    word = match[1]
    word_bits = int(word.removeprefix('int'))
    for lane in range(lanes):
        ispc += f"""
export void oracle_static_lane_{lane}(uniform {word} src[], uniform int32 dst[]) {{
    {word} value = src[programIndex];
    if (programIndex == {lane})
        dst[programIndex] = popcnt(value);
}}
"""
    static_kernels = ', '.join(f'ispc::oracle_static_lane_{i}' for i in range(lanes))
    cpp = packet['content']['oracle.cpp'].decode()
    match = re.search(r'int32_t reference\((uint64_t|Bits) value\)', cpp)
    if match is None or cpp.count('    if (failures) {') != 1:
        raise ValueError('unexpected parent reference driver')
    bits = match[1]
    # Keep this text in step with selection_checks() and popcnt_research_queue.retarget_content().
    cpp = '#include <algorithm>\n' + cpp.replace('    if (failures) {', f"""    // Every lane sees every cardinality, and lanes differ within a row so a lane swap changes a count.
    constexpr int lanes = {lanes};
    constexpr int word_bits = {word_bits};
    constexpr int canary = {CANARY:#x};
    using CheckWord = {word}_t;
    using CheckBits = u{word}_t;
    static const CheckBits cardinality[][{MAX_WIDTH}] = {{
        {cpp_table(word_bits)}}};
    constexpr int rows = sizeof(cardinality) / sizeof(cardinality[0]);
    std::vector<CheckWord> input(lanes * rows);
    for (int row = 0; row < rows; ++row)
        for (int lane = 0; lane < lanes; ++lane)
            input[row * lanes + lane] = CheckWord(cardinality[row][lane]);
    std::vector<int32_t> guarded(input.size() + 2 * lanes, canary);
    int32_t *output = guarded.data() + lanes;
    void (*static_kernels[lanes])(CheckWord *, int32_t *) = {{{static_kernels}}};
    for (int selected = 0; selected < lanes; ++selected) {{
        std::fill(guarded.begin(), guarded.end(), canary);
        for (int row = 0; row < rows; ++row)
            static_kernels[selected](input.data() + row * lanes, output + row * lanes);
        for (int i = -lanes; i < int(input.size()) + lanes; ++i) {{
            const bool active = i >= 0 && i < int(input.size()) && i % lanes == selected;
            expect(output[i] == (active ? reference({bits}(CheckBits(input[i]))) : canary),
                   "static one-lane mask or guard", i);
        }}
    }}
    // Check zero length and every tail residue with independent active-lane and guard checks.
    std::vector<int32_t> tail_mask(2 * lanes);
    for (int count = 0; count <= 2 * lanes; ++count) {{
        for (int offset = 0; offset < lanes; ++offset) {{
            for (int i = 0; i < int(tail_mask.size()); ++i)
                tail_mask[i] = ((i + offset) % 3 == 0) ? (i + 1) : 0;
            std::fill(guarded.begin(), guarded.end(), canary);
            CheckWord *data = input.data() + lanes * (word_bits / 2) + offset;
            ispc::oracle_mask(data, tail_mask.data(), output, count);
            for (int i = -lanes; i < count + lanes; ++i) {{
                const int32_t expected = i < 0 || i >= count ? canary :
                    tail_mask[i] ? reference({bits}(CheckBits(data[i]))) : -1;
                expect(output[i] == expected, "runtime tail or guard", i);
            }}
        }}
    }}
    if (failures) {{""")
    packet['content'].update({'oracle.cpp': cpp.encode(), 'oracle.ispc': ispc.encode()})
    sources = {name: hashlib.sha256(raw).hexdigest() for name, raw in packet['content'].items()}
    manifest = dict(manifest, sources=sources)
    packet['raw'] = (json.dumps(manifest, indent=2) + '\n').encode()
    fixture_packet.freeze(packet, destination)
    return fixture_packet.load(destination / 'packet.json')['sha256']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('packet', type=Path)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--native', nargs=2, metavar=('ISPC', 'CXX'),
                        help='also compile the strengthened oracle with each mutant under destination/mutants')
    args = parser.parse_args()
    print(strengthen(args.packet, args.destination))
    if args.native:
        packet = fixture_packet.load(args.destination / 'packet.json')
        verdict = native_mutation_check(
            packet['content']['oracle.ispc'].decode(), packet['content']['oracle.cpp'].decode(),
            packet['manifest']['oracle_header'], args.destination.parent / (args.destination.name + '-mutants'),
            *args.native, packet['manifest']['target'])
        print(json.dumps(verdict))
        return 0 if verdict['accepted'] else 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
