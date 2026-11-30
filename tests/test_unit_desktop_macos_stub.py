"""The macOS .app stub must hand the launcher the user's shell environment.

A Finder launch gets launchd's bare environment, so without the login-shell
re-exec the daemon finds no `claude` binary and no API keys. These tests run
the generated stub under exactly that bare environment, with a fake HOME whose
rc file exports a marker, and check what the launcher actually receives.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "products" / "desktop-macos" / "build_app.py"

pytestmark = pytest.mark.skipif(
    shutil.which("zsh") is None or shutil.which("bash") is None,
    reason="the stub needs bash and the test's login shell is zsh",
)


def _build_module():
    spec = importlib.util.spec_from_file_location("eos_desktop_macos_build", BUILD)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_stub(tmp_path: Path, shell: str) -> dict[str, str]:
    home = tmp_path / "home"
    (home / "bin").mkdir(parents=True)
    (home / ".zshrc").write_text(
        'export EOS_TEST_KEY="from-rc"\nexport PATH="$HOME/bin:$PATH"\n',
        encoding="utf-8",
    )
    launcher = tmp_path / "launcher.py"
    launcher.write_text(
        "import os, sys, json\n"
        "print(json.dumps({k: os.environ.get(k, '') for k in "
        "('EOS_TEST_KEY', 'PATH', 'EOS_REPO', 'EOS_SHELL_ENV_LOADED')} | "
        "{'argv': ' '.join(sys.argv[1:])}))\n",
        encoding="utf-8",
    )
    stub = tmp_path / "EmptyOS"
    stub.write_text(
        _build_module().stub_script(tmp_path / "repo", Path(sys.executable), launcher),
        encoding="utf-8",
    )
    stub.chmod(0o755)
    bare = {  # what launchd gives a Finder-launched app
        "HOME": str(home),
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "SHELL": shell,
        "ZDOTDIR": str(home),
    }
    out = subprocess.run(
        [str(stub), "--no-window", "two words"],
        env=bare, capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
    )
    assert out.returncode == 0, out.stderr
    import json

    return json.loads(out.stdout.strip().splitlines()[-1])


def test_launcher_receives_the_rc_environment(tmp_path):
    got = _run_stub(tmp_path, shutil.which("zsh"))
    assert got["EOS_TEST_KEY"] == "from-rc"
    assert str(tmp_path / "home" / "bin") in got["PATH"].split(os.pathsep)
    assert got["EOS_REPO"] == str(tmp_path / "repo")


def test_arguments_survive_the_reexec(tmp_path):
    got = _run_stub(tmp_path, shutil.which("zsh"))
    assert got["argv"] == "--no-window two words"


def test_unusable_shell_still_launches(tmp_path):
    got = _run_stub(tmp_path, str(tmp_path / "no-such-shell"))
    assert got["EOS_TEST_KEY"] == ""
    assert got["EOS_SHELL_ENV_LOADED"] == "1"
    assert got["argv"] == "--no-window two words"
