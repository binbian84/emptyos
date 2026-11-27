#!/usr/bin/env python3
"""Resolve every traceability row's cited test and code symbol against the tree.

`check_engineering_assurance.py` enforces that each stated requirement id has a
row in the package's traceability table. It never opens the row. So a row is
satisfied by *existing*, and the thing it points at — the test that proves the
requirement, the function that implements it — is free to be renamed, split or
deleted with the claim left standing.

That is not hypothetical. After the workbench rewrite the package reported
`111/121 ids traced, 20 UX, 0 error(s)` while **17 of its 20 UX rows cited
tests that no longer existed** and six cited page symbols that no longer
existed. The requirement most visibly lost — every result table is named —
regressed in the same changeset that deleted its test, and the deleted test's
own docstring had predicted it: "a seventh table added without one is exactly
the regression".

This is the missing receipt. CLAUDE.md's rule for the trust loop is that every
obligation names the stage that owns it, the artefact that proves it, *and what
runs that artefact*. Assurance owned the first two. This runs the third.

It then passed for months over rows it never read (measured 2026-10-12): its
row pattern took only a backticked two-segment id, so it read 0 of the 45, 54
and 28 rows of three packages, and its test pattern took only `::test_x`, so it
looked up 1 of trust-loop's 35 cited test and class names — and printed "every
traceability row resolves" throughout (`.claude/rules/audits-casebook.md`). A
row is now any table row whose first cell names a requirement id in the
assurance checker's own pattern (several ids in one cell included), a row that
looks like an id but is not one is reported, and so is an id the assurance
checker traces that no row gave this checker. Every run prints "read N of M
traced ids" (M from the assurance checker's `_traced_ids`, never from this
checker's own row rule) and what it checked per package, so a spelling it
cannot parse shows up as a number and a finding rather than as a clean run.

Citations are read only inside backtick spans, the form every table uses, so a
word in a note is never taken for a test name.

Advisory, not a gate: a row may legitimately point at a helper this resolver
cannot see (a fixture, a page built at runtime), and per `.claude/rules/audits.md`
an ambiguous signal must never gate. Opt a row out at the call site with a
trailing `<!-- traceability: external -->` on the row rather than a central
allowlist.

    python scripts/check_traceability_targets.py [--app calc-fork] [--json]

Exit code is non-zero when any cited target fails to resolve: the number of
findings (capped at 250) in human mode, 1 under `--json` (the agent-cli
envelope owns the signal there).
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
import warnings
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from check_engineering_assurance import REQUIREMENT_RE, _table_rows, _traced_ids
from scanner_lib import emit_json

ROOT = Path(__file__).resolve().parent.parent
OPT_OUT = "traceability: external"
TEST_ROOTS = ("tests", "engines", "apps")

# A row cites implementation as `file::symbol`.
SYMBOL_RE = re.compile(r"([\w./-]+)::(\w+)")
SPAN_RE = re.compile(r"`([^`]+)`")
# A cited test FILE. Checked separately from the names in it because the two
# fail independently: cable-bonding shipped four rows citing
# `test_sys_cable-bonding.py` (hyphen — not an importable module name) whose
# test *functions* all existed under the real underscore file, so a resolver
# keyed on the function name alone reported OK on a path that cannot be run.
TEST_FILE_RE = re.compile(r"[\w./-]+\.(?:py|mjs)\b")
# A test function or class. A file stem (`test_sys_x.py`) and a glob
# (`test_anchor_i52_*`) are not names: the lookahead plus the word boundary
# refuse every prefix of either.
NAME_RE = re.compile(r"\b(test_\w+|Test[A-Z]\w*)\b(?![.*\w])")
# A pytest parameter id or call parentheses: dropped before names are read, so
# an id that looks like a name (`test_x[test_y]`) is not looked up as one, and
# what is left after a file (`xfail(strict)`) is counted for what it is.
DECOR_RE = re.compile(r"\[[^\]`]*\]|\([^)`]*\)")
# A first cell that reads like a requirement id the assurance checker does not
# know (`SPEC-01`): reported, never silently skipped.
LOOSE_ID_RE = re.compile(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)+\b")


@dataclass
class TestModule:
    """What one test file defines. Each name (bare, and `Class::name` for a
    method) maps to one skip flag per definition, so a live method is never
    reported skipped because a retired class elsewhere shares its name."""
    defs: dict[str, list[bool]] = field(default_factory=dict)

    def add(self, name: str, skipped: bool) -> None:
        self.defs.setdefault(name, []).append(skipped)


def _dotted(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return ""


def _local_names(tree: ast.Module) -> dict[str, str]:
    """Local name -> what it stands for: `import pytest as pt` (pt -> pytest),
    `from unittest import skip` (skip -> unittest.skip), and a module-level
    `retired = pytest.mark.skip(...)` (retired -> pytest.mark.skip)."""
    names: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            names.update({a.asname: a.name for a in node.names if a.asname})
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.update({a.asname or a.name: f"{node.module}.{a.name}" for a in node.names})
    for node in tree.body:
        if isinstance(node, ast.Assign) and _is_skip(node.value, names):
            names.update({t.id: "pytest.mark.skip" for t in node.targets if isinstance(t, ast.Name)})
    return names


def _canon(node: ast.expr, names: dict[str, str]) -> str:
    head, _, rest = _dotted(node).partition(".")
    head = names.get(head, head)
    return f"{head}.{rest}" if rest else head


def _is_skip(node: ast.expr, names: dict[str, str]) -> bool:
    """An unconditional skip mark: `pytest.mark.skip`, `unittest.skip`, either
    spelled through an import (`mark.skip`, `pt.mark.skip`, `skip`) or a
    module-level alias, or `xfail(run=False)`, called or not.

    `skipif` is a precondition guard (a missing optional dependency) and a test
    behind one still runs where the dependency exists, so it is not flagged.
    """
    name = _canon(node.func if isinstance(node, ast.Call) else node, names)
    if name in ("pytest.mark.skip", "unittest.skip"):
        return True
    if name == "pytest.mark.xfail" and isinstance(node, ast.Call):
        return any(k.arg == "run" and isinstance(k.value, ast.Constant) and k.value.value is False
                   for k in node.keywords)
    return False


def _marks(value: ast.expr | None) -> list[ast.expr]:
    if value is None:
        return []
    return list(value.elts) if isinstance(value, (ast.List, ast.Tuple)) else [value]


def _pytestmark_skips(body: list[ast.stmt], names: dict[str, str]) -> bool:
    for stmt in body:
        if isinstance(stmt, ast.Assign):
            targets, value = stmt.targets, stmt.value
        elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
            targets, value = [stmt.target], stmt.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets) and any(
                _is_skip(m, names) for m in _marks(value)):
            return True
    return False


def _calls_skip(stmt: ast.stmt, names: dict[str, str], *, module_level: bool) -> bool:
    """`pytest.skip(...)` as a statement — at module level only with
    `allow_module_level=True`, which is what makes it skip the whole file."""
    if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
            and _canon(stmt.value.func, names) == "pytest.skip"):
        return False
    return not module_level or any(
        k.arg == "allow_module_level" and isinstance(k.value, ast.Constant) and k.value.value
        for k in stmt.value.keywords)


def _body_skips(fn: ast.FunctionDef | ast.AsyncFunctionDef, names: dict[str, str]) -> bool:
    """The test's first statement (after a docstring) is `pytest.skip(...)`."""
    body = fn.body[1:] if (fn.body and isinstance(fn.body[0], ast.Expr)
                           and isinstance(fn.body[0].value, ast.Constant)) else fn.body
    return bool(body) and _calls_skip(body[0], names, module_level=False)


