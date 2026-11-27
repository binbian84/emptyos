#!/usr/bin/env python
"""Flag tests that import an optional dependency at module scope, unguarded.

CI installs `pip install -e .` plus pytest, pytest-asyncio, pytest-playwright
and httpx, nothing else. A tracked test that does `import numpy` at module
scope therefore raises ModuleNotFoundError during collection there, and one
collection error aborts the WHOLE run: every later CI step is skipped and every
later failure hidden. On the author's machine numpy is installed, so the test
passes and nothing looks wrong. Four tests did exactly this on 2026-10-10
(three numpy, one ezdxf) and kept `main` red for days.

The predicate: an import that runs when the module is imported, whose installed
distribution is outside the closure CI installs. The closure is the
`[project].dependencies` of pyproject.toml plus `CI_TEST_PACKAGES`, expanded
through each package's own requirements, with environment markers evaluated
for CI's runner (Linux, CPython 3.12) so a Windows-only or backport
requirement does not count as installed there. `CI_TEST_PACKAGES` is pinned to
the workflow files by a test.

Silent on, by construction:
  - stdlib modules (CPython 3.12's, including those 3.13 removed), and names
    git tracks at the repo root or in tests/ (checked first, so a stray
    installed package called `tests` cannot claim them);
  - a name already passed to `pytest.importorskip(...)` earlier at module
    scope, or skipped by `if find_spec("x") is None: pytest.skip(...,
    allow_module_level=True)`, or by a handler that does that skip;
  - imports inside a `def`, any `if` (that is how a find_spec guard is
    written, so `if True:` hides an import too), or a `try` whose first
    ImportError handler swallows it rather than re-raising; the try's `else:`
    may use what the try imported;
  - a line carrying `# check-test-optional-imports: ok` (inline opt-out).
`with`, `class`, loop and other `try` bodies run at import and are read; an
importorskip inside a loop or handler may not run, so it guards nothing after.

Known limits, all covered by CI's own collect step:
  - an import reached only through a repo module the test imports
    (test -> scripts/x.py -> numpy) is not followed, nor are
    `importlib.import_module(...)`, `__import__(...)` or `match` bodies;
  - a package not installed on THIS machine has no distribution to judge, so
    it is passed over. The verdict is deterministic per environment: run it
    where the optional packages are installed, as the dev machine is;
  - the closure follows the requirements of the versions installed HERE; a
    newer release on CI that drops a dependency is not seen;
  - marker keys not in `CI_MARKER_ENV` fall back to this host's values (no
    installed requirement used one when this was written).

Exit code = number of findings, capped at 255 so it never wraps to 0
(see `scripts/preflight.py`).

Usage:
    python scripts/check_test_optional_imports.py
    python scripts/check_test_optional_imports.py --json
"""

from __future__ import annotations

import argparse
import ast
import functools
import re
import sys
import tomllib
import warnings
from importlib import metadata
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement

REPO = Path(__file__).resolve().parent.parent
# `python scripts/x.py` puts scripts/ on sys.path, but tests load this module by
# file path, where it is not. Anchor the sibling imports either way.
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(REPO))
from scanner_lib import emit_json  # noqa: E402

from emptyos.gitpaths import tracked_paths  # noqa: E402

# What `.github/workflows/tests.yml` and `dogfood.yml` add on top of `pip install -e .`.
CI_TEST_PACKAGES = ("pytest", "pytest-asyncio", "pytest-playwright", "httpx")

# The runner those workflows use (`ubuntu-latest`, `python-version: "3.12"`).
CI_MARKER_ENV = {
    "sys_platform": "linux", "platform_system": "Linux", "os_name": "posix",
    "platform_machine": "x86_64", "python_version": "3.12",
    "python_full_version": "3.12.0", "implementation_name": "cpython",
    "platform_python_implementation": "CPython", "extra": "",
}

# PEP 594 dead batteries plus lib2to3: stdlib on CI's 3.12, gone from a 3.13 host.
_REMOVED_IN_313 = {
    "aifc", "audioop", "cgi", "cgitb", "chunk", "crypt", "imghdr", "lib2to3",
    "mailcap", "msilib", "nis", "nntplib", "ossaudiodev", "pipes", "sndhdr",
    "spwd", "sunau", "telnetlib", "uu", "xdrlib",
}
STDLIB_312 = frozenset(sys.stdlib_module_names) | _REMOVED_IN_313

