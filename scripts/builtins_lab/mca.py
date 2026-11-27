#!/usr/bin/env python3
# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Static llvm-mca analysis of a POPCNT T0 candidate's measured loops (advisory only).

The masked POPCNT screen harness (screen_popcnt_masks_kernel.cpp) dlsym()s three frame functions
from kernel.so: lab_popcnt (runtime-mask cases), lab_popcnt_even (even_static) and
lab_popcnt_chain (chain_* cases). For each, the analysed block is the function's innermost loop:
the backward conditional branch with the smallest address span, from its target to the branch
inclusive (the per-group loop that the screen times; the outer "repeats" loop and constant set-up
are excluded). llvm-mca then reports throughput with -iterations=100 and a single-iteration
timeline (-iterations=1) whose dispatch-to-last-execute span estimates one group's latency.
In lab_popcnt_chain every group's input depends on the previous result, so its 100-iteration
cycles/iteration is the model's loop-carried latency estimate. Every instruction is mapped to its
uops.info measurement for the requested microarchitecture.

    python3 -I mca.py CANDIDATE_DIR_OR_KERNEL_SO --output DIR [--baseline DIR_OR_SO] [--json]
"""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

# python3 -I does not put the script directory on sys.path; add only this trusted lab directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import isa_lookup  # noqa: E402


DEFAULT_MCA = "/usr/lib/llvm-20/bin/llvm-mca"
DEFAULT_OBJDUMP = "/usr/lib/llvm-20/bin/llvm-objdump"
FUNCTIONS = {
    "lab_popcnt": ("all_on", "even", "odd", "sparse_one_lane", "random_mixed", "all_off"),
    "lab_popcnt_even": ("even_static",),
    "lab_popcnt_chain": ("chain_all_on", "chain_even"),
}
LINE = re.compile(r"^\s*([0-9a-f]+):\s+((?:[0-9a-f]{2} )+)\s*\t(.*)$")
TARGET = re.compile(r"^(?:0x)?([0-9a-f]+)\s*<")
GPR = {
    "R64": {"rax", "rbx", "rcx", "rdx", "rsi", "rdi", "rbp", "rsp", *(f"r{n}" for n in range(8, 16))},
    "R32": {"eax", "ebx", "ecx", "edx", "esi", "edi", "ebp", "esp", *(f"r{n}d" for n in range(8, 16))},
    "R16": {"ax", "bx", "cx", "dx", "si", "di", "bp", "sp", *(f"r{n}w" for n in range(8, 16))},
    "R8": {"al", "bl", "cl", "dl", "ah", "bh", "ch", "dh", "sil", "dil", "bpl", "spl",
           *(f"r{n}b" for n in range(8, 16))},
}
MEMORY = {"byte": "M8", "word": "M16", "dword": "M32", "qword": "M64", "xmmword": "M128",
          "ymmword": "M256", "zmmword": "M512"}
SUMMARY = {"Iterations": "iterations", "Instructions": "instructions", "Total Cycles": "total_cycles",
           "Total uOps": "total_uops", "Dispatch Width": "dispatch_width", "uOps Per Cycle": "uops_per_cycle",
           "IPC": "ipc", "Block RThroughput": "block_rthroughput"}


class AnalysisError(RuntimeError):
    """The candidate could not be analysed; the campaign records the reason and continues."""


def run_tool(argv, timeout, stdin=None):
    try:
        done = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as error:
        raise AnalysisError(f"{Path(argv[0]).name}: {error}") from error
    if done.returncode:
        raise AnalysisError(f"{Path(argv[0]).name} exited {done.returncode}: {done.stderr.strip()[:400]}")
    return done.stdout


def disassemble(binary, symbol, objdump=DEFAULT_OBJDUMP, intel=False, timeout=30):
    argv = [objdump, "-d", f"--disassemble-symbols={symbol}"]
    if intel:
        argv.append("--x86-asm-syntax=intel")
    rows = []
    for line in run_tool([*argv, str(binary)], timeout).splitlines():
        match = LINE.match(line)
        if not match:
            continue
        text = match.group(3).split("#")[0].strip()
        if not text:
            continue
        mnemonic, _, operands = text.partition("\t") if "\t" in text else text.partition(" ")
        rows.append(dict(address=int(match.group(1), 16), size=len(match.group(2).split()),
                         mnemonic=mnemonic.strip(), operands=operands.strip(), text=" ".join(text.split())))
    if not rows:
        raise AnalysisError(f"symbol {symbol} not found or empty in {Path(binary).name}")
    return rows


def branch_target(row):
    if not row["mnemonic"].startswith("j"):
        return None
    match = TARGET.match(row["operands"])
    return int(match.group(1), 16) if match else None


def control_transfer(row):
    return row["mnemonic"].startswith(("j", "call", "ret", "loop"))


def innermost_loop(rows):
    """The single-basic-block loop: a backward conditional branch whose body (target..branch)
    contains no other control transfer. If several exist, the one with most instructions."""
    addresses = {row["address"] for row in rows}
    loops = []
    for row in rows:
        target = branch_target(row)
        if row["mnemonic"] in ("jmp", "jmpq") or target is None or target > row["address"] or target not in addresses:
            continue
        body = [item for item in rows if target <= item["address"] <= row["address"]]
        if not any(control_transfer(item) for item in body[:-1]):
            loops.append((len(body), -target, body))
    if not loops:
        raise AnalysisError("no single-basic-block loop (backward conditional branch) found")
    return max(loops, key=lambda item: item[:2])[2]


def mca_source(block):
    """AT&T block for llvm-mca with the back edge pointed at a local label."""
    start = block[0]["address"]
    lines = [".Lblock:"]
    for row in block:
        if branch_target(row) == start:
            lines.append(f"\t{row['mnemonic']}\t.Lblock")
        else:
            lines.append(f"\t{row['mnemonic']}\t{row['operands']}" if row["operands"] else f"\t{row['mnemonic']}")
    return "\n".join(lines) + "\n"


def split_operands(text):
    parts, depth, current = [], 0, ""
    for char in text:
        if char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
        if char == "," and depth == 0:
            parts.append(current.strip())
            current = ""
        else:
            current += char
    if current.strip():
        parts.append(current.strip())
    return parts


def operand_forms(mnemonic, operands, size):
    """uops.info operand-form candidates for one Intel-syntax instruction (immediates ambiguous)."""
    choices = []
    for operand in split_operands(operands):
        word = operand.lower()
        if re.fullmatch(r"[xyz]mm\d+", word):
            choices.append([word[:3].upper()])
        elif re.fullmatch(r"k[0-7]", word):
            choices.append(["K"])
        elif re.fullmatch(r"mm[0-7]", word):
            choices.append(["MM"])
        elif "[" in word:
            kind = word.split(" ptr", 1)[0].strip() if " ptr" in word else ""
            choices.append([MEMORY.get(kind, "M")])
        elif TARGET.match(word) and mnemonic.lower().startswith(("j", "call")):
            choices.append(["Rel8"] if size == 2 else ["Rel32", "Rel8"])
        elif re.fullmatch(r"-?(0x[0-9a-f]+|\d+)", word):
            choices.append(["I8", "I32", "I16"])
        else:
            choices.append([next((name for name, regs in GPR.items() if word in regs), word.upper())])
    forms = [[]]
    for options in choices:
        forms = [form + [option] for form in forms for option in options]
    return [", ".join(form) for form in forms]


def compact_uops(entry):
    if not entry.get("found") or not entry.get("measured"):
        return {"found": bool(entry.get("found")), "measured": False}
    latency = []
    for item in entry.get("latency", []):
        if "cycles" in item:
            value = ("<=" if item.get("cycles_is_upper_bound") else "") + f"{item['cycles']}"
        elif "cycles_mem" in item:
            value = f"mem{' <=' if item.get('cycles_mem_is_upper_bound') else ' '}{item['cycles_mem']}"
        elif "min_cycles" in item:
            value = f"{item['min_cycles']}..{item['max_cycles']}"
        else:
            continue
        latency.append(f"{item.get('start')}->{item.get('target')} {value}")
    return {"string": entry["string"], "ports": entry["ports"], "uops": entry["uops"],
            "tp_unrolled": entry["tp_unrolled"], "tp_loop": entry["tp_loop"], "latency": latency}


def map_uops(intel_block, index, uarch):
    pairs = [(row["mnemonic"], operand_forms(row["mnemonic"], row["operands"], row["size"])) for row in intel_block]
    rows = isa_lookup.lookup_many(pairs, uarch, index=index)
    return [dict(text=row["text"], mnemonic=row["mnemonic"].upper(), form=entry.get("form"), **compact_uops(entry))
            for row, entry in zip(intel_block, rows)]


def number(text):
    try:
        value = float(text)
    except ValueError:
        return None
    return int(value) if value.is_integer() and "." not in text else value


def parse_throughput(text):
    """Summary, per-port pressure and bottleneck analysis of an llvm-mca report."""
    out, legend, pressure = {}, {}, {}
    lines = text.splitlines()
    for line in lines:
        key, sep, value = line.partition(":")
        if sep and key.strip() in SUMMARY and number(value.strip()) is not None and SUMMARY[key.strip()] not in out:
            out[SUMMARY[key.strip()]] = number(value.strip())
        match = re.match(r"^\[(\d+)\]\s+-\s+(\S+)\s*$", line)
        if match:
            legend[match.group(1)] = match.group(2)
    for position, line in enumerate(lines):
        if line.startswith("Resource pressure per iteration:") and position + 2 < len(lines):
            header = re.findall(r"\[(\d+)\]", lines[position + 1])
            values = lines[position + 2].split()
            for column, value in zip(header, values):
                if value != "-" and number(value):
                    pressure[legend.get(column, column)] = number(value)
            break
    if out.get("iterations") and out.get("total_cycles") is not None:
        out["cycles_per_iteration"] = round(out["total_cycles"] / out["iterations"], 3)
        if out.get("total_uops") is not None:
            out["uops_per_iteration"] = round(out["total_uops"] / out["iterations"], 3)
    out["resource_pressure"] = pressure
    out["bottleneck"] = parse_bottleneck(lines)
    return out


def parse_bottleneck(lines):
    result = {}
    section = None
    for line in lines:
        if "No resource or data dependency bottlenecks discovered" in line:
            return {"none": True}
        if line.startswith("Critical sequence") or line.startswith("Instruction Info"):
            section = None
            if result:
                break
        match = re.match(r"^\s*(-\s+)?([A-Za-z][\w ]*?):?\s*\[\s*([\d.]+)%\s*\]", line)
        if line.startswith("Cycles with backend pressure increase") and match:
            result["backend_pressure_pct"] = float(match.group(3))
            section = "top"
            continue
        if section is None or not match:
            continue
        name, value = match.group(2).strip(), float(match.group(3))
        if not match.group(1):
            section = name
            result[name.lower().replace(" ", "_") + "_pct"] = value
        elif section == "Resource Pressure":
            result.setdefault("ports_pct", {})[name] = value
        else:
            result[name.lower().replace(" ", "_") + "_pct"] = value
    critical = []
    capture = False
    for line in lines:
        if line.startswith("Critical sequence"):
            capture = True
            continue
        if capture and line.startswith("Instruction Info"):
            break
        if capture and "+---->" in line and "##" in line:
            critical.append(" ".join(line.split("+---->", 1)[1].split()))
    if critical:
        result["critical_sequence"] = critical[:16]
    return result


def parse_timeline(text):
    """Dispatch-to-last-execute span of one iteration from an -iterations=1 -timeline report."""
    lines = text.splitlines()
    column = width = None
    spans = []
    for line in lines:
        if line.startswith("Index") and column is None and line[5:].strip():
            column = len(line) - len(line[5:].lstrip())
            width = len(line.rstrip()) - column
            continue
        match = re.match(r"^\[(\d+),(\d+)\]", line)
        if column is not None and match:
            cells = line[column:column + width]
            dispatch = cells.find("D")
            executed = cells.rfind("E")
            retire = cells.find("R")
            if dispatch >= 0 and executed >= 0:
                spans.append((dispatch, executed, retire))
        elif spans and not line.strip():
            break
    if not spans:
        return {}
    first = min(item[0] for item in spans)
    return {"dispatch_to_last_execute": max(item[1] for item in spans) - first + 1,
            "dispatch_to_last_retire": max(item[2] for item in spans) - first + 1}


def analyze(binary, output, cpu="rocketlake", uarch="RKL", mca=DEFAULT_MCA, objdump=DEFAULT_OBJDUMP,
            index=None, iterations=100, timeout=60):
    """Full per-function analysis; raw llvm-mca reports are written next to mca.json in output."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    result = dict(schema=1, binary=str(binary), tool=dict(llvm_mca=str(mca), objdump=str(objdump), cpu=cpu,
                  iterations=iterations), uarch=uarch, functions={})
    mapping_error = None
    if index is None:
        try:
            index = isa_lookup.load_index()
        except (OSError, ValueError) as error:
            mapping_error = str(error)[:400]
    for symbol, cases in FUNCTIONS.items():
        block = innermost_loop(disassemble(binary, symbol, objdump, timeout=timeout))
        intel = {row["address"]: row for row in innermost_loop(disassemble(binary, symbol, objdump, True, timeout))}
        source = mca_source(block)
        (output / f"{symbol}.s").write_text(source)
        base = [mca, f"-mcpu={cpu}"]
        throughput = run_tool([*base, f"-iterations={iterations}", "-bottleneck-analysis", str(output / f"{symbol}.s")],
                              timeout)
        (output / f"{symbol}.throughput.txt").write_text(throughput)
        timeline = run_tool([*base, "-iterations=1", "-timeline", str(output / f"{symbol}.s")], timeout)
        (output / f"{symbol}.timeline.txt").write_text(timeline)
        entry = dict(cases=list(cases), block=dict(start=hex(block[0]["address"]), end=hex(block[-1]["address"]),
                                                   instructions=len(block)),
                     throughput=parse_throughput(throughput), latency=parse_timeline(timeline))
        single = parse_throughput(timeline)
        entry["latency"]["single_iteration_total_cycles"] = single.get("total_cycles")
        intel_block = [intel[row["address"]] for row in block if row["address"] in intel]
        if index is not None and len(intel_block) == len(block):
            entry["uops_info"] = map_uops(intel_block, index, uarch)
        else:
            entry["uops_info_error"] = mapping_error or "Intel-syntax disassembly does not match the block"
        result["functions"][symbol] = entry
    if index is not None:
        result["uops_info_source"] = index.source()
    (output / "mca.json").write_text(json.dumps(result, indent=1, allow_nan=False) + "\n")
    return result


