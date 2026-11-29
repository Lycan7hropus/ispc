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
SKX_INT32_RECOVERY = {
    'official_even/min_time:0.100': 'official_even',
    'popcnt_stdlib_varying_int32_even/8192': 'popcnt_varying_int32_even',
    'popcnt_stdlib_varying_int64_even/8192': 'popcnt_varying_int64_even',
}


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


def seed_ir(archived, element_type):
    bits = element_type.removeprefix('int')
    declaration = re.search(rf'^declare .*@llvm.ctpop.TYPE_SUFFIX\(i{bits}\).*$', archived, re.M)
    definition = re.search(rf'^define [^\n]*@__popcnt_int{bits}_varying\(.*?^\}}', archived, re.M | re.S)
    if not declaration or not definition:
        raise ValueError(f'archived vector POPCNT is missing the {element_type} implementation')
    # Use a line-bounded declaration/definition anchor so the two types stay isolated.
    return declaration.group() + '\n\n' + definition.group() + '\n'


def write_patch(out, policy, body, element_type, comment, intrinsic):
    bits = element_type.removeprefix('int')
    before = stock_file(policy, BUILTIN)
    anchor = ';; dot product\n\n'
    if before.count(anchor) != 1 or f'@__popcnt_int{bits}_varying(' in before:
        raise ValueError('stock SKX builtin changed; review the seed and insertion point')
    after = before.replace(anchor, anchor + ';; ' + comment + '\n' + body + '\n')
    old_test = stock_file(policy, LIT)
    check = 'CHECK_SKX_X16'
    run = (f'// RUN: %{{ispc}} --emit-llvm-text -O3 --enable-llvm-intrinsics --target={TARGET} %s -o -'
           f' | FileCheck %s -check-prefix={check}\n')
    suffix = 'vyi' if element_type == 'int32' else 'vyI'
    signature = ('varying int popcnt_ispc_32(' if element_type == 'int32' else 'varying int64 popcnt_ispc_64(')
    lit = run + old_test.replace(signature, f'// {check}-LABEL: @popcnt_ispc_{bits}___{suffix}\n'
                                  f'// {check}: call{{{{.*}}}}<16 x i{bits}> @{intrinsic}\n' + signature)
    out.write_text(''.join(line for name, stock, candidate in ((BUILTIN, before, after), (LIT, old_test, lit))
                           for line in difflib.unified_diff(stock.splitlines(keepends=True),
                               candidate.splitlines(keepends=True), f'a/{name}', f'b/{name}')))



