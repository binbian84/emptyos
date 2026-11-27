"""Filesystem pruning shared by EmptyOS release snapshot collectors.

``release_tiers.py`` owns pure tier resolution. This sibling module owns the
I/O step that applies a resolved tier to an already-collected snapshot.
``release-public.py`` and ``release.py`` use it because both prune an existing
tree; ``package-release.py`` remains separate because it builds ``dist/`` by
copying an allowlisted set of paths rather than pruning a snapshot.

:func:`rmtree_forgiving` also lives here as the one Windows-safe removal both
release scripts call, rather than each keeping its own copy.

Keep this module free of module-level ``emptyos`` imports: it is loaded by path
from release scripts that must run in a bare checkout, where importing the
``emptyos.sdk`` package would pull in the daemon runtime.
"""

from __future__ import annotations

import ast
import os
import re
import shutil
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path


# Repo subtrees that are git-tracked in the private repo but can never reach a
# public snapshot: both release paths prune `apps/personal/` via `drop_tracks`,
# `release-public.py` additionally prunes `tests/personal/` via `drop_test_dirs`,
# and no release tier lists a personal app or engine.
#
# This tuple exists because three safety scanners were written under the
# assumption "git-tracked ⇒ ships publicly" — true while these paths were
# gitignored, false from 2026-08-16 when the private repo started tracking them.
# `check-personal.py`, `check-branding.py` and `release-public.py`'s
# `check_no_private_apps` all consult it, so the exemption is one definition
# rather than three drifting lists. `assert_never_published_absent` is the
# receipt: it proves the claim against a built snapshot instead of trusting it.
#
# Adding a path here EXEMPTS it from those scanners, so it must be matched by an
# actual prune. Never add one without the corresponding drop.
#
# `apps/personal/` is a nested git repository (remote: emptyos-personal) and so
# is not tracked by this repo at all — it is listed anyway because a snapshot
# must not carry it either, and because the exemption should already be correct
# on the day someone flattens that repo into this one.
NEVER_PUBLISHED_PATHS = (
    "apps/personal/",
    "engines/personal/",
    "tests/personal/",
)


def is_never_published(rel_path: str) -> bool:
    """True if ``rel_path`` lives in a subtree that no public snapshot carries.

    Takes a repo-relative path in either separator style; callers hand these in
    straight from ``git ls-files`` (posix) or ``Path`` walks (native).
    """
    # `removeprefix`, not `lstrip("./")` — lstrip takes a character SET, so it
    # would eat every leading dot and slash and turn "../x" into "x".
    normalised = str(rel_path).replace("\\", "/").removeprefix("./")
    return normalised.startswith(NEVER_PUBLISHED_PATHS)


def prune_never_published(root: Path) -> list[str]:
    """Strictly remove every :data:`NEVER_PUBLISHED_PATHS` subtree from a snapshot.

    Exists because the per-kind gates each cover only one leg and a caller has to
    remember all three: ``drop_tracks`` handles ``apps/`` only, ``drop_test_dirs``
    handles ``tests/`` only, and the engine allowlist is *disabled*
    (``allowed_engines=None``) for the private daemon targets — which left
    ``engines/personal/`` with nothing between it and a dist once it became
    git-tracked. One call that removes exactly what the constant names cannot
    forget a leg. Idempotent: already-absent paths are skipped.
    """
    root = Path(root)
    removed: list[str] = []
    for rel in NEVER_PUBLISHED_PATHS:
        target = root / rel
        if target.is_dir():
            _rmtree_strict(target)
            removed.append(rel)
    return removed


def assert_never_published_absent(root: Path) -> None:
    """Raise :class:`PruneError` if a never-published subtree survived pruning.

    The scanners above stop looking at these paths, so their absence from the
    snapshot has to be *proved* rather than inferred from the prune arguments
    having been passed. Cheap, and it fails the release rather than shipping.
    """
    root = Path(root)
    survivors = [p for p in NEVER_PUBLISHED_PATHS if (root / p).exists()]
    if survivors:
        joined = ", ".join(survivors)
        raise PruneError(
            f"never-published paths survived into the snapshot: {joined}. "
            "These are exempt from the personal-data and branding scanners, so "
            "shipping them would ship unscanned personal content."
        )


# Underscore dirs under `apps/` that ship on purpose. `_example` is the minimal
# scaffold the agent app points new authors at.
SHIPPED_UNDERSCORE_APP_DIRS = frozenset({"_example"})


def stray_app_dirs(root: Path) -> list[str]:
    """Underscore dirs under ``apps/`` that sit outside every app root.

    ``iter_app_dirs`` skips any ``_``-prefixed dir at every depth, so the tier
    allowlist in :func:`prune_snapshot` never sees one: whatever is in it ships
    unless a drop names it. v0.7.0 shipped all of ``apps/_retired/`` that way.
    Naming ``_retired`` closes one instance; this lists the whole class, so a
    future ``_archive/`` or ``public/standard/_wip/`` fails the release instead.
    Dirs inside an app root (``pages/_themes``) are the app's own business.
    """
    apps_dir = Path(root) / "apps"
    found: list[str] = []

    def walk(directory: Path, depth: int) -> None:
        if (directory / "manifest.toml").is_file():
            return
        for child in sorted(directory.iterdir()):
            if not child.is_dir() or child.name == "__pycache__":
                continue
            if child.name.startswith("_") and not (
                depth == 0 and child.name in SHIPPED_UNDERSCORE_APP_DIRS
            ):
                found.append(child.relative_to(root).as_posix())
                continue
            walk(child, depth + 1)

    if apps_dir.is_dir():
        walk(apps_dir, 0)
    return found