def port_name(name):
    match = re.fullmatch(r"[A-Z]+Port(\d+)", name)
    return f"p{match.group(1)}" if match else name


def compact(result):
    """Small per-function summary for trial records and agent packets."""
    out = {"cpu": result["tool"]["cpu"], "iterations": result["tool"]["iterations"], "functions": {}}
    for symbol, entry in result["functions"].items():
        tp, lat = entry["throughput"], entry["latency"]
        bottleneck = tp.get("bottleneck", {})
        out["functions"][symbol] = dict(
            cases=entry["cases"], instructions=entry["block"]["instructions"],
            cycles_per_iteration=tp.get("cycles_per_iteration"), block_rthroughput=tp.get("block_rthroughput"),
            ipc=tp.get("ipc"), uops_per_iteration=tp.get("uops_per_iteration"),
            port_pressure={port_name(k): v for k, v in tp.get("resource_pressure", {}).items()},
            bottleneck={key: ({port_name(k): v for k, v in value.items()} if isinstance(value, dict) else value)
                        for key, value in bottleneck.items() if key != "critical_sequence"},
            one_iteration_latency=lat.get("dispatch_to_last_execute"))
    return out


def predict(candidate, incumbent):
    """Model ratio candidate/incumbent per screen case (below 1 means the model predicts faster)."""
    try:
        cases, functions = {}, {}
        for symbol, entry in candidate["functions"].items():
            base = incumbent["functions"][symbol]
            ratio = round(entry["cycles_per_iteration"] / base["cycles_per_iteration"], 4)
            latency = (round(entry["one_iteration_latency"] / base["one_iteration_latency"], 4)
                       if entry.get("one_iteration_latency") and base.get("one_iteration_latency") else None)
            functions[symbol] = dict(cycles_per_iteration_ratio=ratio, one_iteration_latency_ratio=latency)
            for case in entry["cases"]:
                cases[case] = ratio
    except (KeyError, TypeError, ZeroDivisionError) as error:
        return {"error": f"cannot compare analyses: {error}"}
    return dict(basis="llvm-mca cycles/iteration of each measured loop, candidate / incumbent", cases=cases,
                functions=functions)