OPT_OUT = "check-test-optional-imports: ok"
_IMPORT_ERRORS = {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}
_NOT_RUN_HERE = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _installed_on_ci(req: str) -> str | None:
    """The normalised name `req` installs on CI's runner, or None if its marker excludes it."""
    try:
        parsed = Requirement(req)
    except InvalidRequirement:
        return None
    if parsed.marker is not None and not parsed.marker.evaluate(CI_MARKER_ENV):
        return None
    return _norm(parsed.name)


def ci_closure(repo: Path) -> set[str]:
    """Normalised distribution names CI ends up with: base deps + test deps, transitively."""
    pyproject = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    base = pyproject["project"]["dependencies"]
    closure: set[str] = set()
    todo = [n for r in [*base, *CI_TEST_PACKAGES] if (n := _installed_on_ci(r))]
    while todo:
        name = todo.pop()
        if name in closure:
            continue
        closure.add(name)
        try:
            reqs = metadata.requires(name) or []
        except metadata.PackageNotFoundError:
            continue
        todo.extend(n for r in reqs if (n := _installed_on_ci(r)))
    return closure


@functools.cache
def _dists_of() -> dict[str, list[str]]:
    """Import name -> installed distributions. Walks every installed package, so once."""
    return metadata.packages_distributions()


def repo_local_names(repo: Path) -> set[str]:
    """Top-level names a test imports from the repo itself: tracked dirs and .py
    files at the root (conftest puts it on sys.path) or in tests/ (pytest's
    rootdir insertion). Tracked, not merely present: a gitignored `build/` on
    this machine does not exist on CI. If git cannot answer, nothing is local,
    so the check errs loud rather than silent."""
    found: dict[Path, str] = {}
    for base in (repo, repo / "tests"):
        for p in base.iterdir():
            if p.is_dir():
                found[p] = p.name
            elif p.suffix == ".py":
                found[p] = p.stem
    return {found[p] for p in tracked_paths(found, cwd=repo)}


def _call_name(call: ast.expr) -> str | None:
    """`f` for `f(...)` and for `<module>.f(...)`."""
    if not isinstance(call, ast.Call):
        return None
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return call.func.id if isinstance(call.func, ast.Name) else None


def _first_str_arg(call: ast.Call, keyword: str) -> str | None:
    arg = call.args[0] if call.args else next(
        (k.value for k in call.keywords if k.arg == keyword), None)
    return arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else None


def _importorskip_name(node: ast.stmt) -> str | None:
    """The module a module-scope `pytest.importorskip(...)` / `importorskip(...)` guards."""
    call = node.value if isinstance(node, (ast.Expr, ast.Assign, ast.AnnAssign)) else None
    if not isinstance(call, ast.Call):
        return None
    func = call.func
    named = (isinstance(func, ast.Attribute) and func.attr == "importorskip"
             and isinstance(func.value, ast.Name) and func.value.id == "pytest") \
        or (isinstance(func, ast.Name) and func.id == "importorskip")
    if not named:
        return None
    modname = _first_str_arg(call, "modname")
    return modname.split(".")[0] if modname else None


def _skips_module(body: list[ast.stmt]) -> bool:
    """True when `body` calls `pytest.skip(..., allow_module_level=True)` at its top."""
    return any(
        isinstance(s, ast.Expr) and _call_name(s.value) == "skip"
        and any(k.arg == "allow_module_level" and isinstance(k.value, ast.Constant)
                and k.value.value is True for k in s.value.keywords)
        for s in body)


