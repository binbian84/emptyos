---
name: eos-adversarial-review
visibility: public
description: Pre-commit hostile review — spawn subagents that assume the staged diff is WRONG and hunt six named defect classes. Runs between /eos-simplify and the commit. Use when the user says "adversarial review", "hostile review", "review before commit", "/eos-adversarial-review", or whenever you are about to stage and commit meaningful work.
---

# Adversarial Pre-Commit Review

The last gate before a commit. `/eos-simplify` asks "is this idiomatic?"; this
asks **"is this wrong, and can I prove it?"** — from a reviewer who did not
write the code and starts from the assumption that it is defective.

It exists because the defects that survive a normal self-review are exactly the
ones a *self*-review cannot see: a constant that looks plausible, a test that
passes because it is vacuous, a doc sentence that describes intent rather than
code. Those all read fine to the author.

## Where it sits in the loop

CLAUDE.md § EmptyOS Workflow, between **simplify** and **commit**:

```
build -> conform -> walk -> simplify -> ADVERSARIAL REVIEW -> commit -> live-verify
```

Do not run it before `simplify` — let the convention pass clean up the noise
first, so the hostile reviewers spend their attention on substance.

## The brief (verbatim — do not paraphrase when spawning)

> You are a hostile reviewer. You did not write this code and you assume it is
> wrong. Read the diff plus the surrounding files and the design-constraints
> doc. Flag: (a) any numeric constant not traceable to a cited source, (b) any
> hand-rolled UI markup where a shared helper exists, (c) any behavior that
> contradicts a documented constraint, (d) any escaping/quoting in inline event
> handlers, (e) any test whose tolerance is loose enough to pass a broken
> implementation, (f) any claim in docs or commit message not supported by the
> code. Output a numbered findings list with severity and file:line. If clean,
> say CLEAN and nothing else.

## How to run it

1. **Scope.** `git diff --cached` if anything is staged; otherwise the full
   uncommitted set (`git status --short` + `git diff` + every untracked file).
   Untracked files have no diff — the subagent must `cat` them.
2. **Chunk by coherence, not by size.** One subagent per coherent unit (a new
   app + its engine + its tests; a shared-helper extraction + all its migrated
   call sites; a storage change + its tests). Spawn them in ONE message so they
   run concurrently. A chunk that spans unrelated subsystems produces shallow
   findings in both.
3. **Name the design-constraints docs per chunk.** This is the highest-leverage
   part of the prompt and the reviewers cannot guess it. Always CLAUDE.md, plus:

   | Chunk shape | Constraint docs to name |
   |---|---|
   | Engineering calculator | `docs/TRUST-LOOP.md`, `docs/ENGINEERING-APP-WORKFLOW.md`, the app's own `ALGORITHM.md` + `SOURCE-PACK.md` |
   | Frontend / shared bundle | `docs/FRONTEND-DESIGN-LANGUAGE.md`, `.claude/rules/shared-frontend.md`, `app-ui-patterns.md`, `list-card-density.md`, `standalone-distribution.md` (CSP) |
   | Storage / persistence | `.claude/rules/atomic-persistence.md`, `dev-gotchas.md` § async atomicity |
   | Tests | `.claude/rules/testing.md`, `audits.md`, `vault-operator.md` (fixture leak) |
   | Docs / CLAUDE.md / rules | the file being changed, plus `scripts/preflight.py` to check gate-vs-advisory claims |

4. **Tell them to run the read-only scanners** relevant to the chunk and report
   output — `check_onclick_args.py`, `check_route_500.py`, `check_undefined_names.py`,
   `check_helper_bindings.py`, `check_text_tokens.py`, `check-csp-inline.py`,
   `check_engineering_assurance.py`, `check-personal.py`, `check-branding.py`.
   The subagent finds by reading; the scanner finds by construction. Use both.
5. **Forbid mutation explicitly.** "Do NOT fix anything. Do NOT run git
   add/commit/stash/checkout. Read-only analysis plus read-only scanners only."
   A reviewer that starts fixing stops reviewing, and a hostile reviewer editing
   the tree mid-review is how you lose the other session's work.
6. **Demand file:line and a concrete failure**, not a style opinion. Severity
   CRITICAL / HIGH / MEDIUM / LOW. Uncertain findings must say what would settle
   them.

