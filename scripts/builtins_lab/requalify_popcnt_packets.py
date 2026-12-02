#!/usr/bin/env python3
# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Re-derive every packet of a POPCNT family plan with the current strict oracle.

python3 scripts/builtins_lab/requalify_popcnt_packets.py OLD_ROOT/plan.json NEW_ROOT \
    --cache BENCH_CACHE [--cells CELL ...]

For each job the earlier single-count block (if any) is removed and the current
strengthen_popcnt_oracle.strengthen() is applied, so a packet staged by an older
oracle generation gets the lane-permutation table. Each new packet must then
pass on the stock compiler (fixture preflight) and reject every native mutant.
Results go to NEW_ROOT/requalified.json; finished cells are not redone.
"""

import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import fixture_packet
import strengthen_popcnt_oracle as strict
from evaluate_queue import save
from harness_dispatch import digest_file

FIRST_STATIC = '\nexport void oracle_static_lane_0('
CPP_GUARD = '    if (failures) {'


def read(path):
    return json.loads(Path(path).read_bytes())


def parent_content(content):
    """Return packet content without an earlier single-count oracle block."""
    ispc, cpp = content['oracle.ispc'].decode(), content['oracle.cpp'].decode()
    if FIRST_STATIC not in ispc:
        if 'constexpr int lanes =' in cpp:
            raise ValueError('oracle driver has a single-count block without static kernels')
        return dict(content)
    head, tail = ispc.split(FIRST_STATIC, 1)
    names = re.findall(r'export\s+(?:uniform\s+)?\w+\s+(\w+)\(', FIRST_STATIC + tail)
    if not names or any(not re.fullmatch(r'oracle_static_lane_\d+', name) for name in names):
        raise ValueError('unexpected kernels after the static lane kernels')
    lines = cpp.splitlines(keepends=True)
    if lines[0] == '#include <algorithm>\n':
        lines = lines[1:]
    start = next(i for i, line in enumerate(lines) if line.startswith('    constexpr int lanes ='))
    if not lines[start - 1].startswith('    //'):
        raise ValueError('single-count block has no leading comment')
    stop = next(i for i, line in enumerate(lines) if line.startswith(CPP_GUARD))
    if stop < start:
        raise ValueError('single-count block follows the failure report')
    cpp = ''.join(lines[:start - 1] + lines[stop:])
    if cpp.count(CPP_GUARD) != 1 or 'static one-lane' in cpp or 'cardinality' in cpp:
        raise ValueError('single-count block was not removed cleanly')
    return dict(content, **{'oracle.ispc': head.encode(), 'oracle.cpp': cpp.encode()})


def requalify(packet_path, destination):
    """Freeze the strengthened packet under destination/packet and return its path."""
    staged = destination / 'packet'
    if not (staged / 'packet.json').exists():
        packet = fixture_packet.load(packet_path)
        content = parent_content(packet['content'])
        sources = {name: hashlib.sha256(raw).hexdigest() for name, raw in content.items()}
        manifest = dict(packet['manifest'], sources=sources)
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp) / 'parent'
            fixture_packet.freeze(dict(packet, content=content,
                                       raw=(json.dumps(manifest, indent=2) + '\n').encode()), parent)
            strict.strengthen(parent / 'packet.json', staged)
    return staged / 'packet.json'


def check(packet_path, destination, cache, llvm):
    proof = destination / 'preflight/oracle/fixture.json'
    if not proof.exists():
        fixture_packet.compile_packet(packet_path, cache / 'baseline-ispc', Path(llvm) / 'clang++',
                                      cache / 'build', cache / 'source', proof.parent,
                                      destination / 'preflight/contexts', timeout=180)
    fixture = read(proof)
    packet = fixture_packet.load(packet_path)
    verdict_path = destination / 'mutants.json'
    if not verdict_path.exists():
        verdict = strict.native_mutation_check(
            packet['content']['oracle.ispc'].decode(), packet['content']['oracle.cpp'].decode(),
            packet['manifest']['oracle_header'], destination / 'mutants', cache / 'baseline-ispc',
            Path(llvm) / 'clang++', packet['manifest']['target'])
        save(verdict_path, verdict)
    return fixture, read(verdict_path)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('plan', type=Path)
    parser.add_argument('root', type=Path)
    parser.add_argument('--cache', type=Path, required=True)
    parser.add_argument('--cells', nargs='*')
    args = parser.parse_args()
    args.root, args.cache = args.root.resolve(), args.cache.resolve()
    plan = read(args.plan)
    args.root.mkdir(parents=True, exist_ok=True)
    out = args.root / 'requalified.json'
    results = read(out) if out.exists() else {}
    with Path(plan['host_lock']).open('a') as host:
        fcntl.flock(host, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for job in plan['jobs']:
            cell = job['cell']
            if args.cells and cell not in args.cells or results.get(cell, {}).get('status') == 'qualified':
                continue
            config = read(job['config'])
            policy = read(Path(job['config']).parent / config['policy'])
            destination = args.root / 'cells' / cell
            entry = dict(source_packet=policy['packet'], source_packet_sha256=policy['packet_sha256'])
            try:
                fixture_packet.load(policy['packet'], policy['packet_sha256'])
                packet = requalify(Path(policy['packet']), destination)
                fixture, mutants = check(packet, destination, args.cache, policy['llvm'])
                entry.update(packet=str(packet), packet_sha256=digest_file(packet),
                             preflight=fixture.get('status'), mutants=mutants)
                ok = fixture.get('status') == 'verified' and mutants.get('accepted') is True
                entry['status'] = 'qualified' if ok else 'rejected'
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, StopIteration) as error:
                entry.update(status='failed', reason=str(error))
            results[cell] = entry
            save(out, results)
            print(cell, entry['status'], entry.get('reason', ''), flush=True)
    return 0 if all(row['status'] == 'qualified' for row in results.values()) else 1


if __name__ == '__main__':
    sys.exit(main())
