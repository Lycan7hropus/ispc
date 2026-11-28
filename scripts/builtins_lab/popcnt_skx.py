# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Create hash-pinned SKX POPCNT packets and queue inputs on a fixed ISPC baseline."""

import argparse
import difflib
import hashlib
import json
from pathlib import Path
import re
import subprocess

import fixture_packet
import official_popcnt

TARGET = 'avx512skx-x16'
LANES = 16
MASKS = 1 << LANES
LEGACY = Path(__file__).parent / 'packets/popcnt_i64_avx2'
TYPES = ('int32', 'int64')
BUILTIN = f'builtins/target-{TARGET}.ll'
LIT = 'tests/lit-tests/3615.ispc'
CASE_FILE = 'packet.json'


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n')


def legacy(name):
    return (LEGACY / name).read_text()


def typed_ispc(text, element_type):
    text = text.replace('int64', element_type)
    return text.replace(f'uniform {element_type} oracle_reduce', 'uniform int64 oracle_reduce').replace(
        f'uniform {element_type} reduce_all', 'uniform int64 reduce_all').replace(
        f'    {element_type} sum = 0;', '    int64 sum = 0;')


def contexts(element_type, other):
    original = legacy('contexts.ispc')
    body, controls = original.split('export void control_int32', 1)
    controls = ('export void control_int32' + controls).replace('control_int32', f'control_{other}')
    controls = controls.replace('control_' + other + '(uniform int32 src[]',
                                'control_' + other + f'(uniform {other} src[]')
    body = body[body.index('#define POPCNT8'):]
    ispc = '\n'.join(original.splitlines()[:2]) + '\n' + typed_ispc(body, element_type) + controls
    cpp = legacy('contexts.cpp').replace('// Google Benchmark driver for the popcnt(varying int64) T1 contexts (contexts.ispc).',
                                         '// Google Benchmark driver for the SKX x16 POPCNT caller shapes.')
    cpp = cpp.replace('src32', 'control_src').replace('dst64', 'nested_result')
    cpp = cpp.replace('std::vector<int64_t> src = std::vector<int64_t>', f'std::vector<{element_type}_t> src = std::vector<{element_type}_t>')
    cpp = cpp.replace('std::vector<int64_t> nested_result = std::vector<int64_t>', f'std::vector<{element_type}_t> nested_result = std::vector<{element_type}_t>')
    cpp = cpp.replace('std::vector<int32_t> control_src = std::vector<int32_t>', f'std::vector<{other}_t> control_src = std::vector<{other}_t>')
    cpp = cpp.replace('src[i] = int64_t(', f'src[i] = {element_type}_t(')
    cpp = cpp.replace('control_src[i] = int32_t(src[i] >> 16);', f'control_src[i] = {other}_t(state >> 16);')
    cpp = cpp.replace('    std::vector<int32_t> dst =', '    std::vector<int64_t> uniform_src = std::vector<int64_t>(POPCNT_COUNT);\n    std::vector<int32_t> dst =')
    cpp = cpp.replace('            even[i]', '            uniform_src[i] = int64_t(state);\n            even[i]')
    cpp = cpp.replace('i % 8 == (i / 8) % 8 ? -1 : 0; // one active lane per group of 8, rotating',
                      f'i % {LANES} == (i / {LANES}) % {LANES} ? -1 : 0; // one active lane per gang')
    cpp = cpp.replace('control_int32', f'control_{other}')
    cpp = cpp.replace('control_uniform_int64(d.src.data()', 'control_uniform_int64(d.uniform_src.data()')
    return ispc, cpp


