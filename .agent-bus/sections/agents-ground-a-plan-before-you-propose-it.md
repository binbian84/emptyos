

Plans from non-Claude agents have repeatedly asserted file-level claims that a 30-second read refutes — a streak counter called an "orchestration loop", a "2+ consumers" threshold where the consumers were four different shapes, a "could be simplified" where the change would silently drop features. Run this pass before writing any plan (it is the non-Claude form of CLAUDE.md § Repo Evaluation + `.claude/rules/deep-research.md`):

1. **Closed-verdict check (borrows).** Before proposing to borrow from any external repo/library, run `python scripts/check_borrow_verdict.py <repo-or-library-name>` (greps `docs/OPEN-SOURCE-BORROWING-PLAN.md` + `docs/DEFERRED-WORK.md`; **exit 1 = a verdict already exists, STOP and read it**; exit 0 = clear to evaluate). Do not re-derive a closed verdict. (Two revisions of the same Prefect plan were re-derived against a verdict that already existed.)
2. **Read the file you cite — don't grep-and-assume.** Every "X is a consumer of pattern Y", "X already exists / doesn't exist", and "X could be simplified" claim requires **opening X and confirming it**. A `grep` hit is a lead, not a fact — `while True` is not "an orchestration loop".
3. **State what's lost.** A "could be simplified / replaced by Z" claim is invalid until you name what the current code does that Z drops (per-stage `weight`, `stop_after` preview, `RunBudget`, cross-stage state, …). If you can't name it, you haven't read it.
4. **Anti-abstraction gate.** Before proposing a new `sdk/` module or decorator layer, read CLAUDE.md rule 9 + the relevant `.claude/rules/*.md` (e.g. `staged-pipeline.md`). A second API over an existing primitive is drift, not reuse. The floor is **two real, same-shape consumers, proven by reading them** — not asserted.
5. **Grade your claims.** Mark each load-bearing claim in the plan `read-verified` or `unverified`. An `unverified` claim is a question for the user, not a finding to act on.

### Session plans: sizing and coordination

When using `eos-session-board` to plan a bounded problem, read the track brief
and `.claude/rules/session-plans.md` first, and size every row by its § Sizing
a task: one deliverable and its verification per row, discovery split from the
build that depends on it, never a token cutoff. A problem of roughly three or
more ordered tasks becomes a `{vault}/10_Projects/emptyos/log/_plans/<slug>.md`
plan in that rule's format, with each row kept on one line. Replace the
promoted brief threads with `Tracked as plan [[<slug>]] T1–Tn`, then run
`python scripts/check_plan_staleness.py`. Smaller jobs and exploratory work
stay on the track.

The board coordinates sessions; it does not start or stop them.
`eos-session-board dispatch` lists claimable rows and which sessions to open,
`eos-session-resume` claims one row, and `eos-session-wrapup` closes it or
releases it back to `queued`. The user opens every session, and a session ends
by running wrapup. When suggesting a session:

- Read the plan's `active` rows first. Several sessions may hold different
  rows of one plan, but two on one track can collide at commit, so say so.
  Dispatch skips only tracks a session acted on inside its live window, not a
  track whose holder is idle or whose claim carries a date alone.
- Codex sessions don't count toward the four-session cap, so name any Codex
  work still running.
- Stamp a claim with the `session: #<sid8>` line the Codex SessionStart hook
  prints (`.codex/hooks.json`) when it is in context. Codex asks the user to
  trust a new project hook once; until then, and in an older worktree, there
  is no line, and a date-only claim never shows its holder as live.

Do not invent a second session ledger or task schema.
