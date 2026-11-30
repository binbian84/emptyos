"""The version is one number, and the release path refuses a second one.

v0.9.0, v0.9.1 and v0.9.2 bumped `release.toml` only and left `pyproject.toml`
at 0.8.1. Two gaps let that ship: the release skill's bump step named one file,
and `check_version_sync.py` ran only as a preflight row, which the release
script never runs. These pin both closed: `scripts/bump_version.py` writes both
files, refuses malformed or lower versions and never leaves the two disagreeing,
and `release-public.py` stops before its slow scans when the files or its tag
argument disagree with `release.toml`.

Daemon-free and kernel-free — loads the scripts by path against a scratch repo.
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from check_common import load_by_path  # noqa: E402

bv = load_by_path("bump_version_under_test", "scripts/bump_version.py")
rp = load_by_path("relpub_version_under_test", "scripts/release-public.py")

RELEASE = '[release]\nversion = "0.9.2"\n\n[tiers.core]\napps = ["a"]\n'
# A foreign `version` key sits on BOTH sides of [project], so a bump that takes
# the first `version =` line in the file, or the last, hits the wrong one.
PYPROJECT = (
    '[tool.before]\nversion = "1.2.3"\n\n'
    '[project]\nname = "x"\nversion = "{v}"\n\n'
    '[tool.other]\nversion = "9.9.9"  # not ours\n'
)


def _repo(tmp_path: Path, pyproject_version: str = "0.8.1", eol: str = "\n") -> Path:
    (tmp_path / "release.toml").write_bytes(RELEASE.replace("\n", eol).encode())
    (tmp_path / "pyproject.toml").write_bytes(
        PYPROJECT.format(v=pyproject_version).replace("\n", eol).encode()
    )
    return tmp_path


@pytest.fixture(autouse=True)
def _never_the_live_tree(tmp_path_factory, monkeypatch):
    """Point the scripts' default roots at a decoy, for every test.

    A bump that ignores its `repo` argument (a mutation did exactly this) would
    otherwise rewrite the real release.toml and pyproject.toml.
    """
    decoy = _repo(tmp_path_factory.mktemp("decoy"))
    monkeypatch.setattr(bv, "REPO", decoy)
    monkeypatch.setattr(rp, "ROOT", decoy)


def _set_release(root: Path, version: str) -> None:
    p = root / "release.toml"
    p.write_text(p.read_text(encoding="utf-8").replace('"0.9.2"', f'"{version}"'), encoding="utf-8")


def _flaky_replace(monkeypatch, fail_on):
    """Make ``os.replace`` in bump_version raise for the calls ``fail_on`` picks."""
    real = bv.os.replace
    calls: list[str] = []

    def replace(src, dst):
        name = Path(dst).name
        calls.append(name)
        if fail_on(name, calls):
            raise PermissionError(13, "locked", str(dst))
        return real(src, dst)

    monkeypatch.setattr(bv.os, "replace", replace)
    return calls


def _versions(root: Path) -> tuple[str, str, str, str]:
    with open(root / "release.toml", "rb") as f:
        rel = tomllib.load(f)["release"]["version"]
    with open(root / "pyproject.toml", "rb") as f:
        py = tomllib.load(f)
    tool = py["tool"]
    return rel, py["project"]["version"], tool["before"]["version"], tool["other"]["version"]


class TestBumpWritesBothFiles:
    def test_bump_sets_both_and_leaves_other_tables(self, tmp_path):
        root = _repo(tmp_path)
        bv.bump("0.9.3", root)
        assert _versions(root) == ("0.9.3", "0.9.3", "1.2.3", "9.9.9")

    def test_same_version_repairs_a_drifted_pyproject(self, tmp_path):
        root = _repo(tmp_path)
        bv.bump("0.9.2", root)
        assert _versions(root)[:2] == ("0.9.2", "0.9.2")

    def test_line_endings_and_other_bytes_survive(self, tmp_path):
        root = _repo(tmp_path, eol="\r\n")
        before = (root / "pyproject.toml").read_bytes()
        bv.bump("0.9.3", root)
        after = (root / "pyproject.toml").read_bytes()
        assert after == before.replace(b'"0.8.1"', b'"0.9.3"')

    def test_lower_version_is_refused_and_nothing_written(self, tmp_path):
        root = _repo(tmp_path)
        with pytest.raises(ValueError, match="lower"):
            bv.bump("0.9.1", root)
        assert _versions(root)[:2] == ("0.9.2", "0.8.1")

    def test_missing_line_in_second_file_leaves_first_untouched(self, tmp_path):
        root = _repo(tmp_path)
        (root / "pyproject.toml").write_text('[project]\nname = "x"\n', encoding="utf-8")
        with pytest.raises(ValueError, match="pyproject.toml"):
            bv.bump("0.9.3", root)
        assert (root / "release.toml").read_text(encoding="utf-8") == RELEASE

    @pytest.mark.parametrize(
        "bad",
        # the last three are suffixes PEP 440 (and so hatchling) rejects or reads
        # as POST-releases, which an "every suffix is a prerelease" rule misorders
        [
            "nine",
            "0.9.3.1",
            "0.9.3+foo",
            "0.9.3 rc",
            "0.9",
            "0.9.3-hotfix",
            "0.9.3-post1",
            "0.9.3-1",
        ],
    )
    def test_malformed_version_is_refused(self, tmp_path, bad):
        root = _repo(tmp_path)
        with pytest.raises(ValueError, match="must look like"):
            bv.bump(bad, root)
        assert _versions(root)[:2] == ("0.9.2", "0.8.1")

    def test_order_is_numeric_not_textual(self, tmp_path):
        """ "0.10.0" < "0.9.2" as text; the next minor bump must still go through."""
        root = _repo(tmp_path)
        bv.bump("0.10.0", root)
        assert _versions(root)[:2] == ("0.10.0", "0.10.0")

    def test_prerelease_of_the_current_release_is_lower(self, tmp_path):
        root = _repo(tmp_path)
        with pytest.raises(ValueError, match="lower"):
            bv.bump("0.9.2-rc1", root)
        bv.bump("0.9.3-rc1", root)  # a prerelease of the NEXT one is fine
        assert _versions(root)[0] == "0.9.3-rc1"

    @pytest.mark.parametrize(
        ("lower", "higher"),
        [
            ("0.9.3-dev1", "0.9.3-a1"),
            ("0.9.3-alpha1", "0.9.3-b1"),
            ("0.9.3-beta2", "0.9.3-rc1"),
            ("0.9.3-rc2", "0.9.3-rc10"),
            ("0.9.3-rc10", "0.9.3"),
        ],
    )
    def test_prereleases_order_among_themselves(self, tmp_path, lower, higher):
        root = _repo(tmp_path)
        _set_release(root, higher)
        with pytest.raises(ValueError, match="lower"):
            bv.bump(lower, root)
        _set_release(root, lower)
        bv.bump(higher, root)
        assert _versions(root)[:2] == (higher, higher)

    def test_table_without_version_is_refused_not_the_next_table(self, tmp_path):
        """[project] with no version, then [tool.other] with one: refuse, write nothing."""
        root = _repo(tmp_path)
        text = '[project]\nname = "x"\n\n[tool.other]\nversion = "9.9.9"\n'
        (root / "pyproject.toml").write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match="no `version"):
            bv.bump("0.9.3", root)
        assert (root / "pyproject.toml").read_text(encoding="utf-8") == text
        assert bv.release_version(root) == "0.9.2"

    def test_version_lookalike_in_a_string_is_refused_unwritten(self, tmp_path):
        """A `version = "..."` line inside a multi-line string is not the key."""
        root = _repo(tmp_path)
        text = (
            '[project]\nname = "x"\ndescription = """\nversion = "0.0.1"\n"""\nversion = "0.8.1"\n'
        )
        (root / "pyproject.toml").write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match=r"not \[project\]\.version"):
            bv.bump("0.9.3", root)
        assert (root / "pyproject.toml").read_text(encoding="utf-8") == text
        assert bv.release_version(root) == "0.9.2"

    def test_header_with_comment_still_matches(self, tmp_path):
        root = _repo(tmp_path)
        p = root / "release.toml"
        p.write_text(
            p.read_text(encoding="utf-8").replace("[release]", "[release]  # src"), encoding="utf-8"
        )
        bv.bump("0.9.3", root)
        assert _versions(root)[:2] == ("0.9.3", "0.9.3")

    def test_failed_second_write_restores_the_first(self, tmp_path, monkeypatch):
        """pyproject.toml locked: it keeps its bytes (never emptied) and release.toml goes back."""
        root = _repo(tmp_path)
        before = {n: (root / n).read_bytes() for n in ("release.toml", "pyproject.toml")}
        _flaky_replace(monkeypatch, lambda name, calls: name == "pyproject.toml")
        with pytest.raises(OSError, match="restored: release.toml"):
            bv.bump("0.9.3", root)
        monkeypatch.undo()
        assert {n: (root / n).read_bytes() for n in before} == before
        assert sorted(p.name for p in root.iterdir()) == ["pyproject.toml", "release.toml"]

    def test_failed_rollback_says_the_files_disagree(self, tmp_path, monkeypatch):
        root = _repo(tmp_path)
        calls = _flaky_replace(
            monkeypatch,
            lambda name, calls: name == "pyproject.toml" or calls.count("release.toml") == 2,
        )
        with pytest.raises(OSError, match="DISAGREE"):
            bv.bump("0.9.3", root)
        assert calls == ["release.toml", "pyproject.toml", "release.toml"]

    def test_cli_rejects_a_flag_and_a_bad_version(self, tmp_path):
        root = _repo(tmp_path)
        assert bv.main(["--help"], root) == 1
        assert bv.main(["nine"], root) == 1
        assert bv.main(["v0.9.3"], root) == 0  # a leading v is dropped
        assert _versions(root)[:2] == ("0.9.3", "0.9.3")


class TestReleaseRefusesDrift:
    """Executes the release script's gate, not a grep for it."""

    def test_gate_stops_on_drift(self, tmp_path, monkeypatch):
        monkeypatch.setattr(rp, "ROOT", _repo(tmp_path, "0.8.1"))
        with pytest.raises(SystemExit):
            rp.verify_version_sync("v0.9.2")

    def test_gate_stops_on_a_tag_the_files_do_not_carry(self, tmp_path, monkeypatch):
        """Both files agree at 0.9.2 but the bump was forgotten: v0.9.3 must not ship."""
        monkeypatch.setattr(rp, "ROOT", _repo(tmp_path, "0.9.2"))
        with pytest.raises(SystemExit):
            rp.verify_version_sync("v0.9.3")

    def test_gate_passes_when_in_step(self, tmp_path, monkeypatch):
        monkeypatch.setattr(rp, "ROOT", _repo(tmp_path, "0.9.2"))
        rp.verify_version_sync("v0.9.2")  # no SystemExit

    @pytest.mark.parametrize(("pyproject", "tag"), [("0.8.1", "v0.9.2"), ("0.9.2", "v0.9.3")])
    def test_main_runs_the_gate_before_any_scan(self, tmp_path, monkeypatch, pyproject, tag):
        """Deleting the call in main(), or not passing it the tag, must turn this red."""
        monkeypatch.setattr(rp, "ROOT", _repo(tmp_path, pyproject))
        monkeypatch.setattr(rp, "verify_clean_tree", lambda: None)

        def scans_reached(*_a, **_k):
            raise AssertionError("release reached run_scans with versions out of step")

        monkeypatch.setattr(rp, "run_scans", scans_reached)
        monkeypatch.setattr(sys, "argv", ["release-public.py", tag, "--dry-run"])
        with pytest.raises(SystemExit) as exc:
            rp.main()
        assert exc.value.code != 0
