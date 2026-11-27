# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Render an AVX2 int64 POPCNT graph as a scoped patch for the compiled-caller evaluator."""

import argparse
from difflib import unified_diff
import json
from pathlib import Path
import re
import subprocess
import sys

import popcnt_candidates as graphs
import run as runner


TARGET = "builtins/target-avx2-i32x8.ll"
BUILTIN = "__popcnt_int64_varying"
GRAPH = "__popcnt_int64_avx2_graph"
MASK_DECLARATION = "declare i1 @__is_compile_time_constant_mask("
CLANG_SIGNATURE = re.compile(
    r"^define [^\n]*<4 x i64> @lab_popcnt_graph\("
    r"<4 x i64> [^%\n]*%v0, <4 x i64> [^%\n]*%v1\)[^\n]* \{\n(.*?)^\}",
    re.MULTILINE | re.DOTALL,
)
INTRINSIC = re.compile(r"^declare [^@\n]+@(llvm\.[-\w.]+)\([^\n]*\)(?: #\d+)?$", re.MULTILINE)


def clang_source(program):
    source = graphs.render(program, graphs.FRAME.read_text()).split(graphs.FRAME_START, 1)[0]
    return source.replace("static inline __m256i popcnt8(", 'extern "C" __m256i lab_popcnt_graph(', 1)


def wrapper():
    lines = [
        f"define <8 x i32> @{BUILTIN}(<8 x i64> %v, <8 x i32> %mask) nounwind readnone alwaysinline {{",
        "  %active = icmp ne <8 x i32> %mask, zeroinitializer",
        "  %known = call i1 @__is_compile_time_constant_mask(<8 x i32> %mask) nounwind willreturn memory(none)",
        "  %bits = bitcast <8 x i1> %active to i8",
        "  %partial = icmp ne i8 %bits, -1",
        "  %use_scalar = and i1 %known, %partial",
    ]
    prior = "poison"
    for lane in range(8):
        lines.extend([
            f"  %x{lane} = extractelement <8 x i64> %v, i32 {lane}",
            f"  %pc{lane} = call i64 @llvm.ctpop.i64(i64 %x{lane})",
            f"  %n{lane} = trunc i64 %pc{lane} to i32",
            f"  %scalar{lane} = insertelement <8 x i32> {prior}, i32 %n{lane}, i32 {lane}",
        ])
        prior = f"%scalar{lane}"
    for name, start in (("lo", 0), ("hi", 4)):
        indices = ", ".join(f"i32 {i}" for i in range(start, start + 4))
        lines.append(f"  %{name} = shufflevector <8 x i64> %v, <8 x i64> poison, <4 x i32> <{indices}>")
    lines.extend([
        f"  %packed = call <4 x i64> @{GRAPH}(<4 x i64> %lo, <4 x i64> %hi)",
        "  %vector = bitcast <4 x i64> %packed to <8 x i32>",
        f"  %result = select i1 %use_scalar, <8 x i32> {prior}, <8 x i32> %vector",
        "  %masked = select <8 x i1> %active, <8 x i32> %result, <8 x i32> zeroinitializer",
        "  ret <8 x i32> %masked",
        "}",
    ])
    return "\n".join(lines)


def insert_builtin(stock, ir):
    if f"@{BUILTIN}(" in stock or f"@{GRAPH}(" in stock or MASK_DECLARATION not in stock:
        raise ValueError("stock target no longer has the expected AVX2 builtin structure")
    signature = CLANG_SIGNATURE.search(ir)
    if not signature:
        raise ValueError("clang did not emit the expected two-input vector function")
    body = re.sub(r" #\d+\b", "", signature[1].rstrip())
    calls = set(re.findall(r"@([-\w.]+)", body))
    declarations = {match[1]: re.sub(r" #\d+$", "", match[0])
                    for match in INTRINSIC.finditer(ir)}
    if not calls <= declarations.keys() or "!" in body or " ptr " in body:
        raise ValueError("clang emitted an unsupported call, metadata, or pointer in the graph")
    declarations["llvm.ctpop.i64"] = "declare i64 @llvm.ctpop.i64(i64) nounwind readnone"
    needed = [decl for name, decl in declarations.items()
              if name in calls | {"llvm.ctpop.i64"} and f"@{name}(" not in stock]
    additions = [
        ";; POPCNT graph emitted from the lab's validated operation vocabulary.",
        *needed,
        "",
        f"define internal <4 x i64> @{GRAPH}(<4 x i64> %v0, <4 x i64> %v1) nounwind readnone alwaysinline {{",
        body,
        "}",
        "",
        wrapper(),
    ]
    return stock + ("" if stock.endswith("\n") else "\n") + "\n" + "\n".join(additions) + "\n"


def prepare(program, policy, output):
    output = output.resolve()
    repo = Path(policy["repo"]).resolve()
    revision = policy["baseline_revision"]
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("expected a full evaluator baseline revision")
    if output.is_relative_to(repo):
        raise ValueError("use an artifact directory outside the evaluator checkout")
    stock = subprocess.check_output(["git", "-C", str(repo), "show", f"{revision}:{TARGET}"],
                                    text=True, timeout=30)
    cpp = clang_source(program)
    output.mkdir(parents=True, exist_ok=False)
    source, ir = output / "graph.cpp", output / "graph.ll"
    source.write_text(cpp)
    (output / "program.json").write_text(json.dumps(program, indent=2) + "\n")
    clang = Path(policy["llvm"]) / "clang++"
    with runner.host_access(exclusive=False):
        runner.execute([str(clang), "-O2", "-mavx2", "-fno-discard-value-names", "-S", "-emit-llvm",
                        str(source), "-o", str(ir)], output / "clang.log", 60)
    candidate = insert_builtin(stock, ir.read_text())
    patch = output / "candidate.patch"
    patch.write_text("".join(unified_diff(stock.splitlines(keepends=True), candidate.splitlines(keepends=True),
                                          f"a/{TARGET}", f"b/{TARGET}")))
    request = output / "request.json"
    request.write_text(json.dumps({
        "hypothesis": f"Render the POPCNT T0 graph {runner.sha256(output / 'program.json')} as an ISPC builtin",
        "patch": str(patch),
    }, indent=2) + "\n")
    return request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program", type=Path)
    parser.add_argument("--policy", required=True, type=Path, help="the compiled-caller evaluator policy")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(prepare(json.loads(args.program.read_text()), json.loads(args.policy.read_text()), args.output))
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as error:
        print(f"POPCNT patch generation failed: {error}; see {args.output}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