def vector_constant(width, kind, values):
    return '<' + ', '.join(f'{kind} {v}' for v in values * (width // len(values))) + '>'


def madd_ir():
    nibbles = vector_constant(64, 'i8', [15])
    lut = vector_constant(64, 'i8', [i.bit_count() for i in range(16)])
    ones8 = vector_constant(64, 'i8', [1])
    ones16 = vector_constant(32, 'i16', [1])
    shift = vector_constant(16, 'i32', [4])
    return f"""declare <64 x i8> @llvm.x86.avx512.pshuf.b.512(<64 x i8>, <64 x i8>) nounwind readnone
declare <32 x i16> @llvm.x86.avx512.pmaddubs.w.512(<64 x i8>, <64 x i8>) nounwind readnone
declare <16 x i32> @llvm.x86.avx512.pmaddw.d.512(<32 x i16>, <32 x i16>) nounwind readnone

define <WIDTH x i32> @__popcnt_int32_varying(<WIDTH x i32> %v, <WIDTH x MASK> %mask) nounwind readnone alwaysinline {{
  %shifted = lshr <16 x i32> %v, {shift}
  %rawlo = bitcast <16 x i32> %v to <64 x i8>
  %rawhi = bitcast <16 x i32> %shifted to <64 x i8>
  %lo = and <64 x i8> %rawlo, {nibbles}
  %hi = and <64 x i8> %rawhi, {nibbles}
  %countlo = call <64 x i8> @llvm.x86.avx512.pshuf.b.512(<64 x i8> {lut}, <64 x i8> %lo)
  %counthi = call <64 x i8> @llvm.x86.avx512.pshuf.b.512(<64 x i8> {lut}, <64 x i8> %hi)
  %bytes = add <64 x i8> %countlo, %counthi
  %pairs = call <32 x i16> @llvm.x86.avx512.pmaddubs.w.512(<64 x i8> %bytes, <64 x i8> {ones8})
  %counts = call <16 x i32> @llvm.x86.avx512.pmaddw.d.512(<32 x i16> %pairs, <32 x i16> {ones16})
  %masked = select <16 x i1> %mask, <16 x i32> %counts, <16 x i32> zeroinitializer
  ret <16 x i32> %masked
}}
"""


def static_mask_ir():
    lines = []
    vector = 'poison'
    for lane in range(LANES):
        lines += [f'  %x{lane} = extractelement <16 x i32> %v, i32 {lane}',
                  f'  %c{lane} = call i32 @llvm.ctpop.i32(i32 %x{lane})',
                  f'  %s{lane} = insertelement <16 x i32> {vector}, i32 %c{lane}, i32 {lane}']
        vector = f'%s{lane}'
    return """declare i1 @llvm.is.constant.v16i1(<16 x i1>)
declare i32 @llvm.ctpop.i32(i32) nounwind readnone
declare <16 x i32> @llvm.ctpop.v16i32(<16 x i32>) nounwind readnone

define <WIDTH x i32> @__popcnt_int32_varying(<WIDTH x i32> %v, <WIDTH x MASK> %mask) nounwind readnone alwaysinline {
entry:
  %known = call i1 @llvm.is.constant.v16i1(<16 x i1> %mask)
  %maskbits = bitcast <16 x i1> %mask to i16
  %partial = icmp ne i16 %maskbits, -1
  %usescalar = and i1 %known, %partial
  br i1 %usescalar, label %scalar, label %vector

scalar:
""" + '\n'.join(lines) + f"""
  %s = select <16 x i1> %mask, <16 x i32> {vector}, <16 x i32> zeroinitializer
  ret <16 x i32> %s

vector:
  %counts = call <16 x i32> @llvm.ctpop.v16i32(<16 x i32> %v)
  %masked = select <16 x i1> %mask, <16 x i32> %counts, <16 x i32> zeroinitializer
  ret <16 x i32> %masked
}}
"""


def add_fallbacks(out, job, policy):
    variants = (
        ('madd', madd_ir(), 'llvm.x86.avx512.pmaddw.d.512',
         'Accumulate the byte lookup counts directly into dwords with two multiply-adds.'),
        ('static-mask', static_mask_ir(), 'llvm.ctpop.v16i32',
         'Keep scalar per-lane counts when a partial execution mask is known at compile time.'),
    )
    requests = []
    for name, body, intrinsic, hypothesis in variants:
        patch = out / (name + '.patch')
        write_patch(patch, policy, body, 'int32', hypothesis, intrinsic)
        request = out / (name + '-request.json')
        write_json(request, dict(patch=str(patch), hypothesis=hypothesis))
        requests.append(str(request))
    job['on_regression'] = dict(cases=SKX_INT32_RECOVERY, requests=requests)


def continue_campaign(previous, out):
    previous = previous.resolve()
    jobs = json.loads((previous.parent / 'queue.json').read_text())
    state = json.loads((previous / 'state.json').read_text())
    if state['status'] != 'complete':
        raise ValueError('previous SKX queue has not completed')
    out.mkdir()
    for job in jobs:
        job.pop('prior_report', None)
        job['prior_reports'] = {attempt.get('variant', 'seed'): attempt['report']
                                for attempt in state['cells'][job['cell']]
                                if attempt['status'] not in ('interrupted', 'running')}
        if job['cell'] == f'{TARGET}:int32':
            if 'on_regression' in job:
                job['on_regression']['cases'] = SKX_INT32_RECOVERY
            else:
                add_fallbacks(out, job, json.loads(Path(job['policy']).read_text()))
    write_json(out / 'queue.json', jobs)


def activate(out, link):
    link = link.absolute()
    if link.exists() and not link.is_symlink():
        raise ValueError(f'{link}: refusing to replace a regular file or directory')
    pending = link.with_name(link.name + '.new')
    pending.symlink_to(out, target_is_directory=True)
    pending.replace(link)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--continue-results', type=Path)
    parser.add_argument('--policy', type=Path, help='existing paired evaluator policy to inherit')
    parser.add_argument('--seed', type=Path, help='archived SKX vector ctpop candidate LLVM IR')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--activate', type=Path, help='update a stable symbolic link for the active queue')
    parser.add_argument('--cpu', type=int)
    parser.add_argument('--recovery-cpu', type=int)
    args = parser.parse_args()
    out = args.output.resolve()
    if args.continue_results:
        if any(value is not None for value in (args.policy, args.seed, args.cpu, args.recovery_cpu)):
            parser.error('--continue-results reuses the archived policy, seed and CPUs')
        continue_campaign(args.continue_results, out)
        if args.activate:
            activate(out, args.activate)
        return
    if any(value is None for value in (args.policy, args.seed, args.cpu, args.recovery_cpu)):
        parser.error('new campaign requires --policy, --seed, --cpu and --recovery-cpu')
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
        write_patch(patch, baseline, seed_ir(archived, kind), kind,
                    'Varying POPCNT uses the same vector intrinsic as wider SKX targets.',
                    'llvm.ctpop.v16i' + kind.removeprefix('int'))
        request = cell / 'request.json'
        policy = cell / 'policy.json'
        write_json(request, dict(patch=str(patch), hypothesis=f'Use vector ctpop for {TARGET} varying {kind};'
                  ' compare against scalar lowering under full, constant partial and runtime masks.'))
        write_json(policy, dict(baseline, type=kind, cpu=args.cpu, aa_recovery_cpu=args.recovery_cpu,
                               packet=str(packet / CASE_FILE), packet_sha256=packet_hash))
        job = dict(cell=f'{TARGET}:{kind}', worker='bench', policy=str(policy), request=str(request))
        if kind == 'int32':
            add_fallbacks(cell, job, json.loads(policy.read_text()))
        jobs.append(job)
    write_json(out / 'queue.json', jobs)
    if args.activate:
        activate(out, args.activate)


if __name__ == '__main__':
    main()