def kernel(path):
    path = Path(path)
    return path / "kernel.so" if path.is_dir() else path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("candidate", type=Path, help="candidate directory (with kernel.so) or a kernel.so")
    parser.add_argument("--output", type=Path, required=True, help="directory for mca.json and raw reports")
    parser.add_argument("--baseline", type=Path, help="incumbent directory or kernel.so for a predicted ratio")
    parser.add_argument("--cpu", default="rocketlake")
    parser.add_argument("--uarch", default="RKL")
    parser.add_argument("--llvm-mca", default=DEFAULT_MCA)
    parser.add_argument("--objdump", default=DEFAULT_OBJDUMP)
    parser.add_argument("--iterations", type=int, default=100)
    parser.add_argument("--xml", type=Path, default=isa_lookup.DEFAULT_XML)
    parser.add_argument("--json", action="store_true", help="print the full analysis instead of the summary")
    args = parser.parse_args(argv)
    try:
        import run as runner
        index = isa_lookup.load_index(args.xml)
        # Static analysis is CPU work: hold the shared host lock like a compile so timing is undisturbed.
        with runner.host_access(exclusive=False):
            full = analyze(kernel(args.candidate), args.output, args.cpu, args.uarch, args.llvm_mca, args.objdump,
                           index, args.iterations)
            report = dict(candidate=compact(full))
            if args.baseline:
                base = analyze(kernel(args.baseline), args.output / "baseline", args.cpu, args.uarch,
                               args.llvm_mca, args.objdump, index, args.iterations)
                report.update(baseline=compact(base), prediction=predict(report["candidate"], compact(base)))
    except (AnalysisError, OSError, ValueError) as error:
        print(json.dumps({"error": str(error)[:1000]}), file=sys.stderr)
        return 2
    (args.output / "summary.json").write_text(json.dumps(report, indent=1) + "\n")
    print(json.dumps(full if args.json else report, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
