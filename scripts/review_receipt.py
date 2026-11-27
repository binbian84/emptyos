#!/usr/bin/env python3
"""Write / inspect adversarial-review receipts, keyed to the diff being committed.

A receipt attests that the *specific bytes* about to be committed were put
through the hostile-review brief in `.claude/skills/eos-adversarial-review/`,
and that every finding ended either fixed or waived-with-a-reason. It is NOT a
record that a review once happened — change the diff and the receipt no longer
matches, which is the whole point.

The key is a SHA-256 over each changed path paired with the git blob id it will
be committed with (`staged_key`). Staging another file, or changing a byte of
one, changes the key. A new file named with `--path` is covered before it is
staged. The gate that checks receipts runs inside git as a pre-commit hook
(`scripts/precommit_review_gate.py`), so it sees the exact index being
committed; `scripts/guard_adversarial_review.py` only warns earlier.

Commands
--------
  write   Record a receipt for the current staged diff.
  show    Print the current staged-diff key and whether a receipt matches.

Exit codes: 0 on success; 1 when `show` finds no matching receipt (so the
check is usable as an exit-code signal, per .claude/rules/agent-cli.md).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# One receipt store for every repo the gate covers, always anchored to the
# parent. Nested repos (apps/personal) key into the same directory; collisions
# between them are prevented by mixing the repo identity into the hash below,
# not by giving each repo its own store.
RECEIPT_DIR = REPO / "data" / "review" / "receipts"
# Tests only: the pre-commit gate runs as git's child process, so a test cannot
# monkeypatch the store and would otherwise write into the real one.
if os.environ.get("EOS_REVIEW_RECEIPT_DIR"):
    RECEIPT_DIR = Path(os.environ["EOS_REVIEW_RECEIPT_DIR"])


class GitError(RuntimeError):
    """git could not answer. Never read as "nothing staged"."""


def _git(*args: str, repo: Path | str | None = None, check: bool = False,
         stdin: bytes | None = None) -> str:
    """Run a read-only git command in `repo` (default: this repo).

    `check=False` returns '' on any failure, for callers where "not a repo" is a
    real answer (`toplevel`). The key builders pass `check=True`: there an
    empty answer from a FAILED command reads as an empty change, and the key
    then stops depending on content. Measured 2026-10-06: 700 staged files with
    long paths overflowed Windows' command line, every path keyed as deleted,
    and a receipt for one content opened a commit of another.
    """
    try:
        out = subprocess.run(
            ["git", *args],
            cwd=str(repo or REPO),
            input=stdin,
            capture_output=True,
            timeout=60,
            check=False,
        )
    except Exception as e:
        if check:
            raise GitError(f"git {' '.join(args[:3])}: {e}") from e
        return ""
    if check and out.returncode != 0:
        err = out.stderr.decode("utf-8", errors="replace").strip()[:300]
        raise GitError(f"git {' '.join(args[:3])} failed ({out.returncode}): {err}")
    # Decode defensively: a diff can carry any bytes, and on Windows the
    # console codepage is not utf-8 (CLAUDE.md / .claude/rules/environment.md).
    return out.stdout.decode("utf-8", errors="replace")


def toplevel(start: Path | str | None = None) -> Path:
    """Resolve the work-tree root containing `start`, falling back to REPO.

    Canonicalising to the top level is what keeps `git -C <subdir> commit` and a
    bare `git commit` on the same key: both name one repo, so both must hash
    identically. Only a genuinely DIFFERENT work tree — the nested
    apps/personal repo — should move the key.
    """
    out = _git("rev-parse", "--show-toplevel", repo=start or REPO).strip()
    if not out:
        return REPO
    try:
        p = Path(out).resolve()
    except Exception:
        return REPO
    # Only a real directory may move the key. `git rev-parse` prints nothing on
    # stdout for a non-repo, but a path that survives parsing yet does not exist
    # (a mangled `-C`, git printing something unexpected) must degrade to the
    # previous behaviour rather than mint a key nobody can reproduce.
    return p if p.is_dir() else REPO


def _is_default_repo(repo: Path) -> bool:
    """True when `repo` is this repo, comparing the way the filesystem does."""
    return os.path.normcase(str(repo)) == os.path.normcase(str(REPO))


DELETED = "deleted"


def _z(out: str) -> list[str]:
    return [p for p in out.split("\x00") if p]


_NULL_SHA = "0" * 40


def _index_entries(repo_dir: Path) -> list[tuple[str, str]]:
    """(path, blob id) for every path the INDEX changes against HEAD — what a
    commit will record. Honours `GIT_INDEX_FILE`, which git sets for the
    temporary index of a `git commit <paths>`, so the pre-commit hook sees
    exactly that commit.

    One `--raw` call, with no pathspec: the blob ids come with the names, so a
    commit of any size never builds a command line (see `_git`)."""
    fields = _git("diff", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev",
                  repo=repo_dir, check=True).split("\x00")
    entries = []
    for meta, path in zip(fields[0::2], fields[1::2]):
        parts = meta.lstrip(":").split()
        if len(parts) < 5 or not path:
            continue
        dst, status = parts[3], parts[4]
        entries.append((path, DELETED if status.startswith("D") or dst == _NULL_SHA else dst))
    return sorted(entries)


def _top_relative(paths: list[str], repo_dir: Path) -> list[str]:
    """Paths as git prints them: relative to the work-tree root, forward
    slashes. A `--path` given absolute or as `./x` must match git's own
    listing, or a new file named that way silently drops out of the receipt."""
    out = []
    root = Path(repo_dir).resolve()
    for p in paths:
        q = Path(p)
        if q.is_absolute():
            try:
                p = q.resolve().relative_to(root).as_posix()
            except ValueError:
                p = q.as_posix()
        out.append(p.replace("\\", "/").removeprefix("./"))
    return out


def _worktree_entries(paths: list[str], repo_dir: Path) -> list[tuple[str, str]]:
    """(path, blob id) for what committing these paths from the WORKTREE would
    record: each tracked change under them, plus each path named here that git
    does not track yet — ignored ones included, since `git add -f` commits
    them. An untracked file merely INSIDE a named directory is left out, as
    `git commit <dir>` leaves it out; name it to cover it. Blob ids come from
    `git hash-object`, which applies the same clean filters (eol, attributes)
    `git add` does, so they equal the ids the index will hold."""
    paths = _top_relative(paths, repo_dir)
    has_head = bool(_git("rev-parse", "--verify", "-q", "HEAD", repo=repo_dir))
    if has_head:
        changed = set(_z(_git("diff", "HEAD", "--name-only", "--no-renames", "-z", "--",
                              *paths, repo=repo_dir, check=True)))
    else:   # the first commit: everything the index holds under the paths is new
        changed = set(_z(_git("ls-files", "-z", "--", *paths, repo=repo_dir, check=True)))
    fold = os.path.normcase
    named = {fold(p) for p in paths}
    untracked = _z(_git("ls-files", "--others", "-z", "--", *paths, repo=repo_dir, check=True))
    changed |= {u for u in untracked if fold(u) in named}
    names = sorted(changed)
    present = [p for p in names if (Path(repo_dir) / p).is_file()]
    blobs = {}
    if present:
        # Paths on stdin, not argv, for the same reason as `_index_entries`.
        ids = _git("hash-object", "--stdin-paths", repo=repo_dir, check=True,
                   stdin="\n".join(present).encode("utf-8")).split()
        if len(ids) != len(present):
            raise GitError(f"hash-object returned {len(ids)} ids for {len(present)} files")
        blobs = dict(zip(present, ids))
    return [(p, blobs.get(p, DELETED)) for p in names]


def _key(entries: list[tuple[str, str]], repo_dir: Path) -> str:
    h = hashlib.sha256()
    h.update(b"eos-review-key/2\x00")
    h.update("\n".join(f"{p}\x00{blob}" for p, blob in entries)
             .encode("utf-8", errors="replace"))
    if not _is_default_repo(repo_dir):
        h.update(b"\x00--repo--\x00")
        h.update(os.path.normcase(str(repo_dir)).encode("utf-8", errors="replace"))
    return h.hexdigest()[:12]


def predicted_key(added: list[str], repo: Path | str | None = None) -> tuple[str, list[str]]:
    """The key git's pre-commit hook will compute for `git add <added> && git
    commit`: the index as it is now, with the added paths replaced by their
    worktree content. It equals the receipt `write` records once the paths are
    staged (no `--path`), and the `--path` receipt when nothing else is staged,
    so the early guard and the git hook agree on the same command."""
    repo_dir = toplevel(repo) if repo is not None else REPO
    merged = dict(_index_entries(repo_dir))
    merged.update(_worktree_entries(added, repo_dir))
    entries = sorted(merged.items())
    return _key(entries, repo_dir), [p for p, _ in entries]


def staged_key(
    paths_only: list[str] | None = None,
    repo: Path | str | None = None,
) -> tuple[str, list[str]]:
    """Return (sha256_hex_12, paths) for the change about to be committed.

    The key is over CONTENT IDENTITY: each changed path paired with the git
    blob id it will be committed with (or "deleted"). Version 2, 2026-10-06; it
    replaced a hash of the diff TEXT, which could not tell two binary files
    apart, keyed staged content by worktree bytes, and could not name a new
    file at all. Because both sides are blob ids, a receipt written from the
    worktree (``paths_only``) equals the key git's pre-commit hook computes from
    the index whenever the committed bytes are the reviewed ones — which is what
    lets the gate run inside git (`scripts/precommit_review_gate.py`).

    With ``paths_only``, keys on the WORKTREE content of those paths instead of the
    index. That is not a convenience: CLAUDE.md's parallel-session rule mandates
    `git commit <paths> -F-` with no `git add`, which commits worktree state and
    ignores the index entirely — so an index-keyed gate could be satisfied by a
    receipt for somebody else's staged work while committing something nobody
    reviewed. Found the first time the gate was used for real, 2026-08-28.

    With ``repo``, keys on THAT work tree's diff. `apps/personal` is a nested
    repo the parent gitignores, so a `git -C apps/personal commit` used to be
    gated on whatever happened to be staged in the PARENT index — unrelated
    bytes. That made the nested repo uncommittable whenever a parallel session
    held an unreviewed index, and the two documented escapes were both wrong:
    `--waive-all` would have written a receipt for the parent's key, opening
    somebody else's gate on work nobody reviewed. Found 2026-09-01.

    The repo identity enters the hash for a non-default work tree. Without that
    mixin two repos committing the same bytes at the same paths collide — not
    hypothetical, since the same one-line `.gitignore` addition in both repos
    gives the same blob.

    Not in the key: file MODE. A mode-only change, or a commit that restores
    bytes reviewed once before, therefore reuses that earlier receipt. Kept out
    on purpose: on Windows (`core.fileMode=false`) the worktree has no mode to
    read, and a mode the two sides disagreed on would refuse every new file.

    Raises `GitError` when git cannot answer; a caller must not read that as
    "nothing to commit".
    """
    repo_dir = toplevel(repo) if repo is not None else REPO
    entries = (_worktree_entries(paths_only, repo_dir) if paths_only
               else _index_entries(repo_dir))
    # An empty change means there is nothing to attest to — report no paths so
    # callers take the "let git speak" branch, and a no-op commit is not denied
    # with a message about a review.
    return _key(entries, repo_dir), [p for p, _ in entries]


def receipt_path(key: str) -> Path:
    return RECEIPT_DIR / f"{key}.json"


def load_receipt(key: str) -> dict | None:
    p = receipt_path(key)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        # A corrupt receipt is not a valid receipt. Treat as absent rather than
        # crashing the gate that calls us.
        return None


# --- measurement (review-tiering T1) -----------------------------------------
# Additions only: none of these fields enters the key or is required to open
# the gate. They exist so the cost and yield of a review can be read back later.
CHANGE_CLASSES = ("state", "security", "money-outbound", "engineering-calc",
                  "tests", "docs", "personal", "other")
FINDING_KINDS = ("real-defect", "test-gap", "style", "false-alarm")
FINDING_DISPOSITIONS = ("fixed", "waived")
# A clock older than this was abandoned, not a review that took this long.
MAX_REVIEW_SECONDS = 8 * 3600


def _start_marker(repo_dir: Path) -> Path:
    """Where `start` records when a review began, one marker per work tree."""
    tag = hashlib.sha256(os.path.normcase(str(repo_dir)).encode("utf-8", errors="replace")).hexdigest()[:12]
    return RECEIPT_DIR / "started" / f"{tag}.json"


def cmd_start(args: argparse.Namespace) -> int:
    repo_dir = toplevel(args.repo)
    marker = _start_marker(repo_dir)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"started_at": time.time(), "repo": str(repo_dir)}) + "\n",
                      encoding="utf-8")
    print(f"Review clock started for {repo_dir}")
    return 0


def _review_minutes(repo_dir: Path, now: float) -> float | None:
    """Minutes since `start`, or None when no (readable) marker exists. The
    marker is consumed by `write`, so one review's clock never bleeds into the
    next commit's receipt."""
    marker = _start_marker(repo_dir)
    try:
        started = float(json.loads(marker.read_text(encoding="utf-8"))["started_at"])
    except Exception:
        return None
    age = now - started
    if age < 0 or age > MAX_REVIEW_SECONDS:
        return None   # an abandoned or foreign clock must not read as this review
    return round(age / 60.0, 1)


def parse_finding(text: str) -> dict:
    """`kind:disposition[:note]` -> {kind, disposition, note}. Raises ValueError."""
    parts = text.split(":", 2)
    if len(parts) < 2:
        raise ValueError(f"finding {text!r}: expected kind:disposition[:note]")
    kind, disp = parts[0].strip(), parts[1].strip()
    if kind not in FINDING_KINDS:
        raise ValueError(f"finding kind {kind!r} not one of {', '.join(FINDING_KINDS)}")
    if disp not in FINDING_DISPOSITIONS:
        raise ValueError(f"finding disposition {disp!r} not one of {', '.join(FINDING_DISPOSITIONS)}")
    note = parts[2].strip() if len(parts) == 3 else ""
    if disp == "waived" and not note:
        raise ValueError(f"finding {text!r}: a waived finding needs a written reason")
    return {"kind": kind, "disposition": disp, "note": note}


def cmd_write(args: argparse.Namespace) -> int:
    try:
        findings = [parse_finding(f) for f in (args.finding or [])]
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 1
    key, paths = staged_key(args.path, repo=args.repo)
    if not paths:
        where = f" in {toplevel(args.repo)}" if args.repo else ""
        print(
            f"Nothing is staged{where} — a receipt would attest to an empty diff.\n"
            "Stage the files you intend to commit first, then write the receipt.",
            file=sys.stderr,
        )
        return 1

    waivers = list(args.waive or [])
    if args.waive_all:
        waivers.append(f"ALL — {args.waive_all}")

    summary = args.summary or (args.waive_all and f"waived wholesale: {args.waive_all}")
    if not summary:
        print(
            "--summary is required (or --waive-all with a reason).\n"
            "A receipt with no written disposition is the silence the gate exists "
            "to prevent.",
            file=sys.stderr,
        )
        return 1

    RECEIPT_DIR.mkdir(parents=True, exist_ok=True)
    repo_dir = toplevel(args.repo)
    now = time.time()
    minutes = _review_minutes(repo_dir, now)
    payload = {
        "key": key,
        "written_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "repo": str(repo_dir),
        "staged_paths": paths,
        "summary": summary,
        "waivers": waivers,
        "waived_wholesale": bool(args.waive_all),
        "review_minutes": minutes,
        "change_class": args.change_class or "unclassified",
        "findings": findings,
    }
    receipt_path(key).write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    if minutes is not None:
        try:
            _start_marker(repo_dir).unlink()
        except OSError:
            pass
    print(f"Receipt written: {key}  ({len(paths)} staged path(s))")
    if not args.change_class:
        print("  note: no --class given; the receipt is recorded as 'unclassified'",
              file=sys.stderr)
    if minutes is None:
        print("  note: no review clock (run `review_receipt.py start` when a review begins)",
              file=sys.stderr)
    print(f"  summary: {summary}")
    for w in waivers:
        print(f"  waived:  {w}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    repo_dir = toplevel(args.repo)
    key, paths = staged_key(repo=args.repo)
    if not paths:
        print(f"Nothing staged in {repo_dir}.")
        return 1
    rec = load_receipt(key)
    print(f"repo:            {repo_dir}")
    print(f"staged-diff key: {key}")
    print(f"staged paths:    {len(paths)}")
    for p in paths:
        print(f"  - {p}")
    if rec is None:
        print("\nNO RECEIPT for this diff — the commit gate is CLOSED.")
        return 1
    print(f"\nreceipt: {rec.get('written_at')}")
    print(f"summary: {rec.get('summary')}")
    for w in rec.get("waivers") or []:
        print(f"waived:  {w}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    w = sub.add_parser("write", help="record a receipt for the staged diff")
    w.add_argument("--summary", help="one line: how many findings, how disposed")
    w.add_argument(
        "--waive",
        action="append",
        metavar="TEXT",
        help="a waived finding, as 'file:line - written reason'. Repeatable.",
    )
    w.add_argument(
        "--path",
        action="append",
        metavar="PATH",
        help="key on the worktree diff of these paths instead of the index, for "
             "a `git commit <paths>` that never touches the index. Repeatable.",
    )
    w.add_argument(
        "--waive-all",
        metavar="REASON",
        help="waive the whole review with a reason (typo fix, revert, generated artifacts)",
    )
    w.add_argument(
        "--repo",
        metavar="DIR",
        help="key on the work tree containing DIR instead of this repo, for a "
             "`git -C <dir> commit` into a nested repo such as apps/personal.",
    )
    w.add_argument("--class", dest="change_class", choices=CHANGE_CLASSES,
                   help="what kind of change this is, for measuring review cost per class.")
    w.add_argument("--finding", action="append", metavar="KIND:DISPOSITION[:NOTE]",
                   help=f"one finding: kind in {'/'.join(FINDING_KINDS)}, disposition "
                        f"{'/'.join(FINDING_DISPOSITIONS)}; a waived one needs a note. Repeatable.")
    w.set_defaults(func=cmd_write)

    st = sub.add_parser("start", help="start the review clock for this work tree")
    st.add_argument("--repo", metavar="DIR", help="the work tree containing DIR.")
    st.set_defaults(func=cmd_start)

    s = sub.add_parser("show", help="print the staged key and any matching receipt")
    s.add_argument(
        "--repo",
        metavar="DIR",
        help="inspect the work tree containing DIR instead of this repo.",
    )
    s.set_defaults(func=cmd_show)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
