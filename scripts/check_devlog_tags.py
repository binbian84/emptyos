#!/usr/bin/env python3
"""Does a devlog carry a tag that some app reads as a note type?

A tag names a note's type (CLAUDE.md § Vault Data Layer, "Soft schema"): the
countdown app lists every note tagged `countdown`, KB every note tagged `kb`.
A devlog that uses such a word as a topic tag is filed as that type. Three
measured cases (2026-11-10): the 2026-08-30 devlog, tagged `countdown`, was
listed by the countdown app as an untitled countdown, which the timeline then
drew; the Sheet app listed two devlogs as spreadsheets; Cable Pulling listed
four as projects. The devlog template already says topics go under `apps:`, not
`tags:`; this script is the check behind that sentence.

The type tags are read from the code, not a list. Four ways an app claims one:

  vault_query(tags=[...])        BaseApp.vault_query
  <index>.find(tags=[...])       VaultIndex.find
  vault_project_list(tag=...)    BaseApp.vault_project_list
  tag / extra_tags               on a class deriving from a `...Library` base

A name (`TAG`, `cls.TAG`, `_shared.RUNBOOK_TAG`, a list constant passed as
`tags=TAGS`) resolves to the string constants bound to that name anywhere in the
same app. A reference that resolves to nothing (a loop variable, a parameter, a
computed tag) is counted as unresolved and reported, never dropped silently. A
devlog tag matches a type tag exactly or as a sub-tag (`kb/notes` is `kb`),
the way VaultIndex.find reads tags.

Usage:
  python scripts/check_devlog_tags.py <devlog.md> [...]    # after writing one
  python scripts/check_devlog_tags.py --all                # every dated devlog
  python scripts/check_devlog_tags.py --all --json

Exit codes: 0 = no collision (or `--all` with no vault configured: skipped),
1 = a devlog carries a type tag, 2 = nothing was checked (no type tags found in
the code, `--all` found no dated devlog, or a named file is missing).
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))
from emptyos.frontmatter import parse_frontmatter  # noqa: E402  (stdlib-only)
from scanner_lib import emit_json, envelope  # noqa: E402

CODE_ROOTS = ("apps", "emptyos", "plugins")
SKIP_DIRS = {"_retired", "__pycache__", "node_modules", ".git"}
# The template's own tags (report-templates.md § Step 4): a devlog IS a dev-log.
DEVLOG_TAGS = frozenset({"emptyos", "dev-log"})
LOG_SUBDIR = "10_Projects/emptyos/log"
_DATED = re.compile(r"^\d{4}-\d{2}-\d{2}\.md$")
_TAGS_KW = {"vault_query": "tags", "find": "tags", "vault_project_list": "tag"}


def _scope(path: Path, root: Path) -> Path:
    """The app (or plugin) directory a file belongs to, else the file itself."""
    for parent in path.parents:
        if parent == root:
            break
        if (parent / "manifest.toml").exists() or (parent / "plugin.toml").exists():
            return parent
    return path


def _py_files(root: Path):
    for top in CODE_ROOTS:
        base = root / top
        if not base.is_dir():
            continue
        for p in base.rglob("*.py"):
            if not SKIP_DIRS.intersection(p.relative_to(root).parts):
                yield p


def _strings(value: ast.expr) -> set[str]:
    """A string constant, or a list/tuple/set of them; else nothing."""
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return {value.value}
    if isinstance(value, (ast.List, ast.Tuple, ast.Set)) and value.elts and all(
        isinstance(e, ast.Constant) and isinstance(e.value, str) for e in value.elts
    ):
        return {e.value for e in value.elts}
    return set()


def _assigns(body: list[ast.stmt]):
    for node in body:
        if isinstance(node, ast.Assign):
            yield node, node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            yield node, [node.target], node.value


def _str_bindings(tree: ast.Module) -> dict[str, set[str]]:
    """name -> string constants bound to it at module or class level."""
    out: dict[str, set[str]] = {}
    bodies = [tree.body] + [n.body for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    for body in bodies:
        for _, targets, value in _assigns(body):
            found = _strings(value)
            for t in targets:
                if found and isinstance(t, ast.Name):
                    out.setdefault(t.id, set()).update(found)
    return out


def _name_of(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _query_sites(tree: ast.Module):
    """(line, expr) for every tag reference an app finds its notes by."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _name_of(node.func) in _TAGS_KW:
            want = _TAGS_KW[_name_of(node.func)]
            for kw in node.keywords:
                if kw.arg != want:
                    continue
                v = kw.value
                if isinstance(v, ast.Constant) and v.value is None:
                    continue  # tags=None: no tag filter at all
                if want == "tags" and isinstance(v, (ast.List, ast.Tuple, ast.Set)):
                    for el in v.elts:
                        yield node.lineno, el
                else:
                    yield node.lineno, v  # a name, a list constant, or a computed value
        elif isinstance(node, ast.ClassDef) and any(
            (_name_of(b) or "").endswith("Library") for b in node.bases
        ):
            for stmt, targets, value in _assigns(node.body):
                names = {t.id for t in targets if isinstance(t, ast.Name)}
                if "tag" in names:
                    yield stmt.lineno, value
                elif "extra_tags" in names and isinstance(value, (ast.List, ast.Tuple, ast.Set)):
                    for el in value.elts:
                        yield stmt.lineno, el