def _find_spec_absent(test: ast.expr) -> str | None:
    """The module `find_spec("x") is None` / `not find_spec("x")` tests for."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        call = test.operand
    elif (isinstance(test, ast.Compare) and len(test.ops) == 1
          and isinstance(test.ops[0], ast.Is)
          and isinstance(test.comparators[0], ast.Constant)
          and test.comparators[0].value is None):
        call = test.left
    else:
        return None
    if _call_name(call) != "find_spec":
        return None
    name = _first_str_arg(call, "name")
    return name.split(".")[0] if name else None


def _raises(body: list[ast.stmt]) -> bool:
    """A `raise` anywhere in `body` that runs here (not inside a nested def)."""
    stack: list[ast.AST] = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Raise):
            return True
        if not isinstance(node, _NOT_RUN_HERE):
            stack.extend(ast.iter_child_nodes(node))
    return False


def _catches_import_error(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(isinstance(t, ast.Name) and t.id in _IMPORT_ERRORS for t in types)


def _swallowing_handler(node: ast.Try) -> ast.ExceptHandler | None:
    """The handler an ImportError lands in, if it swallows it rather than re-raising."""
    for handler in node.handlers:
        if _catches_import_error(handler):
            return None if _raises(handler.body) else handler
    return None


def _imported_names(body: list[ast.stmt]) -> set[str]:
    names = set()
    for node in body:
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def _executed_imports(body: list[ast.stmt], skipped: set[str]):
    """Yield (node, top-level name) for each import that runs when the module is
    imported and is not behind a guard. `skipped` grows as skips are seen; a
    body that may not run gets a copy, so a skip there guards nothing after it."""
    for node in body:
        if (name := _importorskip_name(node)):
            skipped.add(name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if (top := alias.name.split(".")[0]) not in skipped:
                    yield node, top
        elif isinstance(node, ast.ImportFrom):
            if (node.level == 0 and node.module
                    and (top := node.module.split(".")[0]) not in skipped):
                yield node, top
        elif isinstance(node, (ast.Try, ast.TryStar)):
            guard = _swallowing_handler(node)
            if guard is None:
                yield from _executed_imports(node.body, skipped)
            for handler in node.handlers:
                yield from _executed_imports(handler.body, set(skipped))
            tried = _imported_names(node.body) if guard is not None else set()
            if guard is not None and _skips_module(guard.body):
                skipped |= tried  # past the try, the import succeeded or the module skipped
            yield from _executed_imports(node.orelse, skipped | tried)
            yield from _executed_imports(node.finalbody, skipped)
        elif isinstance(node, ast.If):
            # Never descended: an `if` is how a find_spec guard is written.
            if _skips_module(node.body) and (name := _find_spec_absent(node.test)):
                skipped.add(name)
        elif isinstance(node, (ast.With, ast.AsyncWith, ast.ClassDef)):
            yield from _executed_imports(node.body, skipped)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            yield from _executed_imports(node.body, set(skipped))
            yield from _executed_imports(node.orelse, set(skipped))


def scan(repo: Path | None = None) -> list[dict]:
    repo = repo or REPO
    closure = ci_closure(repo)
    dists_of = _dists_of()
    local = repo_local_names(repo)
    findings = []
    for path in sorted((repo / "tests").rglob("*.py")):
        rel = path.relative_to(repo).as_posix()
        if rel.startswith("tests/personal/"):  # gitignored; CI never collects it
            continue
        text = path.read_text(encoding="utf-8-sig")  # pytest imports a BOM file fine
        with warnings.catch_warnings():  # a test's own invalid escapes are not this check's finding
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(text, filename=rel)
        # ast counts lines on "\n" only; splitlines() also breaks on U+2028 & co.
        lines = text.split("\n")
        for node, name in _executed_imports(tree.body, set()):
            # A stdlib name can be shadowed by an installed backport distribution.
            if name in STDLIB_312 or name in local:
                continue
            dists = dists_of.get(name)
            if not dists or any(_norm(d) in closure for d in dists):
                continue  # not installed here (cannot judge), or something CI installs
            if OPT_OUT in lines[node.lineno - 1]:
                continue
            findings.append({"file": rel, "line": node.lineno, "module": name,
                             "distribution": dists[0]})
    return findings


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true", help="machine-readable envelope")
    args = ap.parse_args()

    findings = scan()
    if args.json:
        return emit_json(not findings, "unguarded_optional_import",
                         f"{len(findings)} test import(s) would abort CI collection",
                         {"findings": findings})

    if not findings:
        print("check_test_optional_imports: OK: no test imports an optional dependency unguarded")
        return 0
    print(f"check_test_optional_imports: {len(findings)} test import(s) "
          "would abort CI collection\n")
    for f in findings:
        mod = f["module"]
        print(f"  {f['file']}:{f['line']}  import {mod}  "
              f"({f['distribution']} is not installed in CI)")
        print(f"    fix: {mod} = pytest.importorskip({mod!r})  "
              "(before any import that needs it)")
    print("\nCI installs only the base dependencies, so this import fails collection there,")
    print("and one collection error aborts the whole test run.")
    return min(len(findings), 255)


if __name__ == "__main__":
    sys.exit(main())