def _scan_module(text: str) -> TestModule:
    mod = TestModule()
    try:
        with warnings.catch_warnings():
            # A test file's own stray escapes are its business, not this scan's.
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(text)
    except SyntaxError:
        # Names still resolve (a regex cannot tell skips); never an empty
        # module, which would report every citation of it missing.
        for name in re.findall(r"(?:def|class)\s+((?:test_|Test)\w*)", text):
            mod.add(name, False)
        return mod

    names = _local_names(tree)
    module_skipped = _pytestmark_skips(tree.body, names) or any(
        _calls_skip(s, names, module_level=True) for s in tree.body)

    def walk(body: list[ast.stmt], skipped: bool, cls: str | None) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("test_"):
                    off = skipped or _body_skips(node, names) or any(
                        _is_skip(d, names) for d in node.decorator_list)
                    mod.add(node.name, off)
                    if cls:
                        mod.add(f"{cls}::{node.name}", off)
            elif isinstance(node, ast.ClassDef):
                # pytest collects only `Test*` classes without an `__init__`;
                # a `def test_*` anywhere else never runs.
                if not node.name.startswith("Test") or any(
                        isinstance(n, ast.FunctionDef) and n.name == "__init__" for n in node.body):
                    continue
                inner = skipped or _pytestmark_skips(node.body, names) or any(
                    _is_skip(d, names) for d in node.decorator_list)
                mod.add(node.name, inner)
                walk(node.body, inner, node.name)

    walk(tree.body, module_skipped, None)
    return mod


