#!/usr/bin/env python3
"""Regression check: the converter must keep producing the same .docx for a corpus of PDFs.

    python3 tools/regress.py --baseline .regress/base     # record what the current code produces
    python3 tools/regress.py --check .regress/base        # compare the current code against it

The corpus is every line of tests/corpus.txt (PDF paths, ~ allowed, # comments) plus any PDF in
tests/corpus/. For each PDF the SHA-256 of every zip part is stored, except docProps/core.xml
(it carries the creation time). A conversion error is recorded too, so it has to stay the same error.

The paragraph text of every document is stored as well. When a change is *meant* to alter the
output, `--check DIR --report` shows for each changed file how the paragraphs and words moved,
so the changes can be reviewed instead of only counted.
"""
import argparse
import collections
import concurrent.futures
import difflib
import hashlib
import html
import io
import json
import os
import re
import sys
import time
import traceback
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_PARTS = {"docProps/core.xml"}
_PARA = re.compile(r"<w:p[ >].*?</w:p>", re.S)
_TEXT = re.compile(r"<w:t(?: [^>]*)?>([^<]*)</w:t>|<w:(tab)/>|<w:(br)[ /]")


def _convert_fn():
    """The package once it exists (src/p2d), the flat modules before that."""
    if (ROOT / "src" / "p2d").is_dir():
        sys.path.insert(0, str(ROOT / "src"))
        from p2d.converter import convert_bytes
        return convert_bytes
    sys.path.insert(0, str(ROOT))
    from convert import convert  # noqa: E402  (pre-package layout)

    def convert_bytes(data):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            src, dst = os.path.join(d, "in.pdf"), os.path.join(d, "out.docx")
            Path(src).write_bytes(data)
            convert(src, dst)
            return Path(dst).read_bytes()
    return convert_bytes


def corpus():
    paths = []
    lst = ROOT / "tests" / "corpus.txt"
    if lst.is_file():
        for line in lst.read_text().splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                paths.append(Path(line).expanduser())
    d = ROOT / "tests" / "corpus"
    if d.is_dir():
        paths += sorted(d.glob("**/*.pdf"))
    seen, out = set(), []
    for p in paths:
        key = str(p.resolve())
        if key not in seen and p.is_file():
            seen.add(key)
            out.append(p)
    return out


def paragraphs(document_xml):
    """word/document.xml -> text of each paragraph (tabs as \\t, line breaks as \\n)."""
    out = []
    for p in _PARA.findall(document_xml):
        t = "".join(html.unescape(m.group(1)) if m.group(1) is not None else "\t" if m.group(2) else "\n"
                    for m in _TEXT.finditer(p))
        if t.strip():
            out.append(t)
    return out


def run_one(path):
    convert_bytes = _convert_fn()
    t = time.perf_counter()
    try:
        docx = convert_bytes(Path(path).read_bytes())
    except Exception as e:  # recorded: the same input must keep failing the same way
        return {"error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc(limit=-3),
                "seconds": time.perf_counter() - t}
    secs = time.perf_counter() - t
    z = zipfile.ZipFile(io.BytesIO(docx))
    parts = {n: hashlib.sha256(z.read(n)).hexdigest() for n in z.namelist() if n not in SKIP_PARTS}
    return {"parts": parts, "order": z.namelist(), "seconds": secs,
            "paras": paragraphs(z.read("word/document.xml").decode("utf-8"))}


def run_all(files, jobs):
    results = {}
    with concurrent.futures.ProcessPoolExecutor(max_workers=jobs) as ex:
        futs = {ex.submit(run_one, str(p)): str(p) for p in files}
        for i, f in enumerate(concurrent.futures.as_completed(futs), 1):
            results[futs[f]] = f.result()
            if i % 25 == 0 or i == len(files):
                print(f"\r  {i}/{len(files)}", end="", file=sys.stderr, flush=True)
    print(file=sys.stderr)
    return results


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--baseline", metavar="DIR", help="record results into DIR")
    g.add_argument("--check", metavar="DIR", help="compare against the results in DIR")
    ap.add_argument("--report", action="store_true", help="with --check: show how each changed document's text moved")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count())
    a = ap.parse_args()

    files = corpus()
    if not files:
        sys.exit("empty corpus: list PDFs in tests/corpus.txt or put them in tests/corpus/")
    results = run_all(files, a.jobs)
    total = sum(r["seconds"] for r in results.values())

    if a.baseline:
        out = Path(a.baseline)
        out.mkdir(parents=True, exist_ok=True)
        (out / "results.json").write_text(json.dumps(results, indent=1, sort_keys=True))
        errs = sum("error" in r for r in results.values())
        print(f"baseline: {len(results)} PDFs ({errs} errors), {total:.1f}s of conversion -> {out}")
        return 0

    base = json.loads((Path(a.check) / "results.json").read_text())
    bad, changes = 0, []
    for path in sorted(set(base) | set(results)):
        b, r = base.get(path), results.get(path)
        if b is None or r is None:
            print(f"SKIP {path}: only in {'baseline' if r is None else 'this run'}")
            continue
        if "error" in b or "error" in r:
            if b.get("error") != r.get("error"):
                bad += 1
                print(f"DIFF {path}\n  error was: {b.get('error')}\n  error now: {r.get('error')}")
                if "trace" in r:
                    print("  " + r["trace"].replace("\n", "\n  "))
            continue
        changed = sorted(n for n in set(b["parts"]) | set(r["parts"]) if b["parts"].get(n) != r["parts"].get(n))
        if changed or b["order"] != r["order"]:
            bad += 1
            print(f"DIFF {path}: {', '.join(changed) or 'part order'}")
            if "paras" in b:
                changes.append((path, b["paras"], r["paras"]))
    if a.report:
        report(changes)
    btotal = sum(base[p]["seconds"] for p in results if p in base)
    print(f"{len(results)} PDFs, {bad} differ; conversion {total:.1f}s (baseline {btotal:.1f}s)")
    return 1 if bad else 0


def report(changes):
    """Per changed document: paragraph count, whether the words are the same, sample changed paragraphs.
    "same words" means the same characters apart from whitespace, in any order (added spaces/tabs,
    split, merged or reordered paragraphs); "WORDS DIFFER" means text was lost or gained."""
    rows = []
    for path, old, new in changes:
        same = collections.Counter("".join("".join(old).split())) == collections.Counter("".join("".join(new).split()))
        sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
        samples = [(old[i1:i2], new[j1:j2]) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal"]
        rows.append((not same, len(samples), path, len(old), len(new), samples))
    rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
    print(f"\n==== report: {len(rows)} changed documents, {sum(r[0] for r in rows)} with different words")
    for lost, n, path, lo, ln, samples in rows:
        print(f"\n{'WORDS DIFFER' if lost else 'same words'}  {path}\n  paragraphs {lo} -> {ln}, {n} changed spans")
        for o, w in samples[:3]:
            for t in o[:3]:
                print(f"  - {t[:150]!r}")
            for t in w[:3]:
                print(f"  + {t[:150]!r}")


if __name__ == "__main__":
    sys.exit(main())