def oracle(element_type):
    original = legacy('oracle.ispc')
    ispc = '\n'.join(original.splitlines()[:2]) + '\n' + typed_ispc(original[original.index('export void'):], element_type)
    cpp = legacy('oracle.cpp')
    cpp = cpp.replace('// Independent oracle for popcnt(varying int64) on avx2-i32x8: bit-clearing reference, no POPCNT.',
                      '// Independent bit-clearing oracle for SKX x16 POPCNT.')
    cpp = re.sub(r'\bint64_t\b', 'Word', cpp).replace('    Word sum = 0;', '    int64_t sum = 0;')
    cpp = cpp.replace('namespace {\n', f'namespace {{\n\nusing Word = {element_type}_t;\nusing Bits = u{element_type}_t;\n')
    cpp = cpp.replace('reference(uint64_t', 'reference(Bits').replace(' ^ uint64_t(Word(r))', ' ^ Bits(r)')
    start = cpp.index('    std::vector<Word> values')
    end = cpp.index('    uint64_t state', start)
    cpp = cpp[:start] + '''    std::vector<Word> values = {
        0, -1, 1, Word(Bits(1) << (sizeof(Word) * 8 - 1)),
        Word(Bits(0x5555555555555555ULL)), Word(Bits(0xaaaaaaaaaaaaaaaaULL)),
        Word(Bits(0xffffffff00000000ULL)), Word(Bits(0x0f0f0f0f0f0f0f0fULL))};
    for (unsigned bit = 0; bit < sizeof(Word) * 8; ++bit) {
        values.push_back(Word(Bits(1) << bit));
        values.push_back(Word(~(Bits(1) << bit)));
    }
''' + cpp[end:]
    cpp = cpp.replace('values.size() % 8 || values.size() < 2048', f'values.size() < {LANES} * {MASKS}')
    cpp = cpp.replace('n + 8', f'n + {LANES}').replace('{1, 3, 7, 8, 9, 15, 17, 64, n}',
                                                       '{1, 3, 7, 8, 9, 15, 16, 17, 31, 32, 33, 64, n}')
    cpp = cpp.replace('// Every 8-lane runtime mask (group g uses mask pattern g % 256).',
                      '// Every runtime mask, with one pattern per gang.')
    cpp = cpp.replace('((i / 8) % 256 >> (i % 8) & 1)', f'((i / {LANES}) >> (i % {LANES}) & 1)')
    cpp = cpp.replace('shift * 8', f'shift * {LANES}').replace('0x123456789abcdefLL', 'Word(Bits(0x123456789abcdefLL))')
    cpp = cpp.replace('// 256 patterns need 2048 elements; use one 2048-element pass per data shift.',
                      '// Run one complete mask sweep for each corpus alignment.')
    cpp = cpp.replace('pattern < 256', f'pattern < {MASKS}').replace('lane < 8', f'lane < {LANES}')
    cpp = cpp.replace('lanes[8]', f'lanes[{LANES}]').replace('out[8]', f'out[{LANES}]')
    cpp = cpp.replace('(n / 8)) * 8', f'(n / {LANES})) * {LANES}').replace('pattern * 8 + lane', f'pattern * {LANES} + lane')
    cpp = cpp.replace('256 masks', f'{MASKS} masks')
    return ispc, cpp


def write_packet(out, element_type):
    other = next(kind for kind in TYPES if kind != element_type)
    contexts_ispc, contexts_cpp = contexts(element_type, other)
    oracle_ispc, oracle_cpp = oracle(element_type)
    sources = {'contexts.ispc': contexts_ispc, 'contexts.cpp': contexts_cpp, 'oracle.ispc': oracle_ispc,
               'oracle.cpp': oracle_cpp, 'config.h': legacy('config.h').replace('popcnt(varying int64)', 'SKX POPCNT')}
    out.mkdir()
    for name, content in sources.items():
        (out / name).write_text(content)
    manifest = json.loads(legacy(CASE_FILE))
    manifest.update(name=official_popcnt.PACKETS[TARGET, element_type], target=TARGET, allowed_paths=[BUILTIN, LIT],
                    sources={name: hashlib.sha256(content.encode()).hexdigest() for name, content in sources.items()})
    for key in ('cases', 'discovery_cases'):
        manifest[key] = [case.replace('control_int32', f'control_{other}') for case in manifest[key]]
    path = out / CASE_FILE
    write_json(path, manifest)
    return fixture_packet.load(path)['sha256']


