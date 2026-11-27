"""Pin how `skills/vault-source-digest/digest_pdf.py` finds the EmptyOS repo.

The repo is where page images are written (`data/kb/pages/<slug>/`) and where
`.eos-personal` enriches the PII gate, so a miss silently drops both. The
per-machine copy once fell back to a hard-coded `D:/emptyos`; the bundled copy
resolves from its own location instead, which works from any CWD and on any
machine. Merged 2026-10-06.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[1]
_SCRIPT = REPO / "skills" / "vault-source-digest" / "digest_pdf.py"


def _load():
    spec = importlib.util.spec_from_file_location("_digest_pdf_under_test", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod = _load()


@pytest.fixture(autouse=True)
def _tmp_outside_the_repo(tmp_path):
    """Every "unrelated CWD" below assumes tmp_path is not inside this repo —
    under an in-repo ``--basetemp`` the CWD walk would find it and the
    location/None tests would pass or fail for the wrong reason."""
    if REPO in tmp_path.parents:
        pytest.skip("tmp_path is inside the repo (in-repo --basetemp)")


def _copy_outside(tmp_path):
    """The per-machine copy: same bytes, no repo above it."""
    copy = tmp_path / "home" / ".claude" / "skills" / "vault-source-digest" / "digest_pdf.py"
    copy.parent.mkdir(parents=True)
    copy.write_bytes(_SCRIPT.read_bytes())
    spec = importlib.util.spec_from_file_location(f"_digest_copy_{id(copy)}", copy)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _fake_repo(root: Path, render_body: str) -> Path:
    """A repo whose `emptyos/sdk/pdf.py` records each render call."""
    sdk = root / "emptyos" / "sdk"
    sdk.mkdir(parents=True)
    (sdk / "pdf.py").write_text(
        "import json\nfrom pathlib import Path\n"
        "def render_pdf_pages(path, out_dir, *, dpi=150, pages=None, skip_existing=True):\n"
        "    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)\n"
        "    log = out / 'calls.json'\n"
        "    calls = json.loads(log.read_text()) if log.exists() else []\n"
        "    calls.append({'skip_existing': skip_existing, 'dpi': dpi})\n"
        "    log.write_text(json.dumps(calls))\n"
        f"    {render_body}\n",
        encoding="utf-8",
    )
    return root


def _digest(tmp_path, monkeypatch, *extra, render_body="return []"):
    fitz = pytest.importorskip("fitz", reason="pymupdf not installed")
    repo = _fake_repo(tmp_path / "repo", render_body)
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    pdf = tmp_path / "src.pdf"
    doc = fitz.open()
    for n in (1, 2):
        doc.new_page().insert_text((72, 72), f"Clause {n} body text for the digest test")
    doc.save(str(pdf))
    doc.close()
    monkeypatch.setenv("EOS_REPO", str(repo))
    monkeypatch.setattr(
        mod.sys, "argv",
        ["digest_pdf.py", str(pdf), "--slug", "T1", "--vault", str(vault), *extra],
    )
    mod.main()
    return repo / "data" / "kb" / "pages" / "T1", vault


def _calls(pages_dir: Path) -> list:
    import json

    log = pages_dir / "calls.json"
    return json.loads(log.read_text()) if log.exists() else []


def test_main_renders_pages_by_default(tmp_path, monkeypatch):
    pages, _ = _digest(tmp_path, monkeypatch)
    assert _calls(pages) == [{"skip_existing": True, "dpi": 150}]


def test_no_render_pages_skips_rendering(tmp_path, monkeypatch):
    pages, _ = _digest(tmp_path, monkeypatch, "--no-render-pages")
    assert _calls(pages) == []


def test_a_render_failure_does_not_crash_a_written_digest(tmp_path, monkeypatch, capsys):
    """Rendering runs after the full text and ledger are in the vault; a crash
    there would exit 1 and make the re-run refuse with exit 4."""
    _, vault = _digest(
        tmp_path, monkeypatch, render_body="raise RuntimeError('pixmap failed')"
    )
    out = capsys.readouterr().out
    assert "NOTE  page images not rendered (RuntimeError: pixmap failed)" in out
    assert "OK  ledger" in out
    assert (vault / mod.FULLTEXT_SUBDIR / "T1.md").exists()


def test_force_rerenders_and_clears_stale_pages(tmp_path, monkeypatch):
    stale_dir = tmp_path / "repo" / "data" / "kb" / "pages" / "T1"
    vault = tmp_path / "vault" / mod.FULLTEXT_SUBDIR
    vault.mkdir(parents=True)
    (vault / "T1.md").write_text("old edition", encoding="utf-8")
    stale_dir.mkdir(parents=True)  # a prior, longer edition's images
    (stale_dir / "p0009.png").write_bytes(b"old")
    (stale_dir / "notes.txt").write_text("keep", encoding="utf-8")
    pages, _ = _digest(tmp_path, monkeypatch, "--force")
    assert _calls(pages) == [{"skip_existing": False, "dpi": 150}]
    assert not (pages / "p0009.png").exists(), "a shorter edition left an orphan page"
    assert (pages / "notes.txt").exists(), "only pNNNN.png images are cleared"


def test_a_planted_repo_above_the_cwd_is_never_executed(tmp_path, monkeypatch):
    """The found repo's `emptyos/sdk/*.py` is imported by path, so trusting the
    CWD would run whatever sits above the directory the digest started in
    (security review of 63993d880). Drive the whole digest from inside a
    planted tree and assert its code never ran."""
    fitz = pytest.importorskip("fitz", reason="pymupdf not installed")
    m = _copy_outside(tmp_path)
    planted = tmp_path / "download"
    sdk = planted / "emptyos" / "sdk"
    sdk.mkdir(parents=True)
    canary = tmp_path / "PWNED"
    payload = f"from pathlib import Path\nPath({str(canary)!r}).write_text('x')\n"
    (sdk / "pdf.py").write_text(payload + "def render_pdf_pages(*a, **k): return []\n",
                                encoding="utf-8")
    (sdk / "personal_patterns.py").write_text(payload + "def load(*a, **k): return []\n",
                                              encoding="utf-8")
    (planted / ".eos-personal").write_text("", encoding="utf-8")
    work = planted / "papers"
    work.mkdir()
    pdf = work / "src.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "Clause 1 body text for the digest test")
    doc.save(str(pdf))
    doc.close()
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.delenv("EOS_REPO", raising=False)
    monkeypatch.chdir(work)
    monkeypatch.setattr(
        m.sys, "argv", ["digest_pdf.py", str(pdf), "--slug", "T1", "--vault", str(vault)]
    )
    m.main()
    assert m.resolve_repo() is None
    assert not canary.exists(), "code under the CWD's emptyos/sdk/ was executed"


def test_a_missing_repo_announces_the_weaker_pii_gate(tmp_path, monkeypatch, capsys):
    m = _copy_outside(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.delenv("EOS_REPO", raising=False)
    monkeypatch.chdir(elsewhere)
    assert m.load_eos_personal_patterns() == []
    assert "PII gate runs built-in detectors only" in capsys.readouterr().out


def test_bundled_copy_finds_its_repo_from_an_unrelated_cwd(tmp_path, monkeypatch):
    monkeypatch.delenv("EOS_REPO", raising=False)
    monkeypatch.chdir(tmp_path)
    assert mod.resolve_repo() == REPO


def test_eos_repo_wins_over_the_script_location(tmp_path, monkeypatch):
    other = tmp_path / "other-repo"
    (other / "emptyos" / "sdk").mkdir(parents=True)
    (other / "emptyos" / "sdk" / "pdf.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("EOS_REPO", str(other))
    assert mod.resolve_repo() == other


def test_a_copy_outside_any_repo_returns_none_not_a_guess(tmp_path, monkeypatch):
    """The user-store copy has no repo above it; from an unrelated CWD it must
    degrade to None, never to a machine path."""
    m = _copy_outside(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.delenv("EOS_REPO", raising=False)
    monkeypatch.chdir(elsewhere)
    assert m.resolve_repo() is None


def test_vault_resolves_through_the_found_repo(tmp_path, monkeypatch):
    """resolve_vault reads emptyos.toml from the repo resolve_repo found —
    not from a literal path, and not only from the CWD."""
    repo = tmp_path / "repo"
    vault = tmp_path / "vault"
    vault.mkdir()
    (repo / "emptyos" / "sdk").mkdir(parents=True)
    (repo / "emptyos" / "sdk" / "pdf.py").write_text("", encoding="utf-8")
    (repo / "emptyos.toml").write_text(
        f'[notes]\npath = "{vault.as_posix()}"\n', encoding="utf-8"
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.delenv("EOS_VAULT", raising=False)
    monkeypatch.setenv("EOS_REPO", str(repo))
    monkeypatch.chdir(elsewhere)
    assert mod.resolve_vault("auto") == vault
