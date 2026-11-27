#!/usr/bin/env python3
# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Look up uops.info measurements (ports, uops, throughput, latency) for x86 instruction forms.

The uops.info XML is untrusted external data. It is only parsed (incrementally, without DTDs or
entities) into a compact gzip JSON index cached next to the XML and keyed by the XML's SHA-256:

    python3 -I isa_lookup.py VPACKUSDW --form "YMM, YMM, YMM" --uarch RKL [--json]
"""

import argparse
import difflib
import gzip
import hashlib
import json
import os
from pathlib import Path
import sys
import xml.etree.ElementTree as ElementTree


DEFAULT_XML = Path(os.environ.get("ISA_UOPS_XML", "/home/zwo7a/isa-data/uops.info/instructions-2026-03.xml"))
SOURCE = "uops.info"
INDEX_VERSION = 1
MEASUREMENT_FIELDS = ("ports", "uops", "TP_unrolled", "TP_loop", "TP_ports", "uops_MITE", "uops_MS",
                      "uops_retire_slots", "div_cycles", "macro_fusible")
SAME_REG_FIELDS = ("ports_same_reg", "uops_same_reg", "TP_unrolled_same_reg", "TP_loop_same_reg")
# GNU/LLVM disassembler spellings -> uops.info (XED iclass) spellings.
ALIASES = {"JE": "JZ", "JNE": "JNZ", "JA": "JNBE", "JAE": "JNB", "JC": "JB", "JNAE": "JB", "JNC": "JNB",
           "JNA": "JBE", "JG": "JNLE", "JGE": "JNL", "JNGE": "JL", "JNG": "JLE", "JPE": "JP", "JPO": "JNP",
           "SETE": "SETZ", "SETNE": "SETNZ", "CMOVE": "CMOVZ", "CMOVNE": "CMOVNZ", "SAL": "SHL"}


def number(text):
    try:
        value = float(text)
    except (TypeError, ValueError):
        return text
    return int(value) if value.is_integer() and "." not in text else value


def file_sha256(path, reject_markup=True):
    """Hash the file; refuse DTD/entity declarations so parsing cannot expand external content."""
    digest = hashlib.sha256()
    tail = b""
    with Path(path).open("rb") as stream:
        while chunk := stream.read(1 << 20):
            digest.update(chunk)
            if reject_markup:
                window = tail + chunk
                if b"<!DOCTYPE" in window or b"<!ENTITY" in window:
                    raise ValueError(f"{path}: DTD or entity declarations are not accepted")
                tail = chunk[-16:]
    return digest.hexdigest()


def index_path(xml, sha):
    return Path(xml).with_name(f"{Path(xml).name}.{sha}.index-v{INDEX_VERSION}.json.gz")


def form_of(string):
    """'VPACKUSDW (YMM, YMM, YMM)' -> ('VPACKUSDW', 'YMM, YMM, YMM')."""
    name, _, rest = string.partition(" (")
    return name.strip(), rest[:-1].strip() if rest.endswith(")") else rest.strip()


def normalize_form(form):
    if form is None:
        return None
    return ", ".join(part.strip().upper() for part in form.strip().strip("()").split(",") if part.strip())


def architecture(element):
    measurement = element.find("measurement")
    if measurement is None:
        doc = element.find("doc")
        return {"doc": {k: number(v) for k, v in doc.attrib.items()}} if doc is not None else None
    record = {key: number(measurement.get(key)) for key in MEASUREMENT_FIELDS if measurement.get(key) is not None}
    same = {key: number(measurement.get(key)) for key in SAME_REG_FIELDS if measurement.get(key) is not None}
    if same:
        record["same_reg"] = same
    latencies = []
    for latency in measurement.findall("latency"):
        row = {}
        for key, value in latency.attrib.items():
            row[key] = value == "1" if key.endswith("_is_upper_bound") else number(value)
        latencies.append(row)
    record["latency"] = latencies
    doc = element.find("doc")
    if doc is not None:
        record["doc"] = {k: number(v) for k, v in doc.attrib.items()}
    return record


def build_index(xml, sha):
    instructions = {}
    count = 0
    stack = []
    for event, element in ElementTree.iterparse(str(xml), events=("start", "end")):
        if event == "start":
            stack.append(element)
            continue
        stack.pop()
        if element.tag != "instruction":
            if element.tag == "extension":
                element.clear()
            continue
        string = element.get("string", "")
        name, form = form_of(string)
        operands = []
        for operand in element.findall("operand"):
            entry = {key: operand.get(key) for key in ("idx", "name", "type", "width", "xtype") if operand.get(key)}
            entry.update({flag: True for flag in ("r", "w", "suppressed", "implicit") if operand.get(flag) == "1"})
            if operand.get("type") == "reg" and operand.text:
                entry["registers"] = operand.text.strip()[:80]
            operands.append(entry)
        archs = {}
        for arch in element.findall("architecture"):
            record = architecture(arch)
            if record is not None:
                archs[arch.get("name")] = record
        row = {"string": string, "name": name, "form": form, "asm": element.get("asm"),
               "iform": element.get("iform"), "extension": element.get("extension"),
               "isa_set": element.get("isa-set"), "url": element.get("url"), "operands": operands, "arch": archs}
        for key in {name.upper(), (element.get("asm") or name).upper()}:
            instructions.setdefault(key, []).append(row)
        count += 1
        element.clear()
    return {"version": INDEX_VERSION, "source": SOURCE, "xml": str(xml), "xml_sha256": sha,
            "instruction_count": count, "instructions": instructions}


class Index:
    def __init__(self, data):
        self.data = data
        self.sha256 = data["xml_sha256"]
        self.instructions = data["instructions"]

    def source(self):
        return {"source": SOURCE, "xml": Path(self.data["xml"]).name, "xml_sha256": self.sha256}

    def forms(self, mnemonic):
        key = mnemonic.strip().upper()
        key = ALIASES.get(key, key)
        return self.instructions.get(key, [])

    def suggestions(self, mnemonic, limit=12):
        key = mnemonic.strip().upper()
        prefix = sorted(name for name in self.instructions if name.startswith(key))
        close = difflib.get_close_matches(key, list(self.instructions), n=limit, cutoff=0.75)
        return list(dict.fromkeys(prefix + close))[:limit]

    def find(self, mnemonic, form=None):
        """Rows whose name/asm is the mnemonic; exact string name first, then by form."""
        key = ALIASES.get(mnemonic.strip().upper(), mnemonic.strip().upper())
        rows = self.forms(key)
        rows = sorted(rows, key=lambda row: (row["name"].upper() != key, row["string"]))
        if form is not None:
            wanted = normalize_form(form)
            rows = [row for row in rows if normalize_form(row["form"]) == wanted]
        return rows


def load_index(xml=DEFAULT_XML, expected_sha=None, rebuild=False):
    """Load the cached index for this XML (building it once). Verifies the SHA-256 if given."""
    xml = Path(xml)
    if expected_sha:
        cached = index_path(xml, expected_sha)
        if cached.is_file() and not rebuild:
            data = read_index(cached)
            if data.get("xml_sha256") == expected_sha and data.get("version") == INDEX_VERSION:
                return Index(data)
    if not xml.is_file():
        raise FileNotFoundError(f"uops.info XML not found: {xml}")
    sha = file_sha256(xml)
    if expected_sha and sha != expected_sha:
        raise ValueError(f"uops.info XML sha256 {sha} differs from expected {expected_sha}")
    sidecar = xml.with_name(xml.name + ".sha256")
    if sidecar.is_file():
        recorded = sidecar.read_text().split()
        if recorded and recorded[0] != sha:
            raise ValueError(f"uops.info XML sha256 {sha} differs from {sidecar.name}")
    cached = index_path(xml, sha)
    if cached.is_file() and not rebuild:
        data = read_index(cached)
        if data.get("xml_sha256") == sha and data.get("version") == INDEX_VERSION:
            return Index(data)
    data = build_index(xml, sha)
    draft = cached.with_name(cached.name + f".tmp{os.getpid()}")
    with gzip.open(draft, "wt", encoding="utf-8") as stream:
        json.dump(data, stream, separators=(",", ":"), allow_nan=False)
    draft.replace(cached)
    return Index(data)


def read_index(path):
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def summarize(row, uarch):
    """Compact per-form record for one microarchitecture."""
    arch = row["arch"].get(uarch)
    names = {operand.get("idx"): operand.get("name") for operand in row["operands"]}
    out = {"string": row["string"], "form": row["form"], "extension": row["extension"], "uarch": uarch}
    if not arch or "ports" not in arch and "uops" not in arch:
        out["measured"] = False
        if arch and "doc" in arch:
            out["doc"] = arch["doc"]
        return out
    out.update(measured=True, ports=arch.get("ports"), uops=arch.get("uops"),
               tp_unrolled=arch.get("TP_unrolled"), tp_loop=arch.get("TP_loop"), tp_ports=arch.get("TP_ports"))
    latency = []
    for item in arch.get("latency", []):
        entry = {"start_op": item.get("start_op"), "target_op": item.get("target_op"),
                 "start": names.get(str(item.get("start_op"))), "target": names.get(str(item.get("target_op")))}
        entry.update({key: value for key, value in item.items() if key not in ("start_op", "target_op")})
        latency.append(entry)
    out["latency"] = latency
    if "same_reg" in arch:
        out["same_reg"] = arch["same_reg"]
    return out


def latency_range(summary):
    """Smallest and largest register->register (or memory) cycle values for a compact table."""
    values = []
    for item in summary.get("latency", []):
        for key in ("cycles", "cycles_mem", "min_cycles", "max_cycles"):
            if isinstance(item.get(key), (int, float)):
                values.append(item[key])
                break
    return [min(values), max(values)] if values else None


def lookup_many(pairs, uarch="RKL", index=None, xml=DEFAULT_XML, expected_sha=None):
    """Look up (mnemonic, form) pairs for one uarch; unmatched pairs list the available forms."""
    index = index or load_index(xml, expected_sha)
    results = []
    for mnemonic, form in pairs:
        forms = form if isinstance(form, (list, tuple)) else [form]
        rows = []
        for option in forms:
            rows = index.find(mnemonic, option)
            if rows:
                break
        entry = {"mnemonic": mnemonic.upper(), "form": normalize_form(forms[0]) if forms[0] else None}
        if rows:
            entry.update(summarize(rows[0], uarch), found=True)
        else:
            entry.update(found=False, available=[row["form"] for row in index.find(mnemonic)][:16])
        results.append(entry)
    return results


def render_text(results):
    lines = []
    for item in results:
        if not item.get("measured"):
            lines.append(f"{item['string']}  [{item['uarch']}] no uops.info measurement")
            continue
        lines.append(f"{item['string']}  [{item['uarch']}] ports {item['ports']}  uops {item['uops']}  "
                     f"TP unrolled {item['tp_unrolled']} loop {item['tp_loop']}")
        for lat in item["latency"]:
            cycles = ", ".join(f"{k}={v}" for k, v in lat.items() if k not in ("start_op", "target_op", "start", "target"))
            lines.append(f"    latency op{lat['start_op']}({lat['start']}) -> op{lat['target_op']}({lat['target']}): {cycles}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mnemonic")
    parser.add_argument("--form", help='operand form, for example "YMM, YMM, YMM" (default: all forms)')
    parser.add_argument("--uarch", default="RKL", help="uops.info architecture name (RKL, ICL, TGL, ADL-P, ZEN4...)")
    parser.add_argument("--xml", type=Path, default=DEFAULT_XML)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--rebuild", action="store_true", help="rebuild the cached index")
    args = parser.parse_args(argv)
    index = load_index(args.xml, rebuild=args.rebuild)
    rows = index.find(args.mnemonic, args.form)
    source = index.source()
    if not rows:
        available = [row["form"] for row in index.find(args.mnemonic)]
        report = {"query": args.mnemonic, "form": args.form, "found": False, "available_forms": available,
                  "similar_mnemonics": [] if available else index.suggestions(args.mnemonic), **source}
        if args.json:
            print(json.dumps(report, indent=1))
        else:
            print(f"no match for {args.mnemonic} {args.form or ''}".rstrip())
            if available:
                print("forms: " + "; ".join(available))
            elif report["similar_mnemonics"]:
                print("similar mnemonics: " + ", ".join(report["similar_mnemonics"]))
        return 1
    results = [summarize(row, args.uarch) for row in rows]
    if args.json:
        print(json.dumps({"query": args.mnemonic, "uarch": args.uarch, "forms": results, **source}, indent=1))
    else:
        print(render_text(results))
        archs = sorted({name for row in rows for name in row["arch"]})
        print(f"source: {SOURCE} {source['xml']} sha256 {source['xml_sha256']}; architectures: {' '.join(archs)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