@lru_cache(maxsize=None)
def _index(root: Path) -> dict[str, dict[str, TestModule]]:
    """Every test module under `root`, keyed by basename then repo-relative path.

    `.mjs` browser tests are files a row may cite; they define no Python names.
    """
    out: dict[str, dict[str, TestModule]] = {}
    for base in TEST_ROOTS:
        top = root / base
        if not top.is_dir():
            continue
        for path in list(top.rglob("test_*.py")) + list(top.rglob("*.test.mjs")):
            rel = path.relative_to(root).as_posix()
            mod = _scan_module(path.read_text(encoding="utf-8", errors="replace")) \
                if path.suffix == ".py" else TestModule()
            out.setdefault(path.name, {})[rel] = mod
    return out


# A package may declare path shorthands for its own citations, as calc-fork
# does at IMPLEMENTATION.md:292 — "`e/` abbreviates `engines/calc_fork/`,
# `t/` abbreviates `e/tests/`". Honour the declaration rather than hardcoding one
# fork's layout, and rather than reinstating the basename fallback this resolver
# deliberately dropped: a basename in another directory cannot be run from the
# citation, but a declared prefix names exactly one directory. Without this, 88
# of 89 findings on that package were the convention rather than a defect.
ABBREV_RE = re.compile(r"`([A-Za-z][\w-]*)/`\s+abbreviates\s+`([^`]+?)/?`")


def _abbreviations(text: str) -> dict[str, str]:
    """Prefix -> directory, as the document declares it, resolved transitively.

    A prefix may be declared in terms of another (`t/` through `e/`). A cycle,
    or a head nothing declares, leaves the prefix out — so a citation through it
    still fails to resolve rather than silently passing.
    """
    raw = dict(ABBREV_RE.findall(text))
    out: dict[str, str] = {}
    for prefix in raw:
        target, seen = raw[prefix], {prefix}
        while True:
            head = target.split("/", 1)[0]
            if head not in raw or head in seen:
                break
            seen.add(head)
            target = raw[head] + target[len(head):]
        if target.split("/", 1)[0] not in raw:
            out[prefix] = target.rstrip("/")
    return out


def _expand(cited: str, abbrev: dict[str, str], root: Path | None = None) -> str:
    """The real repo-relative path a citation names, per the document's own
    shorthand. An undeclared prefix is returned untouched.

    A citation that already resolves as written is left alone, so a declared
    prefix cannot shadow a real directory of the same name — `_modules_for`
    scans a real file the index does not cover, and rewriting a runnable path
    out from under it would report a test that exists as missing.
    """
    if root is not None and (root / cited).is_file():
        return cited
    head, sep, rest = cited.partition("/")
    return f"{abbrev[head]}/{rest}" if sep and rest and head in abbrev else cited


def _modules_for(index: dict[str, dict[str, TestModule]], root: Path, cited: str) -> list[TestModule]:
    """The modules a cited path names. A path with a directory must be the real
    path — a basename match in another directory is a file that cannot be run
    from the citation. A bare filename means any indexed module of that name.
    A real file the index does not cover (`services/…`, `*_test.py`) is scanned
    where it is, so the names cited in it are still looked up."""
    by_path = index.get(Path(cited).name, {})
    if "/" in cited and cited in by_path:
        return [by_path[cited]]
    if "/" not in cited and by_path:
        return list(by_path.values())
    path = root / cited
    if path.suffix == ".py" and path.is_file():
        return [_scan_module(path.read_text(encoding="utf-8", errors="replace"))]
    return []