def _load_iter_app_dirs():
    """Resolve ``iter_app_dirs`` without forcing ``emptyos.sdk.__init__``.

    The package initialiser imports the daemon runtime (starlette, pydantic), so
    a plain ``from emptyos.sdk.app_layout import ...`` makes this module — and
    every release script that loads it — unusable in a bare checkout. Prefer the
    normal import, and fall back to loading the stdlib-only sibling by path.
    """
    try:
        from emptyos.sdk.app_layout import iter_app_dirs
    except ModuleNotFoundError:
        import importlib.util
        import sys

        name = "eos_release_app_layout"
        spec = importlib.util.spec_from_file_location(
            name, Path(__file__).with_name("app_layout.py")
        )
        module = importlib.util.module_from_spec(spec)
        # Register before exec: dataclasses/enums resolve cls.__module__ here.
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module.iter_app_dirs
    return iter_app_dirs


class PruneError(RuntimeError):
    """A snapshot path that had to be removed is still on disk."""


@dataclass(frozen=True)
class PruneReport:
    """IDs and track markers removed from a release snapshot."""

    dropped_apps: tuple[str, ...] = ()
    dropped_plugins: tuple[str, ...] = ()
    dropped_engines: tuple[str, ...] = ()


def _force_writable_then_remove(func, path, _exc_info) -> None:
    """Clear Windows read-only bits when a snapshot contains git artifacts."""
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except Exception:
        pass


def rmtree_forgiving(path: Path, *, ignore_errors: bool = False) -> None:
    """``shutil.rmtree`` that copes with Windows read-only files (git packs).

    A no-op when ``path`` is absent. Note the forgiveness is real: the retry
    handler swallows what it cannot chmod past, so this can return with files
    still on disk. Callers that must guarantee removal need
    :func:`_rmtree_strict`, not this.
    """
    path = Path(path)
    if not path.exists():
        return
    if ignore_errors:
        shutil.rmtree(path, ignore_errors=True)
        return
    try:  # Python 3.12+ uses onexc; older uses onerror.
        shutil.rmtree(path, onexc=_force_writable_then_remove)
    except TypeError:
        shutil.rmtree(
            path,
            onerror=lambda f, p, e: _force_writable_then_remove(f, p, e),
        )


def _rmtree_strict(path: Path) -> None:
    """Remove ``path``, or raise if anything survives.

    :func:`rmtree_forgiving` swallows the errors it cannot retry past, so it can
    return with files still on disk. The tracks, plugins, and engines pruned
    here gate held IP out of a snapshot that is then pushed to a public repo — a
    partial removal must abort the release, never be reported as a clean drop.
    """
    rmtree_forgiving(path)
    if path.exists():
        raise PruneError(f"failed to prune {path} from the release snapshot")


def prune_snapshot(
    root: Path,
    *,
    allowed_apps: Iterable[str],
    allowed_plugins: Iterable[str],
    allowed_engines: Iterable[str] | None,
    drop_tracks: Iterable[str] = (),
    drop_test_dirs: Iterable[str] = (),
) -> PruneReport:
    """Prune a collected release snapshot to resolved tier membership.

    ``allowed_engines`` has no default: passing ``None`` disables the engine
    gate entirely, so every caller states that intent explicitly. Private daemon
    targets pass ``None`` because their engines ship wholesale; public releases
    pass an explicit allowlist.

    ``drop_test_dirs`` removes whole subdirectories of ``tests/`` by name. It
    exists because :func:`drop_tests_bound_to` globs ``tests/test_*.py``
    non-recursively and so cannot see ``tests/personal/`` at all — harmless
    while that path was gitignored (``git archive`` never collected it), a leak
    from the moment the private repo started tracking it.

    Raises :class:`PruneError` if a track, test dir, plugin, or engine that had
    to go is still on disk afterwards.
    """
    root = Path(root)
    app_allowlist = set(allowed_apps)
    plugin_allowlist = set(allowed_plugins)
    engine_allowlist = None if allowed_engines is None else set(allowed_engines)

    dropped_apps: list[str] = []
    apps_dir = root / "apps"
    if apps_dir.is_dir():
        for track in drop_tracks:
            track_dir = apps_dir / track
            if track_dir.is_dir():
                _rmtree_strict(track_dir)
                dropped_apps.append(f"{track}/")

        # Lenient by design, unlike the strict drops around it. Public releases
        # have already dropped the held tracks above, so a survivor here is an
        # out-of-tier app from a public track; private targets keep their tracks
        # but push to private repos. Either way a leftover is untidy, not a leak.
        iter_app_dirs = _load_iter_app_dirs()
        for app_id, app_dir in list(
            iter_app_dirs(apps_dir, include_personal=False)
        ):
            if app_id not in app_allowlist:
                rmtree_forgiving(app_dir, ignore_errors=True)
                dropped_apps.append(app_id)

        for directory in sorted(
            (path for path in apps_dir.rglob("*") if path.is_dir()),
            key=lambda path: len(path.parts),
            reverse=True,
        ):
            try:
                if not any(directory.iterdir()):
                    directory.rmdir()
            except OSError:
                pass

    tests_dir = root / "tests"
    if tests_dir.is_dir():
        for name in drop_test_dirs:
            candidate = tests_dir / name
            if candidate.is_dir():
                _rmtree_strict(candidate)
                dropped_apps.append(f"tests/{name}/")

    dropped_plugins: list[str] = []
    plugins_dir = root / "plugins"
    if plugins_dir.is_dir():
        for child in sorted(plugins_dir.iterdir()):
            if child.is_dir() and child.name not in plugin_allowlist:
                _rmtree_strict(child)
                dropped_plugins.append(child.name)

    dropped_engines: list[str] = []
    engines_dir = root / "engines"
    if engines_dir.is_dir() and engine_allowlist is not None:
        for child in sorted(engines_dir.iterdir()):
            if child.is_dir() and child.name not in engine_allowlist:
                _rmtree_strict(child)
                dropped_engines.append(child.name)

    return PruneReport(
        dropped_apps=tuple(dropped_apps),
        dropped_plugins=tuple(dropped_plugins),
        dropped_engines=tuple(dropped_engines),
    )