## Sharpening each axis

The six letters are the standing contract; these are the shapes that actually
recur in this repo, and naming them in the prompt raises the hit rate.

- **(a) constants** — the trap is not the *uncited* constant, it is the
  **decoratively cited** one: a number carrying a clause reference that does not
  actually contain that number. Tell the reviewer to verify the citation says
  it, not merely that a citation exists.
- **(b) hand-rolled UI** — the reviewer must grep `eos-components.js` for the
  helper inventory FIRST, or it will accept reinvention it cannot recognise.
- **(c) contradicted constraints** — the highest-value form is a doc claiming a
  check *gates* when `scripts/preflight.py` registers it advisory.
- **(d) escaping** — the two sinks are **inverses**: a hand-written `on*=""`
  needs `EOS_UI.jsArg()` (a bare `JSON.stringify` closes the attribute, and the
  handler then silently never binds — renders fine, does nothing on click, no
  console error), while `EOS_UI.entityCard({onClick})` escapes for you and wants
  the bare `JSON.stringify`. `statCards` `onClick` must be a *function*; a
  string is silently ignored. Never let a reviewer apply one rule to the other
  sink.
- **(e) vacuous tests** — make the reviewer **construct the broken
  implementation that still passes** and name it. Two specific shapes: a golden
  fixture back-filled from the implementation instead of transcribed from the
  published source (self-consistency, not correctness), and a guard tested only
  in the healthy direction. Per `.claude/rules/audits.md`: a scanner at zero
  findings has proved nothing until it has been watched go **red**.
- **(f) doc claims** — check every named file, script, flag, app id, method and
  **count**. A stale line in CLAUDE.md is load-bearing: it loads into every
  session.

## Disposition — the part that is not optional

The review is not done when findings arrive. Every finding ends in exactly one
of two states before the commit:

- **Resolved** — fixed in the tree. Re-run the affected chunk's reviewer if the
  fix was substantial. A finding of the form "this broken version still
  passes" (axis e) is resolved only by a test that goes **red** on exactly
  that broken version: add the test, then add the reviewer's mutation as a row
  in an `eos-mutation-verify` batch and re-run it. A survivor there is a gap
  in the new test, not proof the code is wrong — measured 2026-09-28, where
  the batch's one survivor exposed an ordering accident in the fixture.
- **Waived** — with a **written reason** recorded in the receipt.
  "Pre-existing", "out of scope for this commit", "false positive because X"
  are all legitimate; silence is not.

Then write the receipt so the commit gate opens:

```bash
python scripts/review_receipt.py write --summary "3 findings: 2 fixed, 1 waived" \
    --waive "engines/foo.py:88 - constant is from the vendor datasheet, cited next commit"
```

Record cost and yield too (review-tiering T1; fields are additions, none enters
the key, and a receipt without them still opens the gate). Run
`python scripts/review_receipt.py start` when the review begins; `write` reads
and consumes that clock as `review_minutes`. Add `--class` (one of `state`,
`security`, `money-outbound`, `engineering-calc`, `tests`, `docs`, `personal`,
`other`) and one `--finding KIND:DISPOSITION[:NOTE]` per finding, kind in
`real-defect` / `test-gap` / `style` / `false-alarm`, disposition `fixed` or
`waived` (a waived one needs its note):

```bash
python scripts/review_receipt.py write --summary "3 findings: 2 fixed, 1 waived" \
    --class security --finding real-defect:fixed --finding test-gap:fixed \
    --finding style:waived:rename would churn the diff
```

The receipt is keyed to a **hash of the diff being committed**. Change the diff
after writing it and the gate re-closes — which is the point: a receipt attests
to the bytes that were reviewed, not to the fact that a review once happened.

Committing into the nested `apps/personal` repo? Pass `--repo` so the receipt
keys on that work tree rather than the parent index:

```bash
python scripts/review_receipt.py write --repo apps/personal --summary "..."
```

The gate reads `git -C <dir>` off the command line and keys on the same tree, so
the two agree. Without the flag you would write a receipt for whatever happens
to be staged in the PARENT repo — which opens somebody else's gate on work
nobody reviewed, and still leaves your commit blocked.

