# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Render a constrained AVX2 popcnt graph in the tracked T0 fixture frame."""

import json
from pathlib import Path


FRAME = Path(__file__).with_name("screen_examples") / "popcnt_i64_croaring.cpp"
FRAME_START = "static inline __m256i popcnt8_even("

# Arity and immediate constraints are part of the generated-code boundary.
BINARY = {
    "and": "and_si256", "andnot": "andnot_si256", "or": "or_si256", "xor": "xor_si256",
    "add8": "add_epi8", "add16": "add_epi16", "add32": "add_epi32", "add64": "add_epi64",
    "sub8": "sub_epi8", "sub16": "sub_epi16", "sub32": "sub_epi32", "sub64": "sub_epi64",
    "mul16": "mullo_epi16", "mul32": "mullo_epi32",
    "shuffle8": "shuffle_epi8", "sad8": "sad_epu8",
    "madd8": "maddubs_epi16", "madd16": "madd_epi16",
    "pack_u16": "packus_epi16", "pack_u32": "packus_epi32",
    "unpack_lo32": "unpacklo_epi32", "unpack_hi32": "unpackhi_epi32",
    "permutev32": "permutevar8x32_epi32",
    "sllv32": "sllv_epi32", "sllv64": "sllv_epi64",
    "srlv32": "srlv_epi32", "srlv64": "srlv_epi64",
}
IMMEDIATE = {
    "srl16": ("srli_epi16", 1, 15), "srl32": ("srli_epi32", 1, 31),
    "srl64": ("srli_epi64", 1, 63), "sll16": ("slli_epi16", 1, 15),
    "sll32": ("slli_epi32", 1, 31), "sll64": ("slli_epi64", 1, 63),
    "shuffle32": ("shuffle_epi32", 1, 255), "permute64": ("permute4x64_epi64", 1, 255),
    "blend32": ("blend_epi32", 2, 255), "permute128": ("permute2x128_si256", 2, 255),
}
SPLATS = {"splat8": 8, "splat16": 16, "splat32": 32, "splat64": 64}


def seed():
    """The tracked CRoaring fixture's two offset tables, SAD and pack."""
    counts = [i.bit_count() for i in range(16)]
    return {
        "ops": [
            ["bytes", [4 + n for n in counts]], ["bytes", [4 - n for n in counts]],
            ["splat8", 15],
            ["and", "v0", 2], ["srl16", "v0", 4], ["and", 4, 2],
            ["shuffle8", 0, 3], ["shuffle8", 1, 5], ["sad8", 6, 7],
            ["and", "v1", 2], ["srl16", "v1", 4], ["and", 10, 2],
            ["shuffle8", 0, 9], ["shuffle8", 1, 11], ["sad8", 12, 13],
            ["shufps", 8, 14, 0x88], ["permute64", 15, 0xd8],
        ],
        "result": 16,
    }


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"expected integer in [{low}, {high}]")
    return value


def reference(value, index):
    if value in ("v0", "v1"):
        return value
    return f"r{integer(value, 0, index - 1)}"


def expression(op, args, index):
    def refs(count):
        return [reference(arg, index) for arg in args[:count]]

    if op in BINARY and len(args) == 2:
        return "_mm256_" + BINARY[op] + "(" + ", ".join(refs(2)) + ")"
    if op in IMMEDIATE:
        intrinsic, count, maximum = IMMEDIATE[op]
        if len(args) == count + 1:
            return f"_mm256_{intrinsic}(" + ", ".join(refs(count) + [str(integer(args[-1], 0, maximum))]) + ")"
    if op == "shufps" and len(args) == 3:
        left, right = refs(2)
        immediate = integer(args[-1], 0, 255)
        return (f"_mm256_castps_si256(_mm256_shuffle_ps(_mm256_castsi256_ps({left}), "
                f"_mm256_castsi256_ps({right}), {immediate}))")
    if op in SPLATS and len(args) == 1:
        bits = SPLATS[op]
        value = integer(args[0], -(1 << (bits - 1)), (1 << bits) - 1)
        if value > (1 << (bits - 1)) - 1:
            value -= 1 << bits
        suffix = "64x" if bits == 64 else str(bits)
        # Avoid spelling INT64_MIN as a positive, out-of-range decimal literal.
        literal = "(-9223372036854775807LL - 1)" if value == -(1 << 63) else str(value)
        return f"_mm256_set1_epi{suffix}({literal})"
    if op == "bytes" and len(args) == 1 and isinstance(args[0], list) and len(args[0]) in (16, 32):
        values = [integer(value, -128, 255) for value in args[0]]
        if len(values) == 16:
            values += values
        return "_mm256_setr_epi8(" + ", ".join(str(v - 256 if v > 127 else v) for v in values) + ")"
    raise ValueError(f"unsupported opcode or arity: {op}")


def render(program, frame):
    if not isinstance(program, dict) or set(program) != {"ops", "result"}:
        raise ValueError("program must contain exactly ops and result")
    ops = program["ops"]
    if not isinstance(ops, list) or not 1 <= len(ops) <= 48:
        raise ValueError("expected 1..48 straight-line operations")
    body = ["static inline __m256i popcnt8(__m256i v0, __m256i v1) {"]
    for index, row in enumerate(ops):
        if not isinstance(row, list) or not row or not isinstance(row[0], str):
            raise ValueError("operation must be an array starting with an opcode")
        body.append(f"    __m256i r{index} = {expression(row[0], row[1:], index)};")
    body.extend((f"    return {reference(program['result'], len(ops))};", "}", ""))
    if frame.count(FRAME_START) != 1:
        raise ValueError("tracked popcnt frame marker changed")
    trusted_wrappers = frame[frame.index(FRAME_START):]
    return "#include <cstddef>\n#include <cstdint>\n#include <immintrin.h>\n\n" + "\n".join(body) + "\n" + trusted_wrappers


def instruction_prompt():
    return (
        "The graph accepts v0 and v1 (two groups of four input uint64 lanes), returns one YMM "
        "containing eight ordered int32 results. An integer operand refers to the zero-based index "
        "of a preceding op, or use \"v0\"/\"v1\" as a vector operand. No code, instruction strings, "
        "loops, branches, memory, or executable files. Use only these JSON opcodes:\n"
        + json.dumps({
            "binary (op, x, y)": sorted(BINARY),
            "immediate (op, x[, y], imm)": {
                op: {"vectors": n, "immediate_max": maximum} for op, (_, n, maximum) in IMMEDIATE.items()
            },
            "shufps (op, x, y, imm)": "0..255",
            "splat (op, constant)": SPLATS,
            "bytes (op, [constant, ...])": "16 repeated or 32 bytes in [-128,255]",
        }, sort_keys=True)
    )