# Regexes for spotting hard-bindings to specific apps in test source.
# Conservative — must not false-positive on tests that only use kept apps.
_APP_IMPORT_RE = re.compile(r"\b(?:from|import)\s+apps\.([a-z][a-z0-9_-]*)\b")
_PERSONAL_IMPORT_RE = re.compile(r"\bapps\.personal\b")
# Path-load patterns the test suite uses to grab non-package files
# (e.g. apps/model-bench/agent_bench.py). Quoted forms only — avoids hits
# from comments mentioning a dir.
_PATH_LOAD_RE = re.compile(r"['\"]apps/([a-z][a-z0-9_-]*)/[a-z_]+\.py['\"]")
# Pathlib-concatenation pattern: `_REPO_ROOT / "apps" / "model-bench"` style.
_PATHLIB_APPS_RE = re.compile(
    r"""['"]apps['"]\s*/\s*['"]([a-z][a-z0-9_-]*)['"]"""
)
# Sibling-module shim used by dogfood-agent tests after a sys.path insert.
_SIBLING_BEHAVIOR_RE = re.compile(r"^\s*import\s+behavior\b", re.MULTILINE)

# The shapes below are what v0.7.0 still shipped: 21 test files that could not
# even be collected in the public snapshot, each bound to dropped code in a way
# none of the regexes above sees. Measured on a public snapshot, 2026-09-26.
#
# `app_path("explore")` / `load_app_module("grill", "app")` — the tests/helpers.py
# resolvers, which take an app ID rather than a path.
_APP_HELPER_RE = re.compile(
    r"""\b(?:app_path|load_app_module)\(\s*['"]([a-z][a-z0-9_-]*)['"]"""
)
# A quoted tree path of any depth: "plugins/desktop-control/actuate.py",
# "apps/extension/dev/agent_fleet/reducer.py". Resolved against the snapshot
# on disk rather than parsed for an id, because a nested track path has no
# fixed position for the id. `{` is outside the class, so an f-string
# template ("apps/{app_id}/x") never matches. `scripts/` counts too: the
# release prunes private tooling there (`CRUFT_PATHS`, e.g. `scripts/mv/`).
#
# The four skill trees count too (2026-10-15): a skill marked `visibility: private`
# is dropped from every tree, so a test that runs one of its scripts or reads one
# of its files cannot collect publicly.
_TREE_PATH_RE = re.compile(
    r"""['"]((?:apps|plugins|scripts|skills|\.claude/skills|\.agents/skills|\.agent-bus/skills)/[\w./-]+)['"]""")
# The same path spelled as quoted segments, joined by `/` (pathlib) or `,`
# (os.path.join): `"plugins" / "gmail" / "client.py"`,
# `os.path.join(..., "apps", "public", "labs", "synth", "workflow.py")`.
_TREE_SEGMENTS_RE = re.compile(
    r"""['"](apps|plugins|scripts|skills|\.claude|\.agents|\.agent-bus)['"]((?:\s*[,/]\s*['"][\w.-]+['"])+)"""
)
# For a binding no static shape can see (`_load("mv_library")` resolving
# through a variable), the test names its path at the call site:
# `# release-filter: binds scripts/mv_library.py`.
# One path per marker. A line that LOOKS like a marker (any case or spacing)
# but names no existing path is an error, not a silent no-bind: a typo would
# otherwise ship a test that cannot collect publicly.
_BINDS_MARKER_RE = re.compile(
    r"release-filter: binds ((?:apps|plugins|scripts|skills|\.claude/skills|\.agents/skills|\.agent-bus/skills)/[\w./-]*[\w/])")
_BINDS_TRIGGER_RE = re.compile(r"release-filter:\s*binds", re.IGNORECASE)
_QUOTED_SEGMENT_RE = re.compile(r"""['"]([\w.-]+)['"]""")
_OPTIONAL_MARKER = "release-filter: optional"
# A Python bridge naming the node test it runs: `... / "js" / "cad_live.test.mjs"`.
_JS_TEST_RE = re.compile(r"""['"]([\w.-]+\.test\.mjs)['"]""")
# One test importing another (`from test_unit_music_studio_frames import ...`).
# When the imported test was dropped, the importer cannot collect either — which
# is why dropping runs to a fixed point below.
_SIBLING_TEST_IMPORT_RE = re.compile(
    r"^\s*(?:from|import)\s+(test_[A-Za-z0-9_]+)\b", re.MULTILINE
)