def _page_file(app_dir: Path, cited: str) -> Path | None:
    """The page file a symbol is cited in; `p/x.js` is the docs' shorthand for
    `pages/x.js`, the route the page is served under."""
    rel = "pages/" + cited[2:] if cited.startswith("p/") else cited
    path = app_dir / rel
    return path if path.is_file() else None


def _resolve(name: str, modules: list[TestModule]) -> str | None:
    """None when `name` has a definition that can run in `modules`, else the
    finding kind."""
    flags = [f for m in modules for f in m.defs.get(name, [])]
    if not flags:
        return "missing-test"
    if all(flags):
        return "skipped-test"
    return None


def _check_tests_cell(tests: str, root: Path, index, everything,
                      abbrev: dict[str, str]) -> tuple[dict[str, list[str]], int, int, int]:
    """Problems found in one row's test cell, and how many names, files and
    other citations it read.

    Spans are read in order. Every span after one naming a Python test file
    belongs to that file (`file.py::…`, then `TestX::test_y` or `test_z`), so
    its names are looked up there, never anywhere in the tree. Names before any
    file are looked up tree-wide. Anything after a file that names no test
    (a conformance case id, a helper) is counted as an other citation, so what
    was not read shows up as a number.
    """
    problems: dict[str, list[str]] = {}
    names = files = other = 0
    current: tuple[str, list[TestModule]] | None = None
    for span in SPAN_RE.findall(tests):
        cited_files = TEST_FILE_RE.findall(span)
        for cited in cited_files:
            files += 1
            # Resolved through the document's own shorthand; the finding keeps the
            # citation as written, so the message matches the row being fixed.
            real = _expand(cited, abbrev, root)
            if not (root / real).is_file() and ("/" in real or Path(real).name not in index):
                problems.setdefault("missing-test-file", []).append(cited)
        py = [f for f in cited_files if f.endswith(".py")]
        if py:
            current = (py[-1], _modules_for(index, root, _expand(py[-1], abbrev, root)))
            chain = span.split(py[-1], 1)[1]
        elif cited_files:
            current = None
            continue
        else:
            chain = span
        if current and not current[1]:
            continue  # the missing file is already the finding
        label, scope = current if current else ("", everything)

        segments = chain.split("::")
        cls = None
        for i, seg in enumerate(segments):
            bare = DECOR_RE.sub("", seg)
            found = NAME_RE.findall(bare)
            if not found:
                if label and bare.strip(" .…,"):
                    other += 1
                cls = None
                continue
            if len(found) == 1 and found[0].startswith("test_") and i < len(segments) - 1:
                # `test_sys_x::test_y`: a module named without its `.py`.
                problems.setdefault("missing-test-file", []).append(found[0])
                break
            for name in found:
                names += 1
                # `Class::test_x` names one definition: the method inside that class.
                key = f"{cls}::{name}" if cls and name.startswith("test_") else name
                kind = _resolve(key, scope)
                if kind:
                    problems.setdefault(kind, []).append(f"{label}::{key}" if label else key)
            cls = found[0] if len(found) == 1 and found[0].startswith("Test") else None
    return problems, names, files, other


