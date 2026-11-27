# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""llvm-objdump block extraction and llvm-mca report parsing on recorded fixture output."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import mca


# llvm-objdump-20 -d --x86-asm-syntax=intel --disassemble-symbols=lab_popcnt (abridged seed kernel).
OBJDUMP = """
kernel.so:	file format elf64-x86-64

Disassembly of section .text:

0000000000001100 <lab_popcnt>:
    1100: 4d 85 c0                     	test	r8, r8
    1103: 0f 84 b3 00 00 00            	je	0x11bc <lab_popcnt+0xbc>
    110b: c4 e2 7d 78 05 4c 0f 00 00   	vpbroadcastb	ymm0, byte ptr [rip + 0xf4c] # 0x2060 <__gmon_start__+0x2060>
    1114: c4 e2 7d 5a 0d 53 0f 00 00   	vbroadcasti128	ymm1, xmmword ptr [rip + 0xf53] # ymm1 = mem[0,1,0,1]
                                                                        # 0x2070 <__gmon_start__+0x2070>
    1130: 48 ff c0                     	inc	rax
    1133: 4c 39 c0                     	cmp	rax, r8
    1136: 0f 84 80 00 00 00            	je	0x11bc <lab_popcnt+0xbc>
    113c: 48 85 c9                     	test	rcx, rcx
    113f: 74 ef                        	je	0x1130 <lab_popcnt+0x30>
    1144: 49 89 ca                     	mov	r10, rcx
    1150: c4 a1 7e 6f 24 4f            	vmovdqu	ymm4, ymmword ptr [rdi + 2*r9]
    1156: c5 cd 71 d4 04               	vpsrlw	ymm6, ymm4, 0x4
    115b: c4 e2 75 00 e4               	vpshufb	ymm4, ymm1, ymm4
    1160: c5 d5 f6 ee                  	vpsadbw	ymm5, ymm5, ymm6
    1164: c4 e3 fd 01 e4 d8            	vpermpd	ymm4, ymm4, 0xd8        # ymm4 = ymm4[0,2,1,3]
    116a: c4 a1 7e 7f 24 0a            	vmovdqu	ymmword ptr [rdx + r9], ymm4
    1170: 49 83 c1 20                  	add	r9, 0x20
    1174: 49 ff ca                     	dec	r10
    1177: 75 d7                        	jne	0x1150 <lab_popcnt+0x50>
    1179: eb b5                        	jmp	0x1130 <lab_popcnt+0x30>
    117b: c5 f8 77                     	vzeroupper
    117e: c3                           	ret
"""

THROUGHPUT = """Iterations:        100
Instructions:      2200
Total Cycles:      550
Total uOps:        2400

Dispatch Width:    6
uOps Per Cycle:    4.36
IPC:               4.00
Block RThroughput: 4.0


Cycles with backend pressure increase [ 70.18% ]
Throughput Bottlenecks:
  Resource Pressure       [ 68.91% ]
  - ICXPort0  [ 68.73% ]
  - ICXPort5  [ 68.91% ]
  Data Dependencies:      [ 18.36% ]
  - Register Dependencies [ 18.36% ]
  - Memory Dependencies   [ 0.00% ]

Critical sequence based on the simulation:

              Instruction                                 Dependency Information
 +----< 16.   vpcmpeqd	(%rsi,%r9), %ymm3, %ymm5
 |
 +----> 5.    vpand	%ymm0, %ymm6, %ymm6               ## REGISTER dependency:  %ymm6
 |      13.   vpsadbw	%ymm6, %ymm5, %ymm5


Instruction Info:
[1]: #uOps

Resources:
[0]   - ICXDivider
[1]   - ICXFPDivider
[2]   - ICXPort0
[3]   - ICXPort5


Resource pressure per iteration:
[0]    [1]    [2]    [3]
 -      -     5.34   5.34

Resource pressure by instruction:
[0]    [1]    [2]    [3]    Instructions:
 -      -     1.00    -     vpsrlw	$4, %ymm4, %ymm6
"""

TIMELINE = """Iterations:        1
Instructions:      4
Total Cycles:      12
Total uOps:        4

Timeline view:
                    01
Index     0123456789012

[0,0]     DeeeeeeeER .  vmovdqu	(%rdi,%r9,2), %ymm4
[0,1]     D=======eER.  vpsrlw	$4, %ymm4, %ymm6
[0,2]     .D======eeeER vpsadbw	%ymm6, %ymm4, %ymm4
[0,3]     .DeE--------R decq	%r10


Average Wait times (based on the timeline view):
"""


