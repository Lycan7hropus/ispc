# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Prepare a stricter, hash-pinned POPCNT packet for an existing x8/x16 fixture."""

import argparse
import hashlib
import json
from pathlib import Path
import re

import fixture_packet


def strengthen(packet_path, destination):
    packet = fixture_packet.load(packet_path)
    manifest = packet['manifest']
    width = re.search(r'x(8|16)(?:-nozmm)?$', manifest['target'])
    if width is None:
        raise ValueError('the parent fixture must have eight or sixteen lanes')
    lanes = int(width[1])
    ispc = packet['content']['oracle.ispc'].decode()
    match = re.search(r'export void oracle_all\(uniform (int32|int64) src', ispc)
    if match is None:
        raise ValueError('unexpected parent POPCNT oracle')
    word = match[1]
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
    cpp = '#include <algorithm>\n' + cpp.replace('    if (failures) {', f"""    // Exercise every cardinality in every lane, including carries across bytes and 32-bit halves.
    constexpr int lanes = {lanes};
    constexpr int word_bits = {word.removeprefix('int')};
    constexpr int canary = 0x5a5a5a5a;
    using CheckWord = {word}_t;
    using CheckBits = u{word}_t;
    std::vector<CheckWord> input(lanes * (word_bits + 1));
    std::vector<int32_t> guarded(input.size() + 2 * lanes, canary);
    int32_t *output = guarded.data() + lanes;
    for (int weight = 0; weight <= word_bits; ++weight) {{
        const CheckBits low = weight == word_bits ? ~CheckBits(0) : (CheckBits(1) << weight) - 1;
        for (int lane = 0; lane < lanes; ++lane) {{
            const int rotate = (lane * 7) % word_bits;
            input[weight * lanes + lane] = CheckWord(
                rotate ? CheckBits(low << rotate) | (low >> (word_bits - rotate)) : low);
        }}
    }}
    void (*static_kernels[lanes])(CheckWord *, int32_t *) = {{{static_kernels}}};
    for (int selected = 0; selected < lanes; ++selected) {{
        std::fill(guarded.begin(), guarded.end(), canary);
        for (int weight = 0; weight <= word_bits; ++weight)
            static_kernels[selected](input.data() + weight * lanes, output + weight * lanes);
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


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('packet', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    print(strengthen(args.packet, args.destination))