def _removed_tree_refs(source: str, root: Path, source_root: Path) -> set[str]:
    """Quoted `apps/…` / `plugins/…` / `scripts/…` paths (or ones named by a
    `release-filter: binds` marker) that exist in `source_root` but not in `root`.

    Absence alone is not binding: tests build fixture trees with paths such as
    `apps/foo/app.py` that never existed anywhere. Measured 2026-09-26: absence
    alone flagged 65 test files on the full private tree, where nothing is
    dropped. A path the source repo has and the snapshot lacks is real code the
    release removed, and only that binds.

    Two exclusions, each a measured false positive. A never-published path
    (`"apps/personal"` as a string fixture in the commit-gate tests) is pruned by
    its own rule, and tests that bind to it are caught by the `apps.personal` and
    `"apps" / "personal"` rules above. And a line carrying
    `release-filter: optional` names a path the test tolerates being absent (a
    scan list that skips a missing file), which no static rule can tell apart
    from a hard binding.
    """
    refs: set[str] = set()
    for line in source.splitlines():
        if _OPTIONAL_MARKER in line:
            continue
        refs.update(m.group(1).rstrip("/") for m in _TREE_PATH_RE.finditer(line))
        if _BINDS_TRIGGER_RE.search(line):
            named = [m.group(1).rstrip("/") for m in _BINDS_MARKER_RE.finditer(line)]
            if not named or any(not (source_root / rel).exists() for rel in named):
                raise ValueError(
                    "release-filter: a `binds` marker must name an existing apps/, plugins/, "
                    f"scripts/ or skill-tree path, one per marker: {line.strip()!r}"
                )
            refs.update(named)
        for match in _TREE_SEGMENTS_RE.finditer(line):
            parts = [match.group(1), *_QUOTED_SEGMENT_RE.findall(match.group(2))]
            refs.add("/".join(parts))
    return {
        rel for rel in refs
        if not is_never_published(rel + "/")
        and (source_root / rel).exists()
        and not (root / rel).exists()
    }

# A system test binds to an app through its HTTP ROUTE, not a Python import:
# test_sys_grill.py never imports the app, it just GETs /grill/api/*. Every regex
# above is import-shaped, so those tests sailed into the public snapshot and could
# never pass there (v0.5.5 shipped test_sys_{grill,explore,bess_analyser}.py against
# apps that do not exist in the public tree).
#
# Deliberately narrow to stay false-positive-free: the prefix must be followed by
# `api/` or immediately closed. That matches "/grill/" and "/bess-analyser/api/runs"
# but NOT a filesystem path like "/tmp/foo" or a URL like "https://x/y/".
_HTTP_ROUTE_RE = re.compile(r"""['"]/([a-z][a-z0-9-]*)/(?:api/|['"])""")

# Platform routes served by the kernel, not by any app — never a binding signal.
_PLATFORM_ROUTE_PREFIXES = frozenset(
    {"api", "static", "ws", "docs", "system", "topology", "debug", "pages"}
)

# test_sys_* files that test the PLATFORM, not an app. They reference app routes
# incidentally (auth drives a public-face route; snapshot_boot boots a synthetic
# app tree), so the app-scoped heuristic below would drop them. Each entry is a
# measured false positive, not a guess.
_PLATFORM_TEST_STEMS = frozenset(
    {
        "test_sys_auth",
        "test_sys_snapshot_boot",
        "test_sys_mobile",
        "test_sys_pwa",
        "test_sys_readability",
        "test_sys_app_nav",
        "test_sys_ui_affordance",
    }
)
# Engine imports: `from engines.<id>...` / `import engines.<id>`.
_ENGINE_IMPORT_RE = re.compile(
    r"\b(?:from|import)\s+engines\.([a-z][a-z0-9_]*)"
)


