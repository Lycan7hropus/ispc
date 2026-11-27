# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Intrinsics Guide, page search and Agner table lookups on small synthetic fixtures."""

import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import isa_docs


INTRINSICS = """<intrinsics_list version="3.6.9" date="07/12/2024">
<intrinsic name="_mm256_sad_epu8" tech="AVX_ALL">
	<return etype="UI16" type="__m256i" varname="dst" />
	<parameter etype="UI8" type="__m256i" varname="a" />
	<parameter etype="UI8" type="__m256i" varname="b" />
	<description>Compute the absolute differences of packed unsigned 8-bit integers in "a" and "b".</description>
	<operation>
FOR j := 0 to 31
	tmp := ABS(a - b)
ENDFOR
	</operation>
	<instruction form="ymm, ymm, ymm" name="VPSADBW" xed="VPSADBW_YMMqq_YMMqq_YMMqq" />
	<CPUID>AVX2</CPUID>
	<header>immintrin.h</header>
	<category>Arithmetic</category>
</intrinsic>
<intrinsic name="_mm512_sad_epu8" tech="AVX-512">
	<return type="__m512i" varname="dst" />
	<parameter type="__m512i" varname="a" />
	<parameter type="__m512i" varname="b" />
	<description>512-bit variant.</description>
	<operation>dst := 0</operation>
	<instruction form="zmm, zmm, zmm" name="VPSADBW" xed="VPSADBW_ZMMu16_ZMMu8_ZMMu8_AVX512" />
	<CPUID>AVX512BW</CPUID>
	<header>immintrin.h</header>
</intrinsic>
<intrinsic name="_mm256_permute4x64_pd" tech="AVX_ALL">
	<return type="__m256d" varname="dst" />
	<parameter type="__m256d" varname="a" />
	<parameter type="const int" varname="imm8" />
	<description>Shuffle 64-bit elements across lanes.</description>
	<operation>dst := a</operation>
	<instruction form="ymm, ymm, imm8" name="VPERMPD" xed="VPERMPD_YMMqq_YMMqq_IMMb" />
	<CPUID>AVX2</CPUID>
	<header>immintrin.h</header>
</intrinsic>
<intrinsic name="_mm256_setzero_si256" tech="AVX_ALL">
	<return type="__m256i" varname="dst" />
	<parameter type="void" varname="" />
	<description>Return vector of type __m256i with all elements set to zero.</description>
	<instruction form="ymm, ymm, ymm" name="VPXOR" xed="VPXOR_YMMqq_YMMqq_YMMqq" />
	<CPUID>AVX</CPUID>
</intrinsic>
<intrinsic name="_mm256_xor_si256" tech="AVX_ALL">
	<return type="__m256i" varname="dst" />
	<parameter type="__m256i" varname="a" />
	<parameter type="__m256i" varname="b" />
	<description>Compute the bitwise XOR of 256 bits.</description>
	<instruction form="ymm, ymm, ymm" name="VPXOR" xed="VPXOR_YMMqq_YMMqq_YMMqq" />
	<CPUID>AVX2</CPUID>
</intrinsic>
</intrinsics_list>
"""

T = 'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"'


def row(*cells, repeat_last=0):
    out = "".join(f"<table:table-cell><text:p>{cell}</text:p></table:table-cell>" for cell in cells)
    if repeat_last:
        out += f'<table:table-cell table:number-columns-repeated="{repeat_last}"/>'
    return f"<table:table-row>{out}</table:table-row>"


CONTENT = (f'<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" {T}>'
           "<office:body><office:spreadsheet>"
           '<table:table table:name="Skylake">' + row("PSADBW", "v,v,v", "1", "1", "p5", "3", "1") + "</table:table>"
           '<table:table table:name="IceLake">'
           + row("Instruction", "Operands", "uops fused", "uops unfused", "ports", "Latency", "Reciprocal throughput")
           + row("PSADBW", "v,v / v,v,v", "1", "1", "p5", "3", "1", repeat_last=1000000)
           + row("VPSHUFB", "z,z,z", "1", "1", "p5", "1", "1")
           + row("PSHUFB", "x,x / y,y,y", "1", "1", "p15", "1", "0.5")
           + "</table:table></office:spreadsheet></office:body></office:document-content>")


class DocsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)

    def test_intrinsic_forward_and_reverse_lookup(self):
        xml = self.path / "x86-intel.xml"
        xml.write_text(INTRINSICS)
        guide = isa_docs.Intrinsics(xml)
        self.assertTrue(any(item.name.startswith("x86-intel.xml.") for item in self.path.iterdir()))
        record = isa_docs.intrinsic_record(guide.get("_MM256_SAD_EPU8"))
        self.assertEqual(record["instructions"][0]["xed"], "VPSADBW_YMMqq_YMMqq_YMMqq")
        self.assertEqual(record["cpuid"], ["AVX2"])
        self.assertIn("ABS(a - b)", record["operation"])
        self.assertEqual(record["signature"], "__m256i _mm256_sad_epu8(__m256i a, __m256i b)")
        self.assertEqual([row["name"] for row, _ in guide.for_instruction("vpsadbw")],
                         ["_mm256_sad_epu8", "_mm512_sad_epu8"])
        self.assertEqual([row["name"] for row, _ in guide.for_instruction("VPSADBW", "ZMM, ZMM, ZMM")],
                         ["_mm512_sad_epu8"])
        described = isa_docs.describe_instruction(guide, "VPERMPD", "ymm, ymm, i8", 20, 40)
        self.assertEqual(described["intrinsic"], "_mm256_permute4x64_pd")
        self.assertLessEqual(len(described["description"]), 20)
        self.assertIsNone(isa_docs.describe_instruction(guide, "VPANDN"))
        # A folded load (M256) matches the register form; the zeroing idiom ranks after the operation.
        self.assertEqual(isa_docs.describe_instruction(guide, "VPXOR", "ymm, ymm, m256")["intrinsic"], "_mm256_xor_si256")
        self.assertIn("_mm256_sad_epu8", guide.similar("_mm256_sad"))

    def test_hostile_intrinsics_markup_is_rejected(self):
        xml = self.path / "hostile.xml"
        xml.write_text('<!DOCTYPE r [<!ENTITY a "a">]><intrinsics_list>&a;</intrinsics_list>')
        with self.assertRaisesRegex(ValueError, "DTD or entity"):
            isa_docs.Intrinsics(xml)

    def test_page_search_ranks_phrase_hits_and_reports_page_numbers(self):
        pages = ["Introduction\nnothing here\n1-1", "Bypass delay between integer and FP domains.\n3-9",
                 "A bypass\nDELAY occurs. Another bypass delay here.\nVol. 2B 4-120", "bypass only"]
        hits, total = isa_docs.search_pages(pages, "Bypass  delay", limit=2)
        self.assertEqual(total, 2)
        self.assertEqual([hit["page"] for hit in hits], [3, 2])
        self.assertEqual(hits[0]["phrase_hits"], 2)
        self.assertEqual(hits[0]["printed_page"], "Vol. 2B 4-120")
        self.assertEqual(hits[1]["printed_page"], "3-9")
        self.assertLess(len(hits[0]["snippet"]), 300)

    def test_search_builds_page_cache_once_keyed_by_sha(self):
        pdf = self.path / "manual.pdf"
        pdf.write_bytes(b"%PDF-1.4 fixture")
        with patch.dict(isa_docs.PDFS, {"orm": ("ORM", pdf)}), \
                patch.object(isa_docs, "build_pages", return_value={"pages": ["x", "bypass delay"]}) as build:
            first = isa_docs.search("bypass delay", ["orm"], 3)[0]
            second = isa_docs.search("bypass delay", ["orm"], 3)[0]
        build.assert_called_once()
        self.assertTrue(first["index_built_now"])
        self.assertFalse(second["index_built_now"])
        self.assertEqual(second["hits"][0]["page"], 2)
        self.assertEqual(second["sha256"], isa_docs.sha256(pdf))

    def test_missing_pypdf_names_the_venv(self):
        with patch.dict("sys.modules", {"pypdf": None}):
            with self.assertRaisesRegex(RuntimeError, "pypdf"):
                isa_docs.build_pages(self.path / "manual.pdf")

    def test_agner_sheet_choice_and_rows(self):
        ods = self.path / "instruction_tables.ods"
        with zipfile.ZipFile(ods, "w") as archive:
            archive.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet")
            archive.writestr("content.xml", CONTENT)
        tables = isa_docs.AgnerTables(ods)
        self.assertEqual(list(tables.sheets), ["Skylake", "IceLake"])
        self.assertEqual(tables.host_sheet(), "IceLake")
        header, hits = tables.lookup("VPSADBW", "IceLake")
        self.assertEqual(header[0], "Instruction")
        self.assertEqual([hit["row"][:2] for hit in hits], [["PSADBW", "v,v / v,v,v"]])
        self.assertLessEqual(len(hits[0]["row"]), 32)
        _, hits = tables.lookup("VPSHUFB", "IceLake")
        self.assertEqual([hit["row"][0] for hit in hits], ["VPSHUFB", "PSHUFB"])
        output = io.StringIO()
        with patch.object(isa_docs, "ODS", ods), contextlib.redirect_stdout(output):
            self.assertEqual(isa_docs.main(["agner", "VPSADBW"]), 0)
        self.assertIn("sheet: IceLake", output.getvalue())


if __name__ == "__main__":
    unittest.main()
