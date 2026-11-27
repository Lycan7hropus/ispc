# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Compare emitted x86 POPCNT callers across existing ISPC builds and targets."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

from run import execute, host_access, sha256


def compiler_entry(text):
    label, separator, executable = text.partition("=")
    if not separator or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", label):
        raise argparse.ArgumentTypeError("compiler must be LABEL=/path/to/ispc")
    path = Path(executable).resolve()
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"no compiler file at {path}")
    return label, path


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


def audit(args):
    labels = [label for label, _ in args.compiler]
    if len(labels) != len(set(labels)):
        raise ValueError("compiler labels must be unique")
    for target in args.target:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", target):
            raise ValueError(f"invalid target: {target}")
    if len(set(args.target)) != len(args.target):
        raise ValueError("targets must be unique")

    args.output.mkdir(parents=True, exist_ok=False)
    source = args.output / "probe.ispc"
    shutil.copyfile(args.source, source)
    report = {
        "probe_sha256": sha256(source),
        "opt": args.opt,
        "arch": "x86-64",
        "functions": args.function,
        "baseline": labels[0],
        "compilers": {},
        "comparisons": {},
    }
    with host_access(exclusive=False):
        for label, binary in args.compiler:
            directory = args.output / label
            directory.mkdir()
            version = directory / "version.txt"
            execute([str(binary), "--version"], version, args.timeout)
            results = {}
            report["compilers"][label] = {
                "path": str(binary),
                "sha256": sha256(binary),
                "version": version.read_text().strip(),
                "targets": results,
            }
            for target in args.target:
                target_dir = directory / target
                target_dir.mkdir()
                common = [str(binary), f"--target={target}", "--arch=x86-64",
                          f"-O{args.opt}", "--woff", str(source)]
                assembly = target_dir / "callers.s"
                ir = target_dir / "callers.ll"
                execute(common + ["--emit-asm", "-o", str(assembly)],
                        target_dir / "assembly.log", args.timeout)
                execute(common + ["--emit-llvm-text", "-o", str(ir)],
                        target_dir / "ir.log", args.timeout)
                results[target] = {
                    "assembly_sha256": sha256(assembly),
                    "ir_sha256": sha256(ir),
                    "instructions": caller_instructions(assembly, args.function),
                }
    baseline = report["compilers"][labels[0]]["targets"]
    for label in labels[1:]:
        comparisons = {}
        for target, result in report["compilers"][label]["targets"].items():
            old = baseline[target]["instructions"]
            changes = {}
            for function, counts in result["instructions"].items():
                before = old[function]
                changes[function] = {
                    name: counts.get(name, 0) - before.get(name, 0)
                    for name in sorted(counts.keys() | before.keys())
                    if counts.get(name, 0) != before.get(name, 0)
                }
            comparisons[target] = changes
        report["comparisons"][label] = comparisons
    path = args.output / "audit.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", action="append", type=compiler_entry, required=True,
                        help="LABEL=/path/to/ispc; the first compiler is the baseline")
    parser.add_argument("--target", action="append", required=True)
    parser.add_argument("--function", action="append", required=True)
    parser.add_argument("--source", type=Path, required=True, help="self-contained ISPC probe")
    parser.add_argument("--output", type=lambda path: Path(path).resolve(), required=True)
    parser.add_argument("--opt", type=int, choices=range(4), default=2)
    parser.add_argument("--timeout", type=int, default=60, help="seconds per compiler invocation")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    try:
        print(audit(args))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"POPCNT codegen audit failed: {error}; see {args.output}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