def stock_file(policy, path):
    return subprocess.check_output(['git', '-C', policy['repo'], 'show',
                                    f'{policy["baseline_revision"]}:{path}'], text=True)


def write_patch(out, policy, archived, element_type):
    bits = element_type.removeprefix('int')
    declaration = re.search(rf'^declare .*@llvm.ctpop.TYPE_SUFFIX\(i{bits}\).*$', archived, re.M)
    definition = re.search(rf'^define [^\n]*@__popcnt_int{bits}_varying\(.*?^\}}', archived, re.M | re.S)
    if not declaration or not definition:
        raise ValueError(f'archived vector POPCNT is missing the {element_type} implementation')
    # Use a line-bounded declaration/definition anchor so the two types stay isolated.
    body = declaration.group() + '\n\n' + definition.group() + '\n'
    before = stock_file(policy, BUILTIN)
    anchor = ';; dot product\n\n'
    if before.count(anchor) != 1 or f'@__popcnt_int{bits}_varying(' in before:
        raise ValueError('stock SKX builtin changed; review the seed and insertion point')
    after = before.replace(anchor, anchor + ';; Varying POPCNT uses the same vector intrinsic as wider SKX targets.\n' + body + '\n')
    old_test = stock_file(policy, LIT)
    check = 'CHECK_SKX_X16'
    run = (f'// RUN: %{{ispc}} --emit-llvm-text -O3 --enable-llvm-intrinsics --target={TARGET} %s -o -'
           f' | FileCheck %s -check-prefix={check}\n')
    suffix = 'vyi' if element_type == 'int32' else 'vyI'
    signature = ('varying int popcnt_ispc_32(' if element_type == 'int32' else 'varying int64 popcnt_ispc_64(')
    lit = run + old_test.replace(signature, f'// {check}-LABEL: @popcnt_ispc_{bits}___{suffix}\n'
                                  f'// {check}: call{{{{.*}}}}<16 x i{bits}> @llvm.ctpop.v16i{bits}\n' + signature)
    out.write_text(''.join(line for name, stock, candidate in ((BUILTIN, before, after), (LIT, old_test, lit))
                           for line in difflib.unified_diff(stock.splitlines(keepends=True),
                               candidate.splitlines(keepends=True), f'a/{name}', f'b/{name}')))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--policy', type=Path, required=True, help='existing paired evaluator policy to inherit')
    parser.add_argument('--seed', type=Path, required=True, help='archived SKX vector ctpop candidate LLVM IR')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cpu', type=int, required=True)
    parser.add_argument('--recovery-cpu', type=int, required=True)
    args = parser.parse_args()
    out = args.output.resolve()
    baseline = json.loads(args.policy.read_text())
    archived = args.seed.read_text()
    out.mkdir()
    (out / 'seed.ll').write_text(archived)
    jobs = []
    for kind in TYPES:
        cell = out / kind
        cell.mkdir()
        packet = cell / 'packet'
        packet_hash = write_packet(packet, kind)
        patch = cell / 'candidate.patch'
        write_patch(patch, baseline, archived, kind)
        request = cell / 'request.json'
        policy = cell / 'policy.json'
        write_json(request, dict(patch=str(patch), hypothesis=f'Use vector ctpop for {TARGET} varying {kind};'
                  ' compare against scalar lowering under full, constant partial and runtime masks.'))
        write_json(policy, dict(baseline, type=kind, cpu=args.cpu, aa_recovery_cpu=args.recovery_cpu,
                               packet=str(packet / CASE_FILE), packet_sha256=packet_hash))
        jobs.append(dict(cell=f'{TARGET}:{kind}', worker='bench', policy=str(policy), request=str(request)))
    write_json(out / 'queue.json', jobs)


if __name__ == '__main__':
    main()