def drop_tests_bound_to(
    root: Path,
    allowed_apps: Iterable[str],
    allowed_engines: Iterable[str] | None,
    source_root: Path | None = None,
    known_engines: Iterable[str] | None = None,
) -> list[str]:
    """Drop tests that hard-bind to apps or engines absent from a snapshot.

    Returns display-ready descriptions for caller-owned logging.

    ``allowed_engines`` has no default: ``None`` skips engine-import filtering
    altogether, which is only correct when the snapshot kept every engine. That
    is the lenient shape, so a caller must ask for it rather than inherit it by
    omission — pair it with ``prune_snapshot(allowed_engines=None)``.

    ``source_root`` is the tree the snapshot was cut from. With it, a quoted
    `apps/…`, `plugins/…` or `scripts/…` path (or one named by a
    `release-filter: binds` marker) that exists there and not in the snapshot
    also binds; without it, that check is off. A malformed or stale marker
    raises ``ValueError``.
    """
    app_allowlist = set(allowed_apps)
    engine_allowlist = None if allowed_engines is None else set(allowed_engines)
    root = Path(root)
    tests_dir = root / "tests"
    # Real engine ids, so a `from engines import x` / `.engine("x")` binding is
    # told apart from a test fake's `engine("demo")`. A caller that pruned
    # engines passes the ids it had before pruning; otherwise the source tree's.
    if known_engines is not None:
        known = set(known_engines)
    elif source_root is not None and (Path(source_root) / "engines").is_dir():
        known = {p.name for p in (Path(source_root) / "engines").iterdir() if p.is_dir()}
    else:
        known = set()
    if not tests_dir.is_dir():
        return []

    dropped: list[str] = []
    # Node tests (`tests/js/*.test.mjs`) load app files by quoted path, so the
    # removed-path rule applies to them too. They go first: a Python bridge that
    # runs one of them is dropped below once its target is gone.
    if source_root is not None:
        for js_test in sorted((tests_dir / "js").glob("*.test.mjs")):
            try:
                source = js_test.read_text(encoding="utf-8")
            except Exception:
                continue
            removed = _removed_tree_refs(source, root, Path(source_root))
            if removed:
                js_test.unlink()
                dropped.append(
                    f"js/{js_test.name} ({', '.join(f'{r} (removed)' for r in sorted(removed))})"
                )

    # A fixed point, because dropping one test can strand another that imports
    # it. Every pass after the first re-reads the survivors; only the sibling
    # rule can newly fire there.
    changed = True
    while changed:
        changed = False
        for test_file in sorted(tests_dir.glob("test_*.py")):
            reason = _bound_reasons(
                test_file, root, source_root, tests_dir, app_allowlist, engine_allowlist, known
            )
            if reason:
                test_file.unlink()
                dropped.append(f"{test_file.name} ({', '.join(sorted(reason))})")
                changed = True
    return dropped


def _bound_reasons(
    test_file: Path,
    root: Path,
    source_root: Path | None,
    tests_dir: Path,
    app_allowlist: set[str],
    engine_allowlist: set[str] | None,
    known_engines: set[str] = frozenset(),
) -> set[str]:
    """Why `test_file` is bound to code absent from the snapshot at `root` (empty = kept)."""
    reasons: set[str] = set()
    try:
        source = test_file.read_text(encoding="utf-8")
    except Exception:
        return reasons
    # Every rule added for v0.7.0 is behind `source_root`, so release.py (which
    # does not pass it) keeps exactly its old behaviour.
    if source_root is not None:
        for line in source.splitlines():
            if _OPTIONAL_MARKER in line:
                continue
            for match in _APP_HELPER_RE.finditer(line):
                if match.group(1) not in app_allowlist:
                    reasons.add(f'app_path/load_app_module("{match.group(1)}")')
        for rel in _removed_tree_refs(source, root, Path(source_root)):
            reasons.add(f"{rel} (removed)")
        # A bridge that runs a node test (`tests/js/<name>.test.mjs`) whose
        # target was removed, by the scrub or by the node-test pass above.
        for match in _JS_TEST_RE.finditer(source):
            name = match.group(1)
            if (Path(source_root) / "tests" / "js" / name).exists() and not (
                tests_dir / "js" / name
            ).exists():
                reasons.add(f"js/{name} (removed)")
        for match in _SIBLING_TEST_IMPORT_RE.finditer(source):
            if not (tests_dir / f"{match.group(1)}.py").exists():
                reasons.add(f"{match.group(1)} (dropped test)")
    if _PERSONAL_IMPORT_RE.search(source):
        reasons.add("apps.personal")
    if (
        _SIBLING_BEHAVIOR_RE.search(source)
        and "dogfood-agent" not in app_allowlist
    ):
        reasons.add("behavior (dogfood-agent shim)")
    for match in _APP_IMPORT_RE.finditer(source):
        if match.group(1) not in app_allowlist:
            reasons.add(f"apps.{match.group(1)}")
    for match in _PATH_LOAD_RE.finditer(source):
        if match.group(1) not in app_allowlist:
            reasons.add(f"apps/{match.group(1)}/...")
    for match in _PATHLIB_APPS_RE.finditer(source):
        if match.group(1) not in app_allowlist:
            reasons.add(f'"apps" / "{match.group(1)}"')
    # A route reference alone is NOT binding — test_journeys.py and
    # test_edge_cases.py legitimately touch many apps (the latter pokes
    # /zzz-no-such-app/ on purpose), and dropping them would delete real public
    # coverage. Measured: the bare-route signal drops 113 files and takes
    # test_sys_kb.py — a PUBLIC app — with it.
    #
    # Bound means the absent app is the test's own SUBJECT, which its filename
    # declares: test_sys_grill.py ↔ /grill/, test_dogfood_jobs.py ↔ /jobs/.
    # Require both, and the signal is exact.
    stem = test_file.stem  # e.g. test_sys_bess_analyser, test_sys_cable_rating_report
    # An app-scoped test (test_sys_*) that never names a SHIPPED app in its
    # filename is a test for an app that does not ship — whatever routes it
    # happens to call. test_sys_cable_rating_report.py hits /cable-network/,
    # so a filename↔route match alone would have missed it.
    # test_sys_* usually means "system test FOR an app", but a few test the
    # PLATFORM and merely poke an app's route while doing so (auth exercises a
    # public-face route; snapshot_boot boots a synthetic tree). Measured as real
    # false positives — they must not be treated as app-bound.
    app_scoped = (
        stem.startswith("test_sys_") and stem not in _PLATFORM_TEST_STEMS
    )
    names_public_app = any(
        ("_" + app.replace("-", "_")) in stem for app in app_allowlist
    )
    for match in _HTTP_ROUTE_RE.finditer(source):
        prefix = match.group(1)
        if prefix in _PLATFORM_ROUTE_PREFIXES or prefix in app_allowlist:
            continue
        # Containment, not endswith: test_sys_cable_rating_report.py IS a
        # cable-rating test — the suffix names the aspect, not another subject.
        bound_by_name = ("_" + prefix.replace("-", "_")) in stem
        if bound_by_name or (app_scoped and not names_public_app):
            reasons.add(f"/{prefix}/ (route of an absent app)")

    if engine_allowlist is not None:
        refs = {match.group(1) for match in _ENGINE_IMPORT_RE.finditer(source)}
        # Every spelling `engines_used` keeps an engine for binds a test to it
        # too (`from engines import x`, `.engine("x")`), but only for a real
        # engine id — a test fake's `engine("demo")` is not one.
        refs |= _engine_refs(source) & known_engines
        for ref in refs:
            if ref not in engine_allowlist:
                reasons.add(f"engines.{ref}")

    return reasons


