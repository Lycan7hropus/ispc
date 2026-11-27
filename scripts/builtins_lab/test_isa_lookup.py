# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""uops.info index build, cache and lookup on a small synthetic XML fixture."""

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import isa_lookup


FIXTURE = """<?xml version="1.0" ?>
<root date="2026-03-29">
  <extension name="AVX2">
    <instruction asm="VPACKUSDW" extension="AVX2" iform="VPACKUSDW_YMMqq_YMMqq_YMMqq" isa-set="AVX2" string="VPACKUSDW (YMM, YMM, YMM)">
      <operand idx="1" name="REG0" r="1" type="reg" w="1" width="256">YMM0,YMM1</operand>
      <operand idx="2" name="REG1" r="1" type="reg" width="256">YMM0,YMM1</operand>
      <operand idx="3" name="REG2" r="1" type="reg" width="256">YMM0,YMM1</operand>
      <architecture name="ICL">
        <measurement TP_loop="1.00" TP_ports="1.00" TP_unrolled="1.00" ports="1*p5" uops="1">
          <latency cycles="3" start_op="2" target_op="1"/>
          <latency cycles="3" start_op="3" target_op="1"/>
        </measurement>
      </architecture>
      <architecture name="RKL">
        <IACA TP="1.00" uops="1" ports="1*p5"/>
        <measurement TP_loop="1.00" TP_ports="1.00" TP_unrolled="1.00" ports="1*p5" uops="1">
          <latency cycles="3" start_op="2" target_op="1"/>
          <latency cycles="3" start_op="3" target_op="1"/>
        </measurement>
      </architecture>
    </instruction>
    <instruction asm="VPACKUSDW" extension="AVX2" iform="VPACKUSDW_YMMqq_YMMqq_MEMqq" string="VPACKUSDW (YMM, YMM, M256)">
      <operand idx="1" name="REG0" type="reg" w="1" width="256">YMM0</operand>
      <operand idx="2" name="REG1" type="reg" r="1" width="256">YMM0</operand>
      <operand idx="3" name="MEM0" type="mem" r="1" width="256"/>
      <architecture name="RKL">
        <measurement TP_loop="1.00" TP_unrolled="1.00" ports="1*p23+1*p5" uops="2">
          <latency cycles="3" start_op="2" target_op="1"/>
          <latency cycles_mem="8" cycles_mem_is_upper_bound="1" start_op="3" target_op="1"/>
        </measurement>
      </architecture>
    </instruction>
    <instruction asm="VPERMPD" extension="AVX512" string="VPERMPD_EVEX (YMM, YMM, I8)">
      <operand idx="1" name="REG0" type="reg" w="1"/>
      <operand idx="2" name="REG1" type="reg" r="1"/>
      <operand idx="3" name="IMM0" type="imm" width="8"/>
      <architecture name="RKL"><measurement TP_unrolled="1.00" TP_loop="1.00" ports="1*p5" uops="1">
        <latency cycles="3" start_op="2" target_op="1"/></measurement></architecture>
    </instruction>
    <instruction asm="VPERMPD" extension="AVX2" string="VPERMPD (YMM, YMM, I8)">
      <operand idx="1" name="REG0" type="reg" w="1"/>
      <operand idx="2" name="REG1" type="reg" r="1"/>
      <operand idx="3" name="IMM0" type="imm" width="8"/>
      <architecture name="RKL"><measurement TP_unrolled="1.00" TP_loop="1.00" ports="1*p5" uops="1">
        <latency cycles="3" start_op="2" target_op="1"/></measurement></architecture>
    </instruction>
  </extension>
  <extension name="BASE">
    <instruction asm="JNZ" extension="BASE" string="JNZ (Rel8)">
      <operand idx="1" name="REL0" type="relbr" width="8"/>
      <architecture name="RKL"><measurement TP_unrolled="0.53" TP_loop="3.05" ports="1*p06" uops="1"/></architecture>
    </instruction>
    <instruction asm="ADD" extension="BASE" string="ADD (R64, I32)">
      <operand idx="1" name="REG0" type="reg" r="1" w="1"/>
      <operand idx="2" name="IMM0" type="imm" width="32"/>
      <architecture name="RKL"><measurement TP_unrolled="0.25" TP_loop="0.25" ports="1*p0156" uops="1">
        <latency cycles="1" start_op="1" target_op="1"/></measurement></architecture>
    </instruction>
  </extension>
</root>
"""


class LookupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.xml = Path(self.tmp.name) / "instructions.xml"
        self.xml.write_text(FIXTURE)
        self.sha = isa_lookup.file_sha256(self.xml)

    def test_index_is_cached_by_sha_and_reused(self):
        index = isa_lookup.load_index(self.xml)
        self.assertEqual(index.sha256, self.sha)
        cache = isa_lookup.index_path(self.xml, self.sha)
        self.assertTrue(cache.is_file())
        self.assertIn(self.sha, cache.name)
        self.assertEqual(index.data["instruction_count"], 6)
        with patch.object(isa_lookup, "build_index", side_effect=AssertionError("rebuilt")):
            again = isa_lookup.load_index(self.xml, expected_sha=self.sha)
            self.assertEqual(again.sha256, self.sha)
            again = isa_lookup.load_index(self.xml)
        self.assertEqual(again.data["instructions"].keys(), index.data["instructions"].keys())

    def test_sha_mismatch_and_markup_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "differs from expected"):
            isa_lookup.load_index(self.xml, expected_sha="0" * 64)
        self.xml.with_name(self.xml.name + ".sha256").write_text("f" * 64 + "  instructions.xml\n")
        with self.assertRaisesRegex(ValueError, "differs from"):
            isa_lookup.load_index(self.xml)
        hostile = Path(self.tmp.name) / "hostile.xml"
        hostile.write_text('<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]><root>&a;</root>')
        with self.assertRaisesRegex(ValueError, "DTD or entity"):
            isa_lookup.load_index(hostile)

    def test_lookup_measurements_latency_and_preference(self):
        index = isa_lookup.load_index(self.xml)
        rows = index.find("vpackusdw", "ymm,ymm,ymm")
        self.assertEqual([row["string"] for row in rows], ["VPACKUSDW (YMM, YMM, YMM)"])
        summary = isa_lookup.summarize(rows[0], "RKL")
        self.assertEqual((summary["ports"], summary["uops"], summary["tp_unrolled"], summary["tp_loop"]),
                         ("1*p5", 1, 1.0, 1.0))
        self.assertEqual([(lat["start"], lat["target"], lat["cycles"]) for lat in summary["latency"]],
                         [("REG1", "REG0", 3), ("REG2", "REG0", 3)])
        self.assertFalse(isa_lookup.summarize(rows[0], "ZEN4")["measured"])
        memory = isa_lookup.summarize(index.find("VPACKUSDW", "YMM, YMM, M256")[0], "RKL")
        self.assertEqual(memory["latency"][1]["cycles_mem"], 8)
        self.assertIs(memory["latency"][1]["cycles_mem_is_upper_bound"], True)
        # The VEX form (string name equal to the mnemonic) ranks before the EVEX variant.
        self.assertEqual(index.find("VPERMPD", "YMM, YMM, I8")[0]["string"], "VPERMPD (YMM, YMM, I8)")
        self.assertEqual(index.find("jne", "Rel8")[0]["string"], "JNZ (Rel8)")
        self.assertIn("VPACKUSDW", index.suggestions("VPACKUS"))

    def test_lookup_many_tries_alternative_forms_and_lists_unmatched(self):
        index = isa_lookup.load_index(self.xml)
        found, missing = isa_lookup.lookup_many([("add", ["R64, I8", "R64, I32"]), ("VPACKUSDW", "XMM, XMM, XMM")],
                                                "RKL", index=index)
        self.assertTrue(found["found"])
        self.assertEqual(found["string"], "ADD (R64, I32)")
        self.assertFalse(missing["found"])
        self.assertEqual(missing["available"], ["YMM, YMM, M256", "YMM, YMM, YMM"])

    def test_cli_json_reports_source_and_forms(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = isa_lookup.main(["VPACKUSDW", "--form", "YMM, YMM, YMM", "--xml", str(self.xml), "--json"])
        report = json.loads(output.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(report["source"], "uops.info")
        self.assertEqual(report["xml_sha256"], self.sha)
        self.assertEqual(report["forms"][0]["latency"][0]["cycles"], 3)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = isa_lookup.main(["VPACKUSD", "--xml", str(self.xml)])
        self.assertEqual(code, 1)
        self.assertIn("VPACKUSDW", output.getvalue())


if __name__ == "__main__":
    unittest.main()
