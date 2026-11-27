"""Unit tests for scripts/check_test_optional_imports.py.

The checker exists because four tests added on 2026-10-10 imported numpy or
ezdxf at module scope. CI installs only the base dependencies, so collection
failed there, and one collection error aborts the whole run: `main` stayed red
for days while every author's machine (numpy installed) stayed green.

The fixtures stand in `fastapi` for the optional package. It is installed both
locally and in CI (a base dependency of the real repo) but is outside the
closure of the fixture's own pyproject, so these tests run the same in both
places. Each fixture asserts that precondition first; without it a test could
pass because the package is simply absent.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

import pytest

from emptyos.sdk.release_filter import rmtree_forgiving

ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = ROOT / "scripts" / "check_test_optional_imports.py"
_spec = importlib.util.spec_from_file_location("check_test_optional_imports", _SCRIPT)
checker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(checker)

OPTIONAL = "fastapi"  # installed everywhere, never in the fixture's CI closure


def _repo(tmp_path: Path, files: dict[str, str], deps: tuple[str, ...] = ("pyyaml",)) -> Path:
    listed = ", ".join(f'"{d}"' for d in deps)
    pyproject = f"[project]\ndependencies = [{listed}]\n"
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    for rel, body in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body), encoding="utf-8")
    assert checker._dists_of().get(OPTIONAL), f"{OPTIONAL} must be installed"
    closure = checker.ci_closure(tmp_path)
    assert OPTIONAL not in closure, f"{OPTIONAL} leaked into the fixture closure"
    return tmp_path


def _modules(tmp_path: Path, body: str) -> list[str]:
    return [f["module"] for f in checker.scan(_repo(tmp_path, {"tests/test_x.py": body}))]


# --- it fires: the 2026-10-10 shapes, and imports that run without looking top-level --

def test_fires_on_bare_import_before_pytest(tmp_path):
    # The exact layout the four founding files had: the optional import first.
    assert _modules(tmp_path, f"import {OPTIONAL} as np\nimport pytest\n") == [OPTIONAL]


def test_fires_on_from_import(tmp_path):
    assert _modules(tmp_path, f"import pytest\nfrom {OPTIONAL} import FastAPI\n") == [OPTIONAL]


def test_fires_on_real_numpy_shape(tmp_path):
    pytest.importorskip("numpy")  # only meaningful where numpy is installed
    assert _modules(tmp_path, "import numpy as np\nimport pytest\n") == ["numpy"]


def test_fires_on_every_name_of_a_multi_import(tmp_path):
    assert _modules(tmp_path, f"import os, {OPTIONAL}\n") == [OPTIONAL]


@pytest.mark.parametrize("body", [
    f"import warnings\nwith warnings.catch_warnings():\n    import {OPTIONAL}\n",
    f"class TestX:\n    import {OPTIONAL}\n",
    f"for _ in [0]:\n    import {OPTIONAL}\n",
    f"try:\n    import {OPTIONAL}\nfinally:\n    pass\n",
    f"try:\n    import {OPTIONAL}\nexcept KeyError:\n    pass\n",
    f"try:\n    import {OPTIONAL}\nexcept* KeyError:\n    pass\n",
    f"try:\n    import os\nexcept ImportError:\n    import {OPTIONAL}\n",
    f"try:\n    import os\nexcept ImportError:\n    pass\nelse:\n    import {OPTIONAL}\n",
    f"try:\n    import os\nexcept ImportError:\n    pass\nfinally:\n    import {OPTIONAL}\n",
    f"for _ in []:\n    pass\nelse:\n    import {OPTIONAL}\n",
], ids=["with", "class-body", "for", "try-finally", "try-wrong-exception", "try-star",
        "in-handler", "try-else", "try-finally-after-guard", "loop-else"])
def test_fires_inside_blocks_that_run_at_import(tmp_path, body):
    assert _modules(tmp_path, body) == [OPTIONAL]


@pytest.mark.parametrize("handler", [
    "except ImportError as e:\n    raise RuntimeError('needs it') from e\n",
    "except ImportError:\n    raise\n",
    "except Exception:\n    print('no')\n    raise\n",
], ids=["raise-from", "bare-raise", "broad-then-raise"])
def test_a_handler_that_re_raises_is_not_a_guard(tmp_path, handler):
    # Collection still aborts: the handler only renames the error.
    assert _modules(tmp_path, f"try:\n    import {OPTIONAL}\n{handler}") == [OPTIONAL]


@pytest.mark.parametrize("body", [
    f'import pytest\nfor _ in []:\n    pytest.importorskip("{OPTIONAL}")\nimport {OPTIONAL}\n',
    f'import pytest\ntry:\n    import os\nexcept ImportError:\n'
    f'    pytest.importorskip("{OPTIONAL}")\nimport {OPTIONAL}\n',
], ids=["in-loop", "in-handler"])
def test_an_importorskip_that_may_not_run_guards_nothing_after(tmp_path, body):
    assert _modules(tmp_path, body) == [OPTIONAL]


def test_a_skip_without_allow_module_level_guards_nothing(tmp_path):
    # pytest refuses a module-scope skip without the flag: a collection error.
    body = (f'import pytest\ntry:\n    import {OPTIONAL}\nexcept ImportError:\n'
            f'    pytest.skip(reason="no", allow_module_level=False)\n'
            f'from {OPTIONAL} import FastAPI\n')
    assert _modules(tmp_path, body) == [OPTIONAL]


def test_guard_for_a_different_name_does_not_silence(tmp_path):
    body = f'import pytest\npytest.importorskip("yaml")\nimport {OPTIONAL}\n'
    assert _modules(tmp_path, body) == [OPTIONAL]


def test_importorskip_after_the_import_does_not_guard_it(tmp_path):
    # Collection has already failed by the time the skip would run.
    body = f'import pytest\nimport {OPTIONAL}\n{OPTIONAL} = pytest.importorskip("{OPTIONAL}")\n'
    assert _modules(tmp_path, body) == [OPTIONAL]


def test_importorskip_on_another_object_is_not_a_guard(tmp_path):
    body = (f'import types\nfoo = types.SimpleNamespace()\n'
            f'foo.importorskip("{OPTIONAL}")\nimport {OPTIONAL}\n')
    assert _modules(tmp_path, body) == [OPTIONAL]


def test_opt_out_covers_only_its_own_line(tmp_path):
    body = (f"import {OPTIONAL}  # check-test-optional-imports: ok\n"
            f"from {OPTIONAL} import FastAPI\n")
    assert [f["line"] for f in checker.scan(_repo(tmp_path, {"tests/test_x.py": body}))] == [2]


def test_opt_out_line_is_counted_as_ast_counts_it(tmp_path):
    # str.splitlines() also breaks on U+2028, which would shift every later line.
    marked = f'X = "a\u2028b"\nimport {OPTIONAL}  # check-test-optional-imports: ok\n'
    assert _modules(tmp_path / "a", marked) == []
    unmarked = f'X = "a\u2028b"  # check-test-optional-imports: ok\nimport {OPTIONAL}\n'
    assert _modules(tmp_path / "b", unmarked) == [OPTIONAL]


def test_reads_a_file_with_a_byte_order_mark(tmp_path):
    # pytest imports a BOM file fine, so the checker must not crash on one.
    assert _modules(tmp_path, f"﻿import {OPTIONAL}\n") == [OPTIONAL]


# --- it is silent: every guard form and every noise class -----------------------------

@pytest.mark.parametrize("body", [
    f'import pytest\n{OPTIONAL} = pytest.importorskip("{OPTIONAL}")\n'
    f'from {OPTIONAL} import FastAPI\n',
    f'import pytest\npytest.importorskip("{OPTIONAL}")\nimport {OPTIONAL}\n',
    f'import pytest\nfa: object = pytest.importorskip("{OPTIONAL}")\nimport {OPTIONAL}\n',
    f'import pytest\npytest.importorskip(modname="{OPTIONAL}")\nimport {OPTIONAL}\n',
    f'from pytest import importorskip\nimportorskip("{OPTIONAL}")\nimport {OPTIONAL}\n',
    f'import pytest\npytest.importorskip("{OPTIONAL}.routing")\nimport {OPTIONAL}\n',
    f'import pytest\ntry:\n    import {OPTIONAL}\nexcept ImportError:\n'
    f'    pytest.skip("no", allow_module_level=True)\n',
    f'try:\n    import {OPTIONAL}\nexcept (ModuleNotFoundError, OSError):\n    {OPTIONAL} = None\n',
    f'import importlib.util\nif importlib.util.find_spec("{OPTIONAL}"):\n'
    f'    import {OPTIONAL}\n',
    f'def test_x():\n    import {OPTIONAL}\n',
    f'import {OPTIONAL}  # check-test-optional-imports: ok runs only under a conftest skip\n',
    f'try:\n    import {OPTIONAL}\nexcept:\n    {OPTIONAL} = None\n',
    f'try:\n    import {OPTIONAL}\nexcept Exception:\n    {OPTIONAL} = None\n',
    f'try:\n    import {OPTIONAL}\nexcept* ImportError:\n    {OPTIONAL} = None\n',
    f'import pytest\ntry:\n    import {OPTIONAL}\nexcept ImportError:\n'
    f'    pytest.skip("no", allow_module_level=True)\nfrom {OPTIONAL} import FastAPI\n',
    f'import importlib.util, pytest\nif importlib.util.find_spec("{OPTIONAL}") is None:\n'
    f'    pytest.skip("no", allow_module_level=True)\nimport {OPTIONAL}\n',
    f'from importlib.util import find_spec\nimport pytest\nif not find_spec("{OPTIONAL}"):\n'
    f'    pytest.skip("no", allow_module_level=True)\nimport {OPTIONAL}\n',
    f'try:\n    import {OPTIONAL}\nexcept ImportError:\n    {OPTIONAL} = None\n'
    f'else:\n    from {OPTIONAL} import FastAPI\n',
], ids=["assigned-importorskip", "bare-importorskip", "annotated-importorskip",
        "modname-keyword", "imported-importorskip", "dotted-importorskip",
        "try-except-ImportError", "try-except-tuple", "if-find-spec", "inside-function",
        "opt-out-marker", "bare-except", "except-Exception", "except-star",
        "skip-in-handler-then-import", "find-spec-is-none-skip", "not-find-spec-skip",
        "else-of-guarded-try"])
def test_silent_on_guarded_import(tmp_path, body):
    assert _modules(tmp_path, body) == []


@pytest.mark.parametrize("body", [
    "from __future__ import annotations\nimport json\nfrom pathlib import Path\n",
    "import helpers\nfrom apps.thing import x\n",   # no installed distribution
    f"from .{OPTIONAL} import thing\n",             # relative: always repo-local
    "import yaml\n",                                # a base dependency (pyyaml)
    "import anyio\n",                               # transitive: CI's httpx requires it
    "import pytest\nimport httpx\n",                # a package CI installs for tests
], ids=["stdlib", "no-distribution", "relative", "base-dep", "transitive-dep", "ci-test-dep"])
def test_silent_on_what_ci_has(tmp_path, body):
    assert _modules(tmp_path, body) == []


def test_stdlib_name_wins_over_an_installed_backport(tmp_path, monkeypatch):
    # audioop: stdlib on CI's 3.12, removed in 3.13, where `audioop-lts` provides it.
    repo = _repo(tmp_path, {"tests/test_x.py": "import json\nimport audioop\n"})
    monkeypatch.setattr(checker, "_dists_of",
                        lambda: {"json": ["json-backport"], "audioop": ["audioop-lts"]})
    assert checker.scan(repo) == []


@pytest.fixture
def git_root():
    # tempfile, not tmp_path: git writes read-only objects (see test_unit_gitpaths.py).
    root = Path(tempfile.mkdtemp(prefix="eos-optional-imports-")).resolve()
    try:
        yield root
    finally:
        rmtree_forgiving(root)


def test_repo_local_means_tracked_by_git(git_root, monkeypatch):
    # Some installed packages ship a stray top-level `tests` or `docs`; the repo's
    # own tracked names must win, or `from tests.helpers import x` is flagged. A
    # name present only on this disk (an untracked `build/`) is absent on CI.
    test_body = ("from tests.helpers import thing\nimport docs\nimport helpers\n"
                 "import rootmod\nimport build\n")
    repo = _repo(git_root, {"tests/test_x.py": test_body, "tests/helpers.py": "thing = 1\n",
                            "docs/README.md": "x\n", "rootmod.py": "\n",
                            "build/lib.py": "\n"})
    for args in (["init", "-q"], ["add", "--", "tests", "docs", "rootmod.py"]):
        subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True)
    monkeypatch.setattr(checker, "_dists_of", lambda: {
        "tests": ["model-index"], "docs": ["scikit-base"], "helpers": ["helpers-dist"],
        "rootmod": ["rootmod-dist"], "build": ["build"]})
    assert [f["module"] for f in checker.scan(repo)] == ["build"]


def test_skips_tests_personal(tmp_path):
    repo = _repo(tmp_path, {"tests/personal/test_x.py": f"import {OPTIONAL}\n"})
    assert checker.scan(repo) == []


# --- the closure is CI's, not this machine's ------------------------------------------

def test_closure_evaluates_markers_for_ci_linux(tmp_path):
    # pytest requires `colorama; sys_platform == "win32"`: installed on Windows,
    # never on CI's Linux runner, so a test importing it would abort there.
    closure = checker.ci_closure(_repo(tmp_path, {}))
    assert "pytest" in closure and "colorama" not in closure


def test_closure_excludes_requirements_behind_an_extra(tmp_path):
    # httpx lists `h2; extra == "http2"`; CI installs plain httpx.
    closure = checker.ci_closure(_repo(tmp_path, {}))
    assert "httpx" in closure and "h2" not in closure


def test_markers_are_judged_for_python_312():
    assert checker._installed_on_ci('exceptiongroup; python_version < "3.11"') is None
    assert checker._installed_on_ci('tomli-w; python_version >= "3.12"') == "tomli-w"


def test_closure_strips_version_specifiers(tmp_path):
    closure = checker.ci_closure(_repo(tmp_path, {}, deps=("pyyaml>=6", "anyio~=4.0")))
    assert {"pyyaml", "anyio"} <= closure


def test_ci_test_packages_match_the_workflows():
    for wf in ("tests.yml", "dogfood.yml"):
        text = (ROOT / ".github" / "workflows" / wf).read_text(encoding="utf-8")
        installs = re.findall(r"pip install (?!-e|--upgrade)([^\n]+)", text)
        assert installs, f"{wf}: no `pip install <pkgs>` line found"
        wanted = set(checker.CI_TEST_PACKAGES)
        assert any(set(line.split()) == wanted for line in installs), (wf, installs)


# --- exit code, and the live tree -----------------------------------------------------

def test_exit_code_is_the_finding_count(tmp_path, monkeypatch, capsys):
    # Three findings, so `return 1` and `return len(findings)` give different answers.
    repo = _repo(tmp_path, {
        "tests/test_a.py": f"import {OPTIONAL}\n",
        "tests/test_b.py": f"from {OPTIONAL} import FastAPI\n",
        "tests/sub/test_c.py": f"import {OPTIONAL}.routing\n",
    })
    monkeypatch.setattr(checker, "REPO", repo)
    monkeypatch.setattr(sys, "argv", ["check_test_optional_imports.py"])
    assert checker.main() == 3
    assert "pytest.importorskip('fastapi')" in capsys.readouterr().out


def test_live_tree_is_clean():
    assert checker.scan() == []


def test_registered_as_a_gate_in_preflight():
    text = (ROOT / "scripts" / "preflight.py").read_text(encoding="utf-8")
    row = next(line for line in text.splitlines() if '"check_test_optional_imports.py"' in line)
    assert '"always"' in row and '"gate": True' in row