def _engine_refs(source: str) -> set[str]:
    """Engine ids a Python source reaches: `import engines.x`, `from engines.x
    import ...`, `from engines import x, y` (any layout), `.engine("x")` calls
    with a string literal, and `requires_engines` lists written in code.

    Parsed with :mod:`ast`, so a comment or docstring naming an engine never
    keeps it — a scan that read text once kept the cable-rating engine in every
    build because of an example in its own comment. Unparseable source falls
    back to the import regex rather than to nothing.
    """
    import ast

    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {m.group(1) for m in _ENGINE_IMPORT_RE.finditer(source)}
    refs: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if parts[0] == "engines" and len(parts) > 1:
                    refs.add(parts[1])
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            parts = node.module.split(".")
            if parts[0] != "engines":
                continue
            if len(parts) > 1:
                refs.add(parts[1])
            else:
                refs |= {alias.name for alias in node.names}
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "engine"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            refs.add(node.args[0].value)
    return refs


def _manifest_engines(data: dict) -> set[str]:
    """`[requires] engines` plus every `[[provides.methods]] requires_engines`
    (the method registry looks those up by id at call time)."""
    out: set[str] = set()
    declared = data.get("requires", {}).get("engines", [])
    if isinstance(declared, list):
        out |= {e for e in declared if isinstance(e, str)}
    methods = data.get("provides", {}).get("methods", [])
    if isinstance(methods, list):
        for method in methods:
            if isinstance(method, dict) and isinstance(method.get("requires_engines"), list):
                out |= {e for e in method["requires_engines"] if isinstance(e, str)}
    return out