def type_tags(root: Path | None = None) -> dict:
    """{"tags": {tag: [where, ...]}, "refs": n, "unresolved": [...], "unparsed": [...]}."""
    root = root or REPO
    trees: dict[Path, ast.Module] = {}
    unparsed: list[str] = []
    for p in _py_files(root):
        try:
            trees[p] = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        except (SyntaxError, UnicodeDecodeError, ValueError) as e:
            unparsed.append(f"{p.relative_to(root).as_posix()}: {type(e).__name__}")

    scope_bindings: dict[Path, dict[str, set[str]]] = {}
    for p, tree in trees.items():
        bucket = scope_bindings.setdefault(_scope(p, root), {})
        for name, vals in _str_bindings(tree).items():
            bucket.setdefault(name, set()).update(vals)

    tags: dict[str, list[str]] = {}
    unresolved: list[str] = []
    refs = 0
    for p, tree in trees.items():
        rel = p.relative_to(root).as_posix()
        bindings = scope_bindings[_scope(p, root)]
        for line, el in _query_sites(tree):
            refs += 1
            where = f"{rel}:{line}"
            found = _strings(el) or bindings.get(_name_of(el) or "", set())
            if not found:
                unresolved.append(f"{where}: {ast.unparse(el)}")
            for t in found:
                if t:
                    tags.setdefault(t, []).append(where)
    return {"tags": {t: sorted(set(w)) for t, w in sorted(tags.items())},
            "refs": refs, "unresolved": sorted(unresolved), "unparsed": sorted(unparsed)}


def note_tags(text: str) -> list[str]:
    fm = parse_frontmatter(text)
    raw = fm.get("tags") or []
    if isinstance(raw, str):
        raw = [t.strip() for t in raw.split(",")]
    if not isinstance(raw, list):
        raw = [raw]
    return [str(t).strip() for t in raw if str(t).strip()]


def _type_of(tag: str, types: dict[str, list[str]]) -> str | None:
    """The type tag `tag` is, or falls under as a sub-tag (`kb/notes` -> `kb`)."""
    parts = tag.split("/")
    for i in range(len(parts), 0, -1):
        head = "/".join(parts[:i])
        if head in types:
            return head
    return None


def collisions(text: str, types: dict[str, list[str]]) -> list[dict]:
    out = []
    for t in note_tags(text):
        head = _type_of(t, types)
        if head and head not in DEVLOG_TAGS:
            out.append({"tag": t, "read_by": types[head]})
    return out


def devlog_dir(root: Path | None = None) -> Path | None:
    """The vault's devlog folder, or None when no vault is configured here."""
    cfg_path = (root or REPO) / "emptyos.toml"
    try:
        notes = tomllib.loads(cfg_path.read_text(encoding="utf-8"))["notes"]["path"]
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError):
        return None
    d = Path(notes) / LOG_SUBDIR
    return d if d.is_dir() else None


def _stop(msg: str, code: str, as_json: bool, exit_code: int, data=None) -> int:
    """Report a run that checked nothing; JSON mode still prints one envelope."""
    if as_json:
        print(json.dumps(envelope(exit_code == 0, code, msg, data)))
    else:
        print(f"check_devlog_tags: {msg}", file=sys.stderr if exit_code else sys.stdout)
    return exit_code


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("paths", nargs="*", help="devlog notes to check")
    ap.add_argument("--all", action="store_true", help="check every dated devlog in the vault")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not args.paths and not args.all:
        ap.error("name a devlog, or pass --all")

    scan = type_tags()
    if not scan["tags"]:
        return _stop("found no type tags in the code; refusing to call anything clean",
                     "error", args.json, 2)

    items = [(p, Path(p)) for p in args.paths]
    if args.all:
        logs = devlog_dir()
        if logs is None:
            return _stop("skipped: no vault devlog folder configured here", "ok", args.json, 0)
        dated = sorted(p for p in logs.iterdir() if _DATED.match(p.name))
        if not dated:
            return _stop(f"no dated devlog in {logs}", "not_found", args.json, 2)
        items += [(p.name, p) for p in dated]
    missing = [label for label, p in items if not p.is_file()]
    if missing:
        return _stop(f"no such file: {', '.join(missing)}", "not_found", args.json, 2)

    hits = {}
    for label, p in items:
        found = collisions(p.read_text(encoding="utf-8"), scan["tags"])
        if found:
            hits[label] = found

    summary = (f"{len(items)} devlog(s), {len(hits)} with a type tag; "
               f"{len(scan['tags'])} type tags from {scan['refs']} tag references "
               f"({len(scan['unresolved'])} unresolved, {len(scan['unparsed'])} files unparsed)")
    if args.json:
        return emit_json(not hits, "drift" if hits else "ok", summary,
                         {"collisions": hits, "unresolved": scan["unresolved"],
                          "unparsed": scan["unparsed"]})
    for label, found in hits.items():
        for h in found:
            more = f" (+{len(h['read_by']) - 1} more)" if len(h["read_by"]) > 1 else ""
            print(f"{label}: tag '{h['tag']}' is a note type, read by {h['read_by'][0]}{more}"
                  " — move it under apps: or drop it")
    print(summary)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
