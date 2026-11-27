#!/usr/bin/env python3
"""Keep the Codex user skill store (`~/.codex/skills`) in step with the Claude
one (`~/.claude/skills`), without ever overwriting an edit made on the Codex side.

Both stores hold the same product skills (`creative-*`, `life-*`, `tool-*`,
`vault-*`, `dev-*`): Claude Code loads one, Codex the other. Nothing kept them in
step. Measured 2026-11-28: all 48 shared skills differed, most because the Codex
copies were 3-13 weeks old (written before renames, `visibility:` marks and new
sections), and one (`vault-obsidian-format`) because Codex had improved its own
copy the day before. A blind copy in either direction loses work.

The Codex copy is the Claude copy rewritten for Codex (`codex_form`):
  - home-store paths (`~/.claude/skills/`, and the absolute home spelling)
    point at `~/.codex/skills/`; repo `.claude/skills` paths stay, Codex reads
    those too;
  - SKILL.md frontmatter keeps only the keys Codex's skill validator allows
    (`name`, `description`, `license`, `allowed-tools`, `metadata`;
    `.system/skill-creator/scripts/quick_validate.py`), so `visibility:` and
    `vault_sync:` are dropped, and the `description:` line carries no `<` or `>`,
    which the validator also refuses;
  - `<!-- claude-only -->` blocks are dropped and `<!-- codex-only -->` blocks
    unwrapped, so a step that differs by tool is written once, both ways, in
    the Claude copy.

Each file of each skill is put in one state:
  in-step       the copies agree once both are in one spelling (`compare_form`)
  stale         the Codex copy is exactly some EARLIER Claude version (history
                from the vault's git repo, which holds the Claude store). Safe
                to update.
  codex-edited  anything else: a line added, removed or reordered on the Codex
                side. Never written; merge it into the Claude copy by hand, then
                `--apply --take-claude <skill>`.
  missing       the file (or the whole skill) exists in the Claude store only.

A skill is a directory holding a top-level SKILL.md; `synced/` (the desktop
app's bucket of built-in skills), hidden and `_` entries are not skills
(`.system/` is Codex's own). Never compared: dotfiles at any depth (`.env`
holds secrets), `__pycache__`, `*-memory.md` sidecars, and the runtime state
files a skill's scripts write (`usage.json`, `cache.json`). Reported, never
written: a skill or a file in the Codex store only.

Usage:
    python scripts/sync_codex_skills.py            # report (exit 1 if not all in step)
    python scripts/sync_codex_skills.py --apply    # write stale + missing files
    python scripts/sync_codex_skills.py --json

`--apply` first copies every Codex file it is about to replace to
`~/.codex/skills-backup/<timestamp>/`, outside the store so Codex does not load
it. Pure file I/O plus `git` on the vault; no kernel import.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scanner_lib import emit_json  # noqa: E402

HOME = Path.home()
CLAUDE_STORE = HOME / ".claude" / "skills"
CODEX_STORE = HOME / ".codex" / "skills"
BACKUP_ROOT = HOME / ".codex" / "skills-backup"
SKIP_PARTS = {"__pycache__", ".pytest_cache"}
# Files a skill's own scripts write next to themselves: per-machine state, never content.
RUNTIME_FILES = {"usage.json", "cache.json"}
# Not a skill: the desktop app's bucket of synced built-in skills.
NOT_SKILLS = {"synced"}
# Codex's validator refuses any other top-level frontmatter key
# (`.system/skill-creator/scripts/quick_validate.py`, `allowed_properties`).
CODEX_KEYS = {"name", "description", "license", "allowed-tools", "metadata"}
DESCRIPTION = re.compile(r"^(description:[^\n]*)$", re.MULTILINE)
FRONTMATTER = re.compile(r"\A(﻿?---\r?\n)(.*?)(\r?\n---[ \t]*(?:\r?\n|\Z))", re.S)
TOP_KEY = re.compile(r"^([A-Za-z0-9_-]+):")


def _drop_keys(text: str) -> str:
    """SKILL.md frontmatter without the top-level keys Codex refuses (each with
    its indented continuation lines). Claude-side keys such as `visibility:` and
    `vault_sync:` are repo bookkeeping that Codex has no use for."""
    m = FRONTMATTER.match(text)
    if not m:
        return text
    kept, dropping = [], False
    for line in m.group(2).splitlines(keepends=True):
        key = TOP_KEY.match(line)
        if key:
            dropping = key.group(1) not in CODEX_KEYS
        elif line.strip() and not line[0].isspace():
            dropping = False
        if not dropping:
            kept.append(line)
    body = "".join(kept).rstrip("\r\n")
    return m.group(1) + body + m.group(3) + text[m.end():]


def _home_forms(tree: str) -> list[str]:
    """Spellings of the home store: `~/`, the absolute home with forward
    slashes, and with backslashes."""
    home = str(HOME).replace("\\", "/")
    return [f"~/{tree}/skills", f"{home}/{tree}/skills",
            f"{home}/{tree}/skills".replace("/", "\\")]


def _rewrite_home(text: str) -> str:
    """Home-store paths point at the Codex store, slash-terminated or not
    (`~/.claude/skills` closing a sentence), never inside a longer name."""
    for src, dst in zip(_home_forms(".claude"), _home_forms(".codex")):
        text = re.sub(re.escape(src) + r"(?![\w-]|\.\w)", lambda _m, d=dst: d, text)
    return text


def _strip_angles(text: str) -> str:
    return DESCRIPTION.sub(lambda m: m.group(1).replace("<", "").replace(">", ""),
                           text, count=1)


CLAUDE_ONLY = re.compile(r"[ \t]*<!-- claude-only -->.*?<!-- /claude-only -->[ \t]*\n?", re.S)
CODEX_MARK = re.compile(r"[ \t]*<!-- /?codex-only -->[ \t]*\n?")


def codex_form(text: str, rel: str) -> str:
    """The Claude copy of a file as Codex should hold it: `claude-only` blocks
    dropped and `codex-only` blocks unwrapped (a step that differs by tool is
    written once, both ways, in the Claude copy); home-store paths point at the
    Codex store (repo `.claude/skills` paths are left alone, Codex reads them
    too); and the description carries no angle brackets."""
    text = _rewrite_home(CODEX_MARK.sub("", CLAUDE_ONLY.sub("", text)))
    return _strip_angles(_drop_keys(text)) if rel == "SKILL.md" else text


def compare_form(text: str, rel: str) -> str:
    """Both sides in one spelling for classification only. An older conversion
    rewrote every `.claude/skills/` to `.codex/skills/`, so path spelling alone
    must not make a line look like a Codex edit; Claude-only frontmatter keys
    are dropped on both sides for the same reason."""
    text = CODEX_MARK.sub("", CLAUDE_ONLY.sub("", text))
    text = text.replace(".codex/skills", ".claude/skills").replace(
        ".codex\\skills", ".claude\\skills")
    return _norm(_strip_angles(_drop_keys(text)) if rel == "SKILL.md" else text)


def _norm(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def _skills(store: Path) -> set[str]:
    if not store.is_dir():
        return set()
    return {p.name for p in store.iterdir()
            if p.is_dir() and not p.name.startswith((".", "_"))
            and p.name not in NOT_SKILLS and (p / "SKILL.md").is_file()}


def _files(skill_dir: Path) -> list[str]:
    """Content files of a skill: no dotfile or dot-dir at any depth (`.env`
    holds a secret), no caches, no living-memory sidecars, no runtime state."""
    out = []
    for p in skill_dir.rglob("*"):
        rel = p.relative_to(skill_dir)
        if (p.is_file() and not SKIP_PARTS.intersection(rel.parts)
                and not any(part.startswith(".") for part in rel.parts)
                and not p.name.endswith("-memory.md") and p.name not in RUNTIME_FILES):
            out.append(rel.as_posix())
    return sorted(out)


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None  # binary: compared as bytes


def history(claude_file: Path) -> list[str]:
    """Earlier versions of a Claude-store file from the vault's git repo, newest
    first; [] when the store is not in a repo or git cannot answer."""
    real = claude_file.resolve()
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=real.parent,
                             capture_output=True, text=True, check=True).stdout.strip()
        rel = real.relative_to(Path(top).resolve()).as_posix()
        shas = subprocess.run(["git", "log", "--format=%H", "--", rel], cwd=top,
                              capture_output=True, text=True, check=True).stdout.split()
        out = []
        for sha in shas:
            r = subprocess.run(["git", "show", f"{sha}:{rel}"], cwd=top, capture_output=True)
            if r.returncode == 0:
                out.append(r.stdout.decode("utf-8", errors="replace"))
        return out
    except (subprocess.CalledProcessError, ValueError, OSError):
        return []


def classify(claude_file: Path, codex_file: Path, rel: str, hist=history) -> str:
    if not codex_file.exists():
        return "missing"
    c_text, x_text = _read(claude_file), _read(codex_file)
    if c_text is None or x_text is None:
        same = claude_file.read_bytes() == codex_file.read_bytes()
        return "in-step" if same else "codex-edited"
    if _norm(codex_form(c_text, rel)) == _norm(x_text):
        return "in-step"
    have = compare_form(x_text, rel)
    if have == compare_form(c_text, rel):
        return "in-step"  # differs only in spelling the next write normalises
    # Stale only when the Codex copy IS some earlier Claude version. Anything
    # else — a line added, removed or reordered — may be a Codex edit, and a
    # removal is invisible to any line-membership test.
    past = {compare_form(t, rel) for t in hist(claude_file)}
    return "stale" if have in past else "codex-edited"


def scan(claude_store: Path = CLAUDE_STORE, codex_store: Path = CODEX_STORE,
         hist=history) -> dict:
    c_skills, x_skills = _skills(claude_store), _skills(codex_store)
    files: list[dict] = []
    codex_files: list[str] = []
    for skill in sorted(c_skills):
        c_dir, x_dir = claude_store / skill, codex_store / skill
        c_rels = _files(c_dir)
        for rel in c_rels:
            state = classify(c_dir / rel, x_dir / rel, rel, hist)
            files.append({"skill": skill, "file": rel, "state": state})
        if x_dir.is_dir():
            codex_files += [f"{skill}/{r}" for r in _files(x_dir) if r not in set(c_rels)]
    counts: dict[str, int] = {}
    for f in files:
        counts[f["state"]] = counts.get(f["state"], 0) + 1
    return {"files": files, "counts": counts,
            "codex_only": sorted(x_skills - c_skills),
            "codex_only_files": codex_files,
            "missing_skills": sorted(c_skills - x_skills)}


def apply(result: dict, claude_store: Path = CLAUDE_STORE,
          codex_store: Path = CODEX_STORE, backup_root: Path = BACKUP_ROOT,
          take_claude: frozenset[str] = frozenset()) -> list[str]:
    """Write stale and missing files, and the codex-edited files of the skills
    named in `take_claude` (after their Codex lines were merged by hand)."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    written = []
    for f in result["files"]:
        if not (f["state"] in ("stale", "missing")
                or (f["state"] == "codex-edited" and f["skill"] in take_claude)):
            continue
        src = claude_store / f["skill"] / f["file"]
        dst = codex_store / f["skill"] / f["file"]
        if dst.exists():
            bak = backup_root / stamp / f["skill"] / f["file"]
            bak.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dst, bak)
        dst.parent.mkdir(parents=True, exist_ok=True)
        text = _read(src)
        if text is None:
            shutil.copy2(src, dst)
        else:
            dst.write_text(codex_form(text, f["file"]), encoding="utf-8", newline="")
        written.append(f"{f['skill']}/{f['file']}")
    return written


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true", help="write stale and missing files")
    ap.add_argument("--take-claude", action="append", default=[], metavar="SKILL",
                    help="with --apply: also replace this skill's codex-edited files, "
                         "once their Codex lines are merged into the Claude copy (repeatable)")
    ap.add_argument("--json", action="store_true", help="agent-cli envelope on stdout")
    args = ap.parse_args(argv)
    if args.take_claude and not args.apply:
        ap.error("--take-claude needs --apply")
    if not CLAUDE_STORE.is_dir() or not CODEX_STORE.is_dir():
        msg = "no Claude or Codex user skill store on this machine"
        return emit_json(True, "ok", msg) if args.json else (print(msg) or 0)

    # Pass the module globals explicitly: a default argument is bound at
    # definition, so it would ignore a store pointed elsewhere (as the tests do).
    result = scan(CLAUDE_STORE, CODEX_STORE, hist=history)
    taken = frozenset(args.take_claude)
    written = (apply(result, CLAUDE_STORE, CODEX_STORE, BACKUP_ROOT, take_claude=taken)
               if args.apply else [])
    edited = [f for f in result["files"] if f["state"] == "codex-edited"
              and not (args.apply and f["skill"] in taken)]
    pending = [f for f in result["files"] if f["state"] in ("stale", "missing")]
    left = edited + ([] if args.apply else pending)
    msg = ", ".join(f"{n} {s}" for s, n in sorted(result["counts"].items()))
    if args.apply:
        msg += f"; wrote {len(written)}"
    if args.json:
        result["written"] = written
        return emit_json(not left, "ok" if not left else "drift", msg, result)
    for f in edited:
        print(f"  codex-edited  {f['skill']}/{f['file']}  (merge into the Claude copy by hand)")
    if not args.apply:
        for f in pending:
            print(f"  {f['state']:12}  {f['skill']}/{f['file']}")
    if result["codex_only"]:
        print(f"  in the Codex store only: {', '.join(result['codex_only'])}")
    for rel in result["codex_only_files"]:
        print(f"  codex-only    {rel}  (a file the Claude copy lacks)")
    if written:
        print(f"  wrote {len(written)} file(s); backups under {BACKUP_ROOT}")
    print(("DRIFT: " if left else "OK: ") + msg)
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