class McaTests(unittest.TestCase):
    def rows(self):
        with patch.object(mca, "run_tool", return_value=OBJDUMP):
            return mca.disassemble(Path("kernel.so"), "lab_popcnt", intel=True)

    def test_innermost_single_block_loop_is_selected(self):
        rows = self.rows()
        self.assertEqual(rows[2]["text"], "vpbroadcastb ymm0, byte ptr [rip + 0xf4c]")
        block = mca.innermost_loop(rows)
        # The shorter backward branch at 0x113f spans an exit branch, so it is not the measured loop.
        self.assertEqual((block[0]["address"], block[-1]["address"]), (0x1150, 0x1177))
        source = mca.mca_source(block)
        self.assertTrue(source.startswith(".Lblock:\n"))
        self.assertIn("\tjne\t.Lblock\n", source)
        with self.assertRaisesRegex(mca.AnalysisError, "loop"):
            mca.innermost_loop(rows[:3])

    def test_operand_forms_follow_uops_info_spelling(self):
        forms = {row["mnemonic"]: mca.operand_forms(row["mnemonic"], row["operands"], row["size"])
                 for row in mca.innermost_loop(self.rows())}
        self.assertEqual(forms["vpsrlw"][0], "YMM, YMM, I8")
        self.assertEqual(forms["vpshufb"], ["YMM, YMM, YMM"])
        self.assertEqual(forms["jne"], ["Rel8"])
        self.assertEqual(forms["add"][:2], ["R64, I8", "R64, I32"])
        self.assertEqual(forms["dec"], ["R64"])
        self.assertEqual(mca.operand_forms("vmovdqu", "ymmword ptr [rdx + r9], ymm4", 6), ["M256, YMM"])
        self.assertEqual(mca.operand_forms("vpbroadcastb", "ymm0, byte ptr [rip + 0xf4c]", 9), ["YMM, M8"])
        self.assertEqual(mca.operand_forms("vextracti128", "xmm4, ymm4, 0x1", 6)[0], "XMM, YMM, I8")

    def test_throughput_summary_pressure_and_bottleneck(self):
        result = mca.parse_throughput(THROUGHPUT)
        self.assertEqual(result["cycles_per_iteration"], 5.5)
        self.assertEqual(result["uops_per_iteration"], 24.0)
        self.assertEqual(result["block_rthroughput"], 4.0)
        self.assertEqual(result["ipc"], 4.0)
        self.assertEqual(result["dispatch_width"], 6)
        self.assertEqual(result["resource_pressure"], {"ICXPort0": 5.34, "ICXPort5": 5.34})
        bottleneck = result["bottleneck"]
        self.assertEqual(bottleneck["backend_pressure_pct"], 70.18)
        self.assertEqual(bottleneck["resource_pressure_pct"], 68.91)
        self.assertEqual(bottleneck["ports_pct"], {"ICXPort0": 68.73, "ICXPort5": 68.91})
        self.assertEqual(bottleneck["register_dependencies_pct"], 18.36)
        self.assertEqual(bottleneck["memory_dependencies_pct"], 0.0)
        self.assertEqual(bottleneck["critical_sequence"],
                         ["5. vpand %ymm0, %ymm6, %ymm6 ## REGISTER dependency: %ymm6"])
        self.assertEqual(mca.parse_bottleneck(["No resource or data dependency bottlenecks discovered."]),
                         {"none": True})

    def test_timeline_latency(self):
        self.assertEqual(mca.parse_timeline(TIMELINE), {"dispatch_to_last_execute": 12, "dispatch_to_last_retire": 13})
        self.assertEqual(mca.parse_throughput(TIMELINE)["total_cycles"], 12)

    def summary(self, scale):
        functions = {}
        for symbol, cases in mca.FUNCTIONS.items():
            functions[symbol] = dict(cases=list(cases), block=dict(instructions=20),
                                     throughput=dict(cycles_per_iteration=5.0 * scale, resource_pressure={"ICXPort5": 5.0},
                                                     bottleneck={"ports_pct": {"ICXPort5": 60.0}}),
                                     latency=dict(dispatch_to_last_execute=20 * scale))
        return dict(tool=dict(cpu="rocketlake", iterations=100), functions=functions)

    def test_compact_and_prediction(self):
        incumbent, candidate = mca.compact(self.summary(1)), mca.compact(self.summary(1.1))
        entry = candidate["functions"]["lab_popcnt"]
        self.assertEqual(entry["port_pressure"], {"p5": 5.0})
        self.assertEqual(entry["bottleneck"], {"ports_pct": {"p5": 60.0}})
        prediction = mca.predict(candidate, incumbent)
        self.assertAlmostEqual(prediction["cases"]["all_on"], 1.1)
        self.assertAlmostEqual(prediction["cases"]["chain_even"], 1.1)
        self.assertEqual(set(prediction["cases"]), {case for cases in mca.FUNCTIONS.values() for case in cases})
        self.assertIn("error", mca.predict(candidate, {"functions": {}}))

    def test_tool_failure_is_an_analysis_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(mca.AnalysisError):
                mca.analyze(Path(tmp) / "missing.so", Path(tmp) / "out", objdump="/nonexistent/llvm-objdump",
                            index=object())


if __name__ == "__main__":
    unittest.main()
