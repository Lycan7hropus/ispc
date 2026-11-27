#!/usr/bin/env python3
# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Query local ISA reference documents: Intel Intrinsics Guide data, Intel SDM / Optimization
Reference Manual and Agner Fog's manuals and instruction tables. All inputs are untrusted external
data and are only parsed, never executed.

    python3 -I isa_docs.py intrinsic _mm256_sad_epu8
    python3 -I isa_docs.py intrinsic --instruction VPSADBW [--form "ymm, ymm, ymm"]
    python3 -I isa_docs.py agner VPSADBW [--uarch IceLake] [--list-sheets]
    /home/zwo7a/isa-data/.venv/bin/python -I isa_docs.py search "bypass delay" --source orm [--limit 5]

intrinsic and agner use only the standard library (the .ods is a zip of XML). search reads a
per-page text cache (gzip JSON keyed by the PDF's SHA-256, next to the PDF); building that cache
the first time needs pypdf, available in /home/zwo7a/isa-data/.venv. Once built, search also works
with the system python.
"""

import argparse
import contextlib
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
import xml.etree.ElementTree as ElementTree
import zipfile


DATA = Path(os.environ.get("ISA_DATA", "/home/zwo7a/isa-data"))
INTRINSICS = DATA / "intel" / "intrinsics-guide" / "x86-intel.xml"
ODS = DATA / "agner" / "instruction_tables.ods"
VENV_PYTHON = DATA / ".venv" / "bin" / "python"
PDFS = {
    "sdm": ("Intel SDM (combined volumes)", DATA / "intel" / "getContent-671200.pdf"),
    "orm": ("Intel Optimization Reference Manual Vol. 1 (248966-051US)", DATA / "intel" / "getContent-671488.pdf"),
    "agner-micro": ("Agner Fog, The microarchitecture of Intel, AMD and VIA CPUs", DATA / "agner" / "microarchitecture.pdf"),
    "agner-tables": ("Agner Fog, Instruction tables", DATA / "agner" / "instruction_tables.pdf"),
}
# Rocket Lake uses the Cypress Cove core, a Sunny Cove (Ice Lake) back-port; Agner has an IceLake sheet.
HOST_SHEETS = ("Rocket Lake", "RocketLake", "Cypress Cove", "Tiger Lake", "TigerLake", "Ice Lake", "IceLake")
CACHE_VERSION = 1
TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
MAX_REPEAT = 64


def sha256(path, reject_markup=False):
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


def cached(path, kind, build, reject_markup=False):
    """Load or build a gzip JSON cache named after the input's SHA-256."""
    path = Path(path)
    digest = sha256(path, reject_markup)
    cache = path.with_name(f"{path.name}.{digest}.{kind}-v{CACHE_VERSION}.json.gz")
    if cache.is_file():
        with gzip.open(cache, "rt", encoding="utf-8") as stream:
            data = json.load(stream)
        if data.get("sha256") == digest:
            return data, False
    started = time.monotonic()
    data = build(path)
    data.update(sha256=digest, source=path.name, build_seconds=round(time.monotonic() - started, 2))
    draft = cache.with_name(cache.name + f".tmp{os.getpid()}")
    with gzip.open(draft, "wt", encoding="utf-8") as stream:
        json.dump(data, stream, separators=(",", ":"))
    draft.replace(cache)
    return data, True


# --- Intel Intrinsics Guide ------------------------------------------------------------------

def build_intrinsics(path):
    rows = []
    for _, element in ElementTree.iterparse(str(path), events=("end",)):
        if element.tag != "intrinsic":
            continue
        rows.append(dict(
            name=element.get("name"), tech=element.get("tech"),
            cpuid=[item.text.strip() for item in element.findall("CPUID") if item.text],
            category=[item.text.strip() for item in element.findall("category") if item.text],
            header=(element.findtext("header") or "").strip(),
            signature=signature(element),
            description=" ".join((element.findtext("description") or "").split()),
            operation=(element.findtext("operation") or "").strip("\n").rstrip(),
            instructions=[dict(name=item.get("name"), form=item.get("form"), xed=item.get("xed"))
                          for item in element.findall("instruction")]))
        element.clear()
    return {"intrinsics": rows}


def signature(element):
    ret = element.find("return")
    params = ", ".join(f"{item.get('type')} {item.get('varname')}".strip() for item in element.findall("parameter")
                       if item.get("type") != "void")
    return f"{ret.get('type') if ret is not None else 'void'} {element.get('name')}({params})"


class Intrinsics:
    def __init__(self, path=None):
        data, _ = cached(path or INTRINSICS, "intrinsics", build_intrinsics, reject_markup=True)
        self.source = dict(source="Intel Intrinsics Guide data", file=data["source"], sha256=data["sha256"])
        self.rows = data["intrinsics"]
        self.by_name = {row["name"].lower(): row for row in self.rows}

    def get(self, name):
        return self.by_name.get(name.lower())

    def similar(self, name, limit=10):
        import difflib
        key = name.lower()
        prefix = [row["name"] for row in self.rows if row["name"].lower().startswith(key)]
        return list(dict.fromkeys(prefix + difflib.get_close_matches(key, list(self.by_name), n=limit)))[:limit]

    def for_instruction(self, mnemonic, form=None):
        """Intrinsics that compile to this instruction; register-only AVX/AVX2 forms rank first."""
        key = mnemonic.upper()
        wanted = normal_form(form) if form else None
        hits = []
        for row in self.rows:
            for item in row["instructions"]:
                if (item.get("name") or "").upper() != key:
                    continue
                exact = wanted is not None and normal_form(item.get("form")) == wanted
                if wanted is not None and not exact and not loose_form(item.get("form"), wanted):
                    continue
                masked = "mask" in row["name"] or any(cpu.startswith("AVX512") for cpu in row["cpuid"])
                # Idioms such as _mm256_setzero_si256 (VPXOR with no inputs) rank after real operations.
                idiom = row["signature"].endswith("()")
                hits.append(((not exact, masked, idiom, not row["name"].startswith("_mm256"), row["name"]), row, item))
                break
        return [(row, item) for _, row, item in sorted(hits, key=lambda hit: hit[0])]


def normal_form(form):
    return ", ".join(part.strip().upper() for part in (form or "").split(",") if part.strip())


def loose_form(form, wanted):
    """Same operand count; memory widths, immediates and a folded load (M256 for YMM) are interchangeable."""
    left, right = normal_form(form).split(", "), wanted.split(", ")
    folded = {("YMM", "M256"), ("M256", "YMM"), ("XMM", "M128"), ("M128", "XMM")}
    return len(left) == len(right) and all(
        a == b or (a.startswith("M") and b.startswith("M")) or (a.startswith("IMM") and b.startswith("I"))
        or (a, b) in folded for a, b in zip(left, right))


def short(text, limit):
    text = " ".join((text or "").split()) if limit < 400 else (text or "")
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def intrinsic_record(row, item=None, operation_chars=None):
    record = dict(name=row["name"], signature=row["signature"], cpuid=row["cpuid"], header=row["header"],
                  description=row["description"], instructions=row["instructions"])
    record["operation"] = row["operation"] if operation_chars is None else short(row["operation"], operation_chars)
    if item is not None:
        record["matched_instruction"] = item
    return record


def describe_instruction(intrinsics, mnemonic, form=None, description_chars=240, operation_chars=320):
    """Short intrinsic description/operation for one instruction (used by the runner's packet)."""
    hits = intrinsics.for_instruction(mnemonic, form) or intrinsics.for_instruction(mnemonic)
    if not hits:
        return None
    row, item = hits[0]
    return dict(intrinsic=row["name"], cpuid=row["cpuid"], form=item.get("form"),
                description=short(row["description"], description_chars),
                operation=short(row["operation"], operation_chars),
                other_intrinsics=[hit[0]["name"] for hit in hits[1:4]], source=intrinsics.source["source"])


# --- PDF page text search --------------------------------------------------------------------

PRINTED = re.compile(r"(Vol\.\s*\d[A-D]?\s+\d+-\d+|\b\d{1,2}-\d{1,4}\b)")


def build_pages(path):
    try:
        import pypdf
    except ImportError as error:
        raise RuntimeError(f"building the page cache needs pypdf: run with {VENV_PYTHON} -I") from error
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import run as runner
        # One-time CPU-heavy indexing waits for (and never overlaps) exclusive benchmark timing.
        lock = runner.host_access(exclusive=False)
    except ImportError:
        lock = contextlib.nullcontext()
    with lock:
        reader = pypdf.PdfReader(str(path))
        pages = []
        for page in reader.pages:
            try:
                text = page.extract_text() or ""
            except Exception as error:  # A malformed page must not stop indexing the rest.
                text = f"[text extraction failed: {type(error).__name__}]"
            pages.append(text)
    return {"pages": pages, "pypdf": pypdf.__version__}


def printed_page(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in lines[:2] + lines[-2:]:
        match = PRINTED.search(line)
        if match:
            return match.group(1)
    return None


def snippet(text, position, length, width=110):
    start = max(0, position - width)
    end = min(len(text), position + length + width)
    piece = " ".join(text[start:end].split())
    return ("..." if start else "") + piece + ("..." if end < len(text) else "")


def search_pages(pages, query, limit=5):
    """Rank pages by phrase hits, then by all-term hits; return page numbers and short snippets."""
    phrase = " ".join(query.lower().split())
    terms = [term for term in re.split(r"\W+", phrase) if term]
    scored = []
    for number, text in enumerate(pages, 1):
        flat = " ".join(text.split())
        low = flat.lower()
        hits = low.count(phrase) if phrase else 0
        if not hits and not (terms and all(term in low for term in terms)):
            continue
        position = low.find(phrase) if hits else low.find(terms[0])
        scored.append((-hits, -sum(low.count(term) for term in terms), number,
                       dict(page=number, printed_page=printed_page(text), phrase_hits=hits,
                            snippet=snippet(flat, position, len(phrase) if hits else len(terms[0])))))
    return [item[-1] for item in sorted(scored, key=lambda item: item[:3])[:limit]], len(scored)


def search(query, sources, limit):
    results = []
    for key in sources:
        title, path = PDFS[key]
        if not path.is_file():
            results.append(dict(source=key, title=title, error=f"missing {path}"))
            continue
        started = time.monotonic()
        data, built = cached(path, "pages", build_pages)
        hits, total = search_pages(data["pages"], query, limit)
        results.append(dict(source=key, title=title, file=path.name, sha256=data["sha256"], pages=len(data["pages"]),
                            index_built_now=built, index_build_seconds=data.get("build_seconds"),
                            search_seconds=round(time.monotonic() - started, 2), matching_pages=total, hits=hits))
    return results


# --- Agner Fog instruction tables (.ods) -----------------------------------------------------

def cell_text(cell):
    parts = []
    for paragraph in cell.iter(TEXT + "p"):
        parts.append("".join(paragraph.itertext()))
    return " ".join(" ".join(parts).split())


def build_ods(path):
    sheets = {}
    with zipfile.ZipFile(path) as archive:
        if archive.getinfo("content.xml").file_size > 512 * 1024 * 1024:
            raise ValueError("content.xml is implausibly large")
        with archive.open("content.xml") as stream:
            current = None
            for event, element in ElementTree.iterparse(stream, events=("start", "end")):
                if event == "start":
                    if element.tag == TABLE + "table":
                        current = sheets.setdefault(element.get(TABLE + "name"), [])
                    continue
                if element.tag == TABLE + "table-row" and current is not None:
                    row = []
                    for cell in element:
                        if cell.tag not in (TABLE + "table-cell", TABLE + "covered-table-cell"):
                            continue
                        repeat = min(int(cell.get(TABLE + "number-columns-repeated", "1")), MAX_REPEAT)
                        row.extend([cell_text(cell)] * repeat)
                    while row and not row[-1]:
                        row.pop()
                    if row:
                        current.append(row[:32])
                    element.clear()
                elif element.tag == TABLE + "table":
                    current = None
                    element.clear()
    return {"sheets": sheets}


class AgnerTables:
    def __init__(self, path=None):
        data, _ = cached(path or ODS, "ods", build_ods)
        self.source = dict(source="Agner Fog instruction tables", file=data["source"], sha256=data["sha256"])
        self.sheets = data["sheets"]

    def host_sheet(self):
        names = {name.lower().replace(" ", ""): name for name in self.sheets}
        for wanted in HOST_SHEETS:
            if wanted.lower().replace(" ", "") in names:
                return names[wanted.lower().replace(" ", "")]
        return None

    def lookup(self, mnemonic, sheet):
        rows = self.sheets[sheet]
        key = mnemonic.upper()
        alternatives = {key, key[1:]} if key.startswith("V") and len(key) > 2 else {key}
        header, hits = None, []
        for row in rows:
            if row and row[0].strip().lower() == "instruction":
                header = header or row
                continue
            tokens = set(re.split(r"[^A-Z0-9]+", row[0].upper())) if row else set()
            if tokens & alternatives:
                hits.append(dict(row=row, exact=key in tokens))
        hits.sort(key=lambda hit: not hit["exact"])
        return header, hits


# --- CLI -------------------------------------------------------------------------------------

def print_json(content):
    print(json.dumps(content, indent=1, ensure_ascii=False))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    intrinsic = commands.add_parser("intrinsic", help="intrinsic -> instructions, CPUID, description, operation")
    intrinsic.add_argument("name", nargs="?")
    intrinsic.add_argument("--instruction", help="reverse lookup: instruction mnemonic -> intrinsics")
    intrinsic.add_argument("--form", help='operand form for --instruction, e.g. "ymm, ymm, ymm"')
    intrinsic.add_argument("--limit", type=int, default=20)
    found = commands.add_parser("search", help="search SDM/ORM/Agner PDFs; prints page numbers and snippets")
    found.add_argument("query")
    found.add_argument("--source", choices=(*PDFS, "all"), default="all")
    found.add_argument("--limit", type=int, default=5)
    agner = commands.add_parser("agner", help="Agner Fog instruction-table rows for one mnemonic")
    agner.add_argument("mnemonic", nargs="?")
    agner.add_argument("--uarch", help="sheet name (default: closest to the Rocket Lake host)")
    agner.add_argument("--list-sheets", action="store_true")
    for sub in (intrinsic, found, agner):
        sub.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "intrinsic":
            return intrinsic_command(args)
        if args.command == "search":
            sources = list(PDFS) if args.source == "all" else [args.source]
            results = search(args.query, sources, args.limit)
            if args.json:
                print_json(dict(query=args.query, results=results))
            else:
                for result in results:
                    if "error" in result:
                        print(f"[{result['source']}] {result['error']}")
                        continue
                    built = (f"index built now in {result['index_build_seconds']} s" if result["index_built_now"]
                             else f"cached index (built in {result['index_build_seconds']} s)")
                    print(f"[{result['source']}] {result['title']} ({result['file']}, sha256 {result['sha256'][:16]}..., "
                          f"{result['pages']} pages; {built}): {result['matching_pages']} matching pages")
                    for hit in result["hits"]:
                        label = f" (printed {hit['printed_page']})" if hit["printed_page"] else ""
                        print(f"  p.{hit['page']}{label}: {hit['snippet']}")
            return 0
        return agner_command(args)
    except (OSError, ValueError, RuntimeError, KeyError, zipfile.BadZipFile, ElementTree.ParseError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


def intrinsic_command(args):
    intrinsics = Intrinsics()
    if args.instruction:
        hits = intrinsics.for_instruction(args.instruction, args.form)
        records = [dict(name=row["name"], cpuid=row["cpuid"], form=item.get("form"), xed=item.get("xed"),
                        description=short(row["description"], 200)) for row, item in hits[:args.limit]]
        if args.json:
            print_json(dict(instruction=args.instruction.upper(), form=args.form, total=len(hits), intrinsics=records,
                            **intrinsics.source))
        else:
            for record in records:
                print(f"{record['name']}  [{', '.join(record['cpuid'])}] {record['form']} ({record['xed']})")
                print(f"    {record['description']}")
            print(f"{len(hits)} intrinsics; source: {intrinsics.source['source']} {intrinsics.source['file']} "
                  f"sha256 {intrinsics.source['sha256']}")
        return 0 if hits else 1
    if not args.name:
        raise ValueError("give an intrinsic name or --instruction MNEMONIC")
    row = intrinsics.get(args.name)
    if row is None:
        print(f"no intrinsic {args.name}; similar: {', '.join(intrinsics.similar(args.name))}")
        return 1
    record = intrinsic_record(row)
    if args.json:
        print_json(dict(**record, **intrinsics.source))
    else:
        print(record["signature"])
        print(f"CPUID: {', '.join(record['cpuid'])}   header: {record['header']}")
        for item in record["instructions"]:
            print(f"instruction: {item['name']} {item['form']}   xed: {item['xed']}")
        print(f"description: {record['description']}")
        print("operation:\n" + record["operation"])
        print(f"source: {intrinsics.source['source']} {intrinsics.source['file']} sha256 {intrinsics.source['sha256']}")
    return 0


def agner_command(args):
    tables = AgnerTables()
    chosen = args.uarch or tables.host_sheet()
    if args.list_sheets or not args.mnemonic:
        print_json(dict(sheets=list(tables.sheets), host_default=tables.host_sheet(),
                        reason="Rocket Lake (Cypress Cove) is a back-port of the Ice Lake (Sunny Cove) core"))
        return 0
    if chosen not in tables.sheets:
        raise ValueError(f"unknown sheet {chosen!r}; use --list-sheets")
    header, hits = tables.lookup(args.mnemonic, chosen)
    content = dict(mnemonic=args.mnemonic.upper(), sheet=chosen, sheet_chosen_by=("argument" if args.uarch else
                   "closest to Rocket Lake host (Cypress Cove = Ice Lake/Sunny Cove back-port)"),
                   header=header, rows=[hit["row"] for hit in hits], **tables.source)
    if args.json:
        print_json(content)
    else:
        print(f"sheet: {chosen} ({content['sheet_chosen_by']})")
        if header:
            print(" | ".join(header))
        for hit in hits:
            print(" | ".join(hit["row"]))
        print(f"source: {tables.source['source']} {tables.source['file']} sha256 {tables.source['sha256']}")
    return 0 if hits else 1


if __name__ == "__main__":
    sys.exit(main())
