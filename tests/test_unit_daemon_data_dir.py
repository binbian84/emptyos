"""helpers.data_dir_for_vault / is_sandbox_member_vault — which daemon a test is
talking to.

A test that writes app data beside an HTTP call must write where THAT daemon
reads; a sandbox-pool member keeps its own config, vault and data dir. And a
test that would destroy the user's data must run only on a member, decided by
a positive check.
"""

from pathlib import Path

from helpers import data_dir_for_vault, is_sandbox_member_vault


def _config(path: Path, vault, data_dir: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    v = vault.as_posix() if isinstance(vault, Path) else vault
    text = f'[notes]\npath = "{v}"\n'
    if data_dir is not None:
        text += f'\n[os]\ndata_dir = "{data_dir}"\n'
    path.write_text(text, encoding="utf-8")


def _member(tmp_path: Path, port: int = 9002) -> Path:
    member = tmp_path / f"sandbox-{port}"
    (member / "vault").mkdir(parents=True)
    _config(member / "emptyos.toml", member / "vault", (member / "data").as_posix())
    return member


# ── data_dir_for_vault ──────────────────────────────────────────────────────

def test_the_main_daemon_uses_the_repo_config(tmp_path):
    repo, vault = tmp_path / "repo", tmp_path / "My Vault"
    vault.mkdir()
    _config(repo / "emptyos.toml", vault, "./data")
    assert data_dir_for_vault(vault, repo) == (repo / "data").resolve()


def test_a_sandbox_member_uses_its_own_config(tmp_path):
    """The member's config sits beside its vault (plugins/sandbox-pool)."""
    repo = tmp_path / "repo"
    _config(repo / "emptyos.toml", tmp_path / "My Vault")          # names another vault
    member = _member(tmp_path)
    assert data_dir_for_vault(member / "vault", repo) == member / "data"


def test_a_relative_data_dir_is_taken_from_the_configs_folder(tmp_path):
    member = tmp_path / "sandbox-9003"
    (member / "vault").mkdir(parents=True)
    _config(member / "emptyos.toml", member / "vault", "./state")
    assert data_dir_for_vault(member / "vault", tmp_path / "repo") == (member / "state").resolve()


def test_no_data_dir_means_the_default(tmp_path):
    repo, vault = tmp_path / "repo", tmp_path / "v"
    vault.mkdir()
    _config(repo / "emptyos.toml", vault)
    assert data_dir_for_vault(vault, repo) == (repo / "data").resolve()


def test_a_relative_vault_path_is_taken_from_the_repo_root(tmp_path, monkeypatch):
    """The daemon starts in the repo root, so that is where a relative
    notes.path points — not wherever pytest happens to run."""
    repo = tmp_path / "repo"
    (repo / "My Vault").mkdir(parents=True)
    _config(repo / "emptyos.toml", "My Vault")
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "My Vault").mkdir(parents=True)
    monkeypatch.chdir(elsewhere)
    assert data_dir_for_vault(repo / "My Vault", repo) == (repo / "data").resolve()
    assert data_dir_for_vault(elsewhere / "My Vault", repo) is None


def test_the_repo_config_is_asked_first(tmp_path):
    member = _member(tmp_path)
    repo = tmp_path / "repo"
    _config(repo / "emptyos.toml", member / "vault", "D:/repo-data")   # both name the vault
    assert data_dir_for_vault(member / "vault", repo) == Path("D:/repo-data")


def test_a_broken_config_is_passed_over(tmp_path):
    repo = tmp_path / "repo"
    (repo).mkdir()
    (repo / "emptyos.toml").write_text("not = [valid toml", encoding="utf-8")   # first candidate
    member = _member(tmp_path)
    assert data_dir_for_vault(member / "vault", repo) == member / "data"


def test_a_vault_no_config_names_gives_none(tmp_path):
    repo, vault = tmp_path / "repo", tmp_path / "elsewhere" / "vault"
    vault.mkdir(parents=True)
    _config(repo / "emptyos.toml", tmp_path / "My Vault")
    assert data_dir_for_vault(vault, repo) is None


# ── is_sandbox_member_vault: a positive check ───────────────────────────────

def test_a_member_is_a_member(tmp_path):
    repo = tmp_path / "repo"
    _config(repo / "emptyos.toml", tmp_path / "My Vault", "./data")
    member = _member(tmp_path)
    assert is_sandbox_member_vault(member / "vault", repo) is True


def test_the_users_daemon_is_not_a_member_wherever_its_data_lives(tmp_path):
    """The case a data-dir comparison got wrong: the real daemon with its data
    on another disk, or run from a worktree."""
    repo = tmp_path / "repo"
    vault = tmp_path / "My Vault"
    vault.mkdir()
    for data_dir in ("./data", "E:/eos-data", (tmp_path / "other" / "data").as_posix()):
        _config(repo / "emptyos.toml", vault, data_dir)
        assert is_sandbox_member_vault(vault, repo) is False, data_dir


def test_a_vault_the_repo_config_names_is_not_a_member_even_with_a_config_beside_it(tmp_path):
    repo = tmp_path / "repo"
    member = _member(tmp_path)
    _config(repo / "emptyos.toml", member / "vault")
    assert is_sandbox_member_vault(member / "vault", repo) is False


def test_anything_unknown_is_not_a_member(tmp_path):
    repo = tmp_path / "repo"
    _config(repo / "emptyos.toml", tmp_path / "My Vault")
    stray = tmp_path / "stray" / "vault"
    stray.mkdir(parents=True)
    assert is_sandbox_member_vault(stray, repo) is False                 # no config at all
    (stray.parent / "emptyos.toml").write_text("broken = [", encoding="utf-8")
    assert is_sandbox_member_vault(stray, repo) is False                 # unreadable config
    _config(stray.parent / "emptyos.toml", tmp_path / "somewhere-else")
    assert is_sandbox_member_vault(stray, repo) is False                 # names another vault