Committing from a **scratch worktree** (`git worktree add`)? Same `--repo`, but
run the **main checkout's** script, not the worktree's copy:
`python scripts/review_receipt.py write --repo <worktree> …` from the main repo.
The script treats the checkout it lives in as the default repo, and that
decides two things: where it stores receipts (`<checkout>/data/review/receipts`)
and whether `--repo` is mixed into the key (`_key` adds it only for a
non-default repo). The git hook is shared by every worktree and runs the main
checkout's gate, so only the main checkout's script computes the gate's key and
writes it where the gate looks; copying a worktree-written receipt across would
still miss. Measured 2026-11-13: the worktree's copy wrote `644be334f795`, the
gate asked for `0e445f326093`; the main repo's script wrote the key the gate
wanted.

## The commit gate

Two layers since 2026-10-06:

- **`scripts/precommit_review_gate.py` — git's own pre-commit hook, the one
  that enforces.** It runs inside `git commit`, after all staging, and checks
  the exact index being committed (the temporary one too, for
  `git commit <paths>`), so how the files were staged no longer matters. It
  gates commits made from a Claude Code shell (`CLAUDECODE` set) and leaves the
  user's own terminal untouched. It fails closed when git cannot answer. It
  guards against an accidental unreviewed commit, not a determined one: git
  runs no pre-commit for `cherry-pick`, `revert`, `merge`, `rebase` or `am`, and
  Codex sessions (no `CLAUDECODE`) rely on the PreToolUse layer. Fix-agent's
  claude-cli workers ARE gated (they commit from a Claude shell in a linked
  worktree), so a fix run needs a receipt or a decided exemption. A hook is per clone and never committed: run
  `python scripts/install_review_gate_hook.py` once per clone (it covers this
  repo and `apps/personal`; `--repo <dir>` for any other, such as a fork).
  `/preflight --scope git` reports a clone without it.
- **`scripts/guard_adversarial_review.py` — PreToolUse, the early warning.** It
  reads the command text before the shell runs, explains what to do, and is
  the only gate in a repo where the git hook is not installed. It also refuses
  the shell-side ways around git's hook it can see: `--no-verify` / `-n` in any
  cluster or abbreviation, `core.hooksPath` (inline or set with `git config`),
  and an inline change to the hook's environment (`CLAUDECODE=`,
  `GIT_CONFIG_*`, `EOS_SKIP_REVIEW_GATE`).

The key is over content identity: each changed path with the git blob id it
will be committed as. So a receipt written with `--path` from the worktree
before staging — the way to cover a **brand-new file** — matches the key git
computes at commit time, as long as the bytes committed are the ones reviewed.
If you stage with `git add` and then edit further, write the receipt with no
`--path` (it then keys on the index). The key comes from the work tree the
commit targets, so `git -C apps/personal commit` is gated on the nested index
(add `--repo` when writing that receipt, as above).

Escape hatches, in order of preference: write the receipt (normal path);
`python scripts/review_receipt.py write --waive-all "<reason>"` for a commit
that genuinely does not warrant a review (a typo fix, a revert); or
`EOS_SKIP_REVIEW_GATE=1` for an emergency, set in `.claude/settings.json` →
`env` (which both layers read). Inline on a commit
(`EOS_SKIP_REVIEW_GATE=1 git commit …`) the PreToolUse guard refuses it.

The key leaves out file mode, so a mode-only change, or a commit restoring
bytes reviewed before, reuses that earlier receipt.

## When NOT to run it

- Trivial single-line edits, typo fixes, reverts — use `--waive-all` with the
  reason. Ceremony on a one-liner trains the user to skip the gate on the
  commit that needed it.
- A commit of generated or derived artifacts only (regenerated docs, a lockfile).
- Mid-session checkpoint commits on a scratch branch nobody will merge.
- Before `/eos-simplify` — the ordering is deliberate.

## Cross-references

- `.claude/skills/eos-simplify/SKILL.md` — runs immediately before this.
- `.claude/skills/eos-agent-diff-review/SKILL.md` — the sibling for reviewing
  work *another agent* wrote from a plan; hunts specification loss by executing
  old-vs-new. Reach for that one when the author was Codex or an earlier
  session; this one when the author was you.
- `.claude/rules/audits.md` — false-positive discipline; a hostile reviewer is
  a heuristic and fires on healthy code too. Triage before reporting.
- `CLAUDE.md` § EmptyOS Workflow — where this sits in the loop.