def audit_with_coverage(app_dir: Path, root: Path = ROOT) -> tuple[list[dict], dict]:
    """Findings for one package, and how much of its table was actually checked."""
    doc = app_dir / "IMPLEMENTATION.md"
    coverage = {"ids_traced": 0, "ids_read": 0, "id_rows": 0, "rows": 0, "rows_checked": 0,
                "names": 0, "files": 0, "other": 0, "symbols": 0}
    if not doc.is_file():
        return [], coverage
    text = doc.read_text(encoding="utf-8", errors="replace")
    index = _index(root)
    abbrev = _abbreviations(text)
    everything = [m for mods in index.values() for m in mods.values()]
    findings: list[dict] = []
    read: set[str] = set()
    tables = False

    for cells in _table_rows(text):
        if len(cells) < 3:
            continue
        tables = True
        first = cells[0]
        if not LOOSE_ID_RE.search(first):
            continue
        coverage["id_rows"] += 1
        ids = REQUIREMENT_RE.findall(first)
        if not ids:
            findings.append({"id": first.strip("` "), "kind": "unread-row",
                             "detail": "not a requirement kind the assurance checker reads"})
            continue
        rid, impl, tests = " / ".join(ids), cells[1], " | ".join(cells[2:])
        coverage["rows"] += 1
        read.update(ids)
        if OPT_OUT in impl or OPT_OUT in tests:
            continue

        # Only ever ask "does the cited target exist" — never "was a target
        # cited". Engineering requirements trace through conformance case ids
        # rather than pytest names, so demanding a test of every row fired on
        # 17 healthy VAL-* rows on the first run and would have been dismissed
        # as noise. Whether a row cites enough is the assurance checker's call.
        problems, names, files, other = _check_tests_cell(tests, root, index, everything,
                                                          abbrev)
        coverage["other"] += other
        coverage["names"] += names
        coverage["files"] += files
        coverage["rows_checked"] += bool(names or files)
        for kind, items in problems.items():
            findings.append({"id": rid, "kind": kind, "detail": ", ".join(items)})

        # Only page symbols are resolvable here; engine symbols are already
        # covered by the assurance checker's own code join. Both halves of the
        # reference resolve: the file, then the symbol in that file.
        for fname, sym in SYMBOL_RE.findall(impl):
            if not ("pages/" in fname or fname.endswith((".html", ".js"))):
                continue
            coverage["symbols"] += 1
            path = _page_file(app_dir, fname)
            if path is None:
                findings.append({"id": rid, "kind": "missing-symbol",
                                 "detail": f"{fname}::{sym} (no such file)"})
            elif not re.search(rf"\b{re.escape(sym)}\b",
                               path.read_text(encoding="utf-8", errors="replace")):
                findings.append({"id": rid, "kind": "missing-symbol",
                                 "detail": f"{fname}::{sym}"})

    traced = _traced_ids(text)
    coverage["ids_traced"], coverage["ids_read"] = len(traced), len(traced & read)
    for rid in sorted(traced - read):
        findings.append({"id": rid, "kind": "unread-id",
                         "detail": "traced by the assurance checker, but no row's first cell "
                                   "gave it to this one"})
    if tables and not coverage["rows"]:
        findings.append({"id": "-", "kind": "no-rows-read",
                         "detail": "IMPLEMENTATION.md has tables but no row names a requirement id"})
    return findings, coverage


def audit(app_dir: Path, root: Path = ROOT) -> list[dict]:
    return audit_with_coverage(app_dir, root)[0]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--app", default="", help="app id; default = every package carrying an "
                                              "IMPLEMENTATION.md")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    # Keyed on the document rather than manifest [assurance], so a package that
    # writes a traceability table before opting in is still resolved.
    dirs = [p.parent for p in (ROOT / "apps").rglob("*/IMPLEMENTATION.md")
            if not args.app or p.parent.name == args.app]

    results: dict[str, list[dict]] = {}
    coverage: dict[str, dict] = {}
    for d in sorted(dirs):
        found, coverage[d.name] = audit_with_coverage(d, ROOT)
        if found:
            results[d.name] = found
    total = sum(len(v) for v in results.values())
    message = f"{total} finding(s): a cited proof missing, skipped or unread"

    if args.json:
        return emit_json(not total, "unresolved-traceability", message,
                         {"apps": results, "coverage": coverage})

    # Printed on success too: a pass is a statement about what was read.
    for app, c in coverage.items():
        print(f"  {app:<26} read {c['ids_read']:>3} of {c['ids_traced']:>3} traced ids "
              f"({c['rows']} of {c['id_rows']} id rows); {c['rows_checked']} cite a checkable "
              f"test; {c['names']} name(s), {c['files']} file(s), {c['symbols']} page "
              f"symbol(s) checked, {c['other']} other citation(s) not read")
    if not total:
        print(f"OK     every traceability row resolves ({len(dirs)} package(s) checked).")
        return 0
    for app, found in results.items():
        print(f"\n{app}  —  {len(found)} finding(s) in {len({f['id'] for f in found})} row(s)")
        for f in found:
            print(f"  {f['kind']:<17} {f['id']:<16} {f['detail']}")
    print(f"\n{message}. Re-point the row at the test that covers it now, or restore the test.")
    # Capped: a process exit code is taken mod 256, so returning a raw count
    # would report success on exactly the packages that have rotted worst.
    return min(total, 250)


if __name__ == "__main__":
    sys.exit(main())
