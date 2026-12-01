# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Collect instruction counts for named callers in benchmark evidence."""

from collections import Counter
import re
import subprocess


def caller_instructions(path, functions):
    lines = path.read_text().splitlines()
    result = {}
    for function in functions:
        starts = [index for index, line in enumerate(lines)
                  if line.split("#", 1)[0].strip() == f"{function}:"]
        if len(starts) != 1:
            raise ValueError(f"{path}: expected one definition of {function}, got {len(starts)}")
        start = starts[0] + 1
        end = next((index for index in range(start, len(lines))
                    if lines[index].startswith(".Lfunc_end")), None)
        if end is None:
            raise ValueError(f"{path}: missing end of {function}")
        instructions = Counter()
        for line in lines[start:end]:
            code = line.split("#", 1)[0].strip()
            if code and not code.startswith(".") and not code.endswith(":"):
                instructions[code.split()[0]] += 1
        result[function] = dict(sorted(instructions.items()))
    return result


def binary_instructions(objdump, binary, caller):
    output = subprocess.check_output([objdump, '--no-show-raw-insn',
                                      '--disassemble-symbols=' + caller, binary],
                                     text=True, timeout=30)
    if f'<{caller}>:' not in output:
        raise ValueError(f'{caller}: missing official benchmark disassembly')
    return dict(sorted(Counter(re.findall(r'^\s*[0-9a-f]+:\s+([a-z][a-z0-9]+)\b', output, re.M)).items()))