def engines_used(root: Path) -> set[str]:
    """Engine ids the code in a collected tree needs (M13).

    Seeds are every ``.py`` outside ``engines/`` and ``tests/`` (see
    :func:`_engine_refs`) plus each app manifest's declared engines (see
    :func:`_manifest_engines`). Tests are not seeds: they import every engine,
    so counting them would keep everything; :func:`drop_tests_bound_to` removes
    the ones left unbound. The set is then closed over the kept engines' own
    code (their ``tests/`` excluded), since one engine calls another. Only ids
    that exist as ``engines/<id>/`` are returned. There is no escape hatch for
    a load the scan cannot see (``import_module(f"engines.{x}")``); none exists
    today, and adding one should add a route here instead.
    """
    import tomllib

    root = Path(root)
    engines_dir = root / "engines"
    if not engines_dir.is_dir():
        return set()
    available = {p.name for p in engines_dir.iterdir() if p.is_dir()}

    def _read(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    needed: set[str] = set()
    for path in root.rglob("*.py"):
        if path.relative_to(root).parts[0] in ("engines", "tests"):
            continue
        needed |= _engine_refs(_read(path))
    apps_dir = root / "apps"
    if apps_dir.is_dir():
        for manifest in apps_dir.rglob("manifest.toml"):
            try:
                needed |= _manifest_engines(tomllib.loads(_read(manifest)))
            except tomllib.TOMLDecodeError:
                continue

    needed &= available
    queue = sorted(needed)
    while queue:
        engine = queue.pop()
        for path in (engines_dir / engine).rglob("*.py"):
            if "tests" in path.relative_to(engines_dir / engine).parts:
                continue
            for ref in _engine_refs(_read(path)) & available:
                if ref not in needed:
                    needed.add(ref)
                    queue.append(ref)
    return needed


# ── skill visibility ─────────────────────────────────────────────────────────
#
# Every bundled skill says whether it ships publicly: `visibility: public` or
# `visibility: private` in its SKILL.md frontmatter (Kevin, 2026-10-14). A
# reference file inside a public skill may carry its own `visibility: private`.
# The release drops what is private and refuses a skill that says nothing, so a
# new skill cannot reach the public repo by forgetting to decide.
# `scripts/check_skills.py` gates the same reading at preflight.
SKILL_VISIBILITIES = ("public", "private")
# Every tracked skill tree. All four ship in a snapshot of HEAD: the bundled skills, the
# Claude Code project skills, the Codex mirror, and the agent-bus mirror (2026-10-15).
SKILL_TREES = ("skills", ".claude/skills", ".agents/skills", ".agent-bus/skills")


def public_exclude_re(release_script: Path) -> re.Pattern:
    """``_PUBLIC_EXCLUDE_RE`` read out of ``scripts/release-public.py`` by AST (that script
    is not importable cheaply), so every reader agrees with the release on what a block is.
    Raises RuntimeError when it is not there: a guard that cannot read its pattern guards
    nothing."""
    tree = ast.parse(release_script.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                and any(getattr(t, "id", None) == "_PUBLIC_EXCLUDE_RE" for t in node.targets)):
            pattern = ast.literal_eval(node.value.args[0])
            flags = 0
            for sub in ast.walk(node.value.args[1]) if len(node.value.args) > 1 else ():
                if isinstance(sub, ast.Attribute) and getattr(sub.value, "id", None) == "re":
                    flags |= getattr(re, sub.attr)
            return re.compile(pattern, flags)
    raise RuntimeError(f"_PUBLIC_EXCLUDE_RE not found in {release_script}")


_FM_BLOCK_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---", re.S)
_VISIBILITY_RE = re.compile(r"^visibility:[ \t]*(.*?)[ \t]*$", re.M)
# Any line that looks like the field, wherever it sits: a mark the reader cannot see
# (outside the frontmatter, indented, after a BOM it did not strip) must not read as public.
# Any key-shaped mention counts, not only a line start: a YAML reader takes `"visibility": private`
# (quoted key) and `{visibility: private}` (flow mapping) as the field, which the strict
# reader above does not, so without this they read as unmarked and ship (security review,
# 2026-10-16). A false hit fails closed: the file is reported, never shipped as public.
_VISIBILITY_CLAIM_RE = re.compile(r"""(?<![\w-])["']?visibility["']?\s*:""", re.I)
# Text files a public skill ships beside its markdown, read for links to private files.
_LINKING_SUFFIXES = (".md", ".py", ".js", ".mjs", ".json", ".txt", ".yaml", ".yml", ".toml", ".sh", ".ps1")


def visibility_of(text: str) -> str | None:
    """The frontmatter ``visibility`` value as written ('' when the key is blank), or None
    when the file has no frontmatter or no such key. A leading BOM is ignored."""
    fm = _FM_BLOCK_RE.match(text.lstrip("\ufeff"))
    if not fm:
        return None
    m = _VISIBILITY_RE.search(fm.group(1))
    return m.group(1).strip().strip("'\"") if m else None


def _mark_problem(text: str, vis: str | None) -> str | None:
    """Why a file's mark cannot be trusted, or None: more than one ``visibility`` line
    (the reader takes the first, YAML the last), or a ``visibility`` line the reader
    did not see (so the file would silently read as unmarked)."""
    claims = len(_VISIBILITY_CLAIM_RE.findall(text.lstrip("\ufeff")))   # anywhere: a mark low down still counts
    if claims > 1:
        return "more than one `visibility:` line"
    if claims and vis is None:
        return "a `visibility:` line outside a frontmatter block the release can read"
    return None


@dataclass
class SkillVisibility:
    """What one skills tree says about itself, as repo-relative POSIX paths under its prefix."""
    private_skills: list[str]       # whole skill dirs: <prefix>/<slug>
    private_files: list[str]        # single files inside public skills
    problems: list[str]             # unmarked skills, unknown values, unreadable marks, public links to private files


def _link_text(text: str) -> str:
    """Link-shaped text normalised for matching: backslashes as slashes, %-escapes decoded."""
    from urllib.parse import unquote

    return unquote(text.replace("\\", "/"))


# Containers that hold skills nobody uses any more. No SKILL.md of their own; they never ship.
RETIRED_SKILL_DIRS = frozenset({"_retired"})


def skill_visibility(skills_root: Path, *, slugs: Iterable[str] | None = None,
                     exclude: re.Pattern | None = None, prefix: str = "skills",
                     private_names: Iterable[str] = (),
                     private_paths: Iterable[str] = ()) -> SkillVisibility:
    """Read every skill under ``skills_root`` (or only ``slugs``; by default every dir, dot
    dirs included). A skill dir without a SKILL.md is a problem: it would ship
    with nothing saying it may. Only markdown can be marked private; any other file ships
    with its skill.

    A public file that still names a private file's path, or a path into a private
    skill, is a problem too: in the public tree it is a dead link. Text inside
    ``exclude`` blocks (the release's public-exclude pattern) does not count. A
    private skill's bare name does not count here: descriptions say "use
    creative-mv-director", and the release-gate test holds body mentions.

    ``prefix`` is the tree's repo-relative path (``skills``, ``.claude/skills``,
    ``.agents/skills``, ``.agent-bus/skills``): every path reported starts with it.
    A retired-skills container (``_retired``) is reported as private whole.
    ``private_names`` are skills private in another tree, and ``private_paths``
    skill-relative files (``<slug>/references/x.md``) private in another tree: a path
    to either is a dead link here too. Use :func:`skill_trees_visibility` to read every
    tree at once."""
    pre = prefix.strip("/")
    out = SkillVisibility([], [], [])
    public_files: list[tuple[str, str, Path]] = []
    names = sorted(slugs) if slugs is not None else sorted(
        p.name for p in skills_root.iterdir() if p.is_dir())   # dot dirs too: a skipped dir ships unread
    for slug in names:
        d = skills_root / slug
        sk = d / "SKILL.md"
        if slug in RETIRED_SKILL_DIRS:
            out.private_skills.append(f"{pre}/{slug}")
            continue
        if not sk.is_file():
            out.problems.append(f"{pre}/{slug}: no SKILL.md to declare its visibility")
            continue
        sk_text = sk.read_text(encoding="utf-8", errors="replace")
        vis = visibility_of(sk_text)
        if (why := _mark_problem(sk_text, vis)):
            out.problems.append(f"{pre}/{slug}/SKILL.md: {why}")
            continue
        if vis not in SKILL_VISIBILITIES:
            out.problems.append(f"{pre}/{slug}/SKILL.md: " + (
                "no `visibility:` in its frontmatter (public or private)" if vis is None
                else f"visibility {vis!r} is not public or private"))
            continue
        if vis == "private":
            out.private_skills.append(f"{pre}/{slug}")
            continue
        for f in sorted(p for p in d.rglob("*") if p.is_file() and p.suffix.lower() in _LINKING_SUFFIXES):
            if f == sk or "__pycache__" in f.parts:
                continue
            rel = f"{pre}/{slug}/{f.relative_to(d).as_posix()}"
            if f.suffix.lower() != ".md":
                public_files.append((slug, rel, f))
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
            fvis = visibility_of(text)
            if (why := _mark_problem(text, fvis)):
                out.problems.append(f"{rel}: {why}")
                continue
            if fvis is None or fvis == "public":
                public_files.append((slug, rel, f))
            elif fvis == "private":
                out.private_files.append(rel)
            else:
                out.problems.append(f"{rel}: visibility {fvis!r} is not public or private")
        public_files.append((slug, f"{pre}/{slug}/SKILL.md", sk))
    for slug, rel, f in sorted(public_files):
        text = f.read_text(encoding="utf-8", errors="replace")
        text = _link_text(exclude.sub("", text) if exclude is not None else text)
        here = rel.rsplit("/", 1)[0]
        own = f"{pre}/{slug}/"
        targets = [p[len(own):] for p in out.private_files if p.startswith(own)]
        targets += [p[len(pre) + 1:] for p in out.private_files]
        # a link from the same folder needs only the file name
        targets += [p.rsplit("/", 1)[1] for p in out.private_files if p.rsplit("/", 1)[0] == here]
        # files private in another tree: by skill-relative path, and from inside the same skill
        for p in private_paths:
            targets.append(p)
            if p.startswith(f"{slug}/"):
                targets.append(p[len(slug) + 1:])
        # a path INTO a private skill: from any tree (`.claude/skills/x/`) or a sibling (`../x/`).
        # Not a bare `x/`: `apps/_retired/` is not the retired-skills container.
        for name in {p[len(pre) + 1:] for p in out.private_skills} | set(private_names):
            targets += [f"skills/{name}/", f"../{name}/"]
        hits = sorted({t for t in targets if t in text})
        if hits:
            out.problems.append(f"{rel}: public text links to private {', '.join(hits)} "
                                "(wrap it in a public-exclude block)")
    return out


# Whole trees of retired skills, outside the four skill trees, that never ship.
RETIRED_SKILL_TREES = (".agents/skills-retired",)


def skill_trees_visibility(root: Path, *, slugs_by_tree: dict[str, Iterable[str]] | None = None,
                           exclude: re.Pattern | None = None) -> SkillVisibility:
    """Every skill tree under ``root`` read as one: the mirrors hold the same skills, so a
    skill private in any tree is private in all of them. A copy that says otherwise is a
    problem (the release would ship that copy whole), and a path into a skill private in
    any tree is a dead link in every tree. ``slugs_by_tree`` limits each tree to the
    slugs git tracks; a tree missing from it is read in full."""
    trees = [t for t in SKILL_TREES if (root / t).is_dir()]

    def slugs_of(tree):
        return None if slugs_by_tree is None or tree not in slugs_by_tree else slugs_by_tree[tree]

    first = {t: skill_visibility(root / t, slugs=slugs_of(t), prefix=t) for t in trees}
    names = {p.rsplit("/", 1)[1] for v in first.values() for p in v.private_skills} - RETIRED_SKILL_DIRS
    # single private files, by skill-relative path: `<slug>/references/x.md`
    paths = {p[len(t) + 1:] for t, v in first.items() for p in v.private_files}
    out = SkillVisibility([], [], [])
    for t in trees:
        vis = skill_visibility(root / t, slugs=slugs_of(t), exclude=exclude, prefix=t,
                               private_names=names, private_paths=paths)
        out.problems += vis.problems
        out.private_skills += vis.private_skills
        out.private_files += vis.private_files
        marked_private = {p.rsplit("/", 1)[1] for p in vis.private_skills}
        for slug in sorted(names - marked_private):
            if (root / t / slug).is_dir():
                out.problems.append(f"{t}/{slug}/SKILL.md: says public, but another tree marks "
                                    f"{slug} private; mark every copy alike")
        own_files = {p[len(t) + 1:] for p in vis.private_files}
        for rel in sorted(paths - own_files):
            if rel.split("/", 1)[0] not in names and (root / t / rel).is_file():
                out.problems.append(f"{t}/{rel}: not marked private, but another tree marks this "
                                    "file private; mark every copy alike")
    out.private_skills += [t for t in RETIRED_SKILL_TREES if (root / t).is_dir()]
    return out
