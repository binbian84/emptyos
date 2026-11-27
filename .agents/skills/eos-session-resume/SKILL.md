---
name: eos-session-resume
visibility: public
description: Resume an EmptyOS session from where a previous track left off. Reads the per-track brief index at `{vault}/10_Projects/emptyos/log/_next/_index.md` (written by `/eos-session-wrapup` Step 5) and the chosen track's brief + most recent dated devlog, verifies referenced files still exist, then briefs the user with the recommended starting move. Use at the start of a fresh conversation when the user says "resume", "continue", "where did we leave off", "next session", "what's next", or simply pastes `/eos-session-resume`. Accepts an optional track slug — `/eos-session-resume career` opens the career brief; bare `/eos-session-resume` lists all active tracks and picks the most recently touched (or asks). Plain words are an intake — `/eos-session-resume 接着做 cable-drum 的图` matches them to a plan row, track or project, binds the session to it (or asks, or proposes new work), and says how to undo. NOT for closing a session out (use eos-session-wrapup) and NOT for a personal-life week (use eos-week-review).
---

# EmptyOS Session Resume

Cold-start the next session with the previous session's context intact. The companion skill to `/eos-session-wrapup` Step 6 — wrapup writes per-track briefs, this skill reads + acts on them.

## When to Use

- First turn of a fresh conversation in `D:\emptyos`
- User says "resume", "continue", "where did we leave off", "what's next", "next session"
- User invokes `/eos-session-resume` (optionally with a track slug: `/eos-session-resume career`)
- User invokes it with plain words saying what they want to do (`/eos-session-resume 微信聊天导出`): the intake, Step 1a

## Process

### Step 0: Session-start probe (plans + bus + CI)

Three read-only checks, run first because all feed decisions later in this skill.
One `Bash` call — they are independent:

```bash
python scripts/check_plan_staleness.py --json; python -m emptyos bus ripple --dry-run
gh run list --branch main --limit 30 --json workflowName,conclusion,status,createdAt --jq '[.[] | select(.status=="completed")] | if length == 0 then "no completed runs" else (group_by(.workflowName) | map(max_by(.createdAt)) | map(select(.conclusion != "success" and .conclusion != "skipped" and .conclusion != "neutral")) | if length == 0 then "green" else (map("\(.workflowName): \(.conclusion) (\(.createdAt[:10]))") | join(", ")) end) end'
```

**The `gh` line** prints `green`, or each workflow whose latest completed run
on `main` did not succeed (`cancelled` included: it means a timeout here; see
`/preflight` § 1b). No output means the probe did not run, not green. A red
`main` **leads the Step 6 briefing**, ahead of even a claimed plan task, as the
recommended first move. Until it is fixed no session can tell its own breakage
from what was already there, which is where the "pre-existing failure" reports
come from (`.claude/rules/testing.md` § Red main stops the line). Measured
2026-10-12: `Tests` red from 10-08, first on a stale `docs/TIERS.md`, then from
10-09 on four unguarded imports that aborted collection, which also hid the
docs step and took `Dogfood` red with it.

**`check_plan_staleness.py`** — reports, per plan: a stale row claim, a claim
that disagrees with its row, unresolvable `depends_on`, dependency cycles, and a
plan whose tasks are all closed but which never moved to `_plans/done/`.
Exit 0 = clean. This runs *before* Step 1 on purpose: `stale_claim` is exactly
the judgment Step 1 case 1 asks you to make by hand ("is this claimed row's
session still working, or did it die mid-task?"). Let the scanner answer it — a
claim dated today is live, one dated last week is not.

**`eos bus ripple --dry-run`** — exit 0 = `.agent-bus/` and the native
`.claude/` files agree; exit 1 = drift, meaning a spawned CLI would read a
different set of rules than this session does.

Both are **read-only and advisory**. Do not act on either without the user:

- **Never run `eos bus ripple` for real from this skill.** Ripple writes the
  *native* files FROM the store, so against a stale store its "changes" are
  deletions of rules that are fine. This has already been caught once — a
  dry-run proposed removing seven skill directories that had simply never been
  imported. Report the drift; `eos bus import` (the safe direction, native →
  store) is the user's call.
- **Never clear a stale claim silently.** Surface it and ask, per Step 1.

Skip silently when a check cannot run (no vault configured, `_plans/` absent,
command missing, `gh` unauthenticated or offline) — a fresh clone is healthy, not
broken. Carry all three results into the Step 6 briefing; if clean, one line each
is enough.

### Step 1: Check for an open session plan (bounded work claims a task)

Before touching the track index, glob:

```
{vault}/10_Projects/emptyos/log/_plans/*.md
```

A **session plan** is a bounded problem decomposed into ordered session-sized
tasks. If any plan is open, it takes precedence over free-form track selection —
its whole point is that the next task is already decided. Full contract:
`.claude/rules/session-plans.md`.

For each plan read the frontmatter (`plan`, `problem`, `track`) and the
`## Tasks` table, then:

1. **An `active` row is held by another session** — its `session` cell reads
   `YYYY-MM-DD #sid8`. Do NOT claim into that row; claims are per row, so other
   rows of the same plan stay claimable. Is the holder still running? Run
   `python scripts/session_board.py --json` — a live transcript whose id starts
   with that sid8 is the holder. The board only lists transcripts touched in
   the last `--live-minutes` (default 120), so an absent holder may just be
   idle — widen the window before concluding anything. A stale claim with no
   holder even then means a session died mid-task (or its conversation was
   `/clear`ed, which starts a new id): surface it and ask. **Never silently
   steal a claim.**
   A legacy frontmatter `active_task` counts as a claim on the row it names.
2. **Otherwise** → select the first task with `status: queued` whose every
   `depends_on` id is `done`. That is this session's task. The arguments narrow
   the search, and a narrowed search never falls back to another plan:
   - `/eos-session-resume <track> <plan>:<id>` (what `session_board.py
     dispatch` prints) → claim **exactly that row** if it is `queued` with its
     dependencies `done`; if it is not claimable any more (claimed meanwhile,
     done, blocked, deps open), say so and stop — never substitute another row.
   - `/eos-session-resume <track>` → only plans whose frontmatter `track` is
     that slug. None claimable → no claim; carry on with the track brief.
   - A row tagged `[decision-Bin]` / `[blocked-human]` is not claimed by the
     default pick; claim one only when named explicitly as above.
   - **Plain words** (defined at the top of Step 1a) → no default pick
     here; Step 1a decides.
3. **A `queued` row is not proof nobody is working.** A session started
   before the claim discipline reaches it (or one that skipped this skill)
   carries no marker, and `check_plan_staleness.py` can only see claims that
   exist. An `in-progress` row parses as `active` and is held (case 1). Before
   claiming a `queued` task whose track was touched **today** in the index,
   check the **write
   frontier**: mtimes on the artifacts that task produces (for ingest, digest
   files under `30_Resources/conversations/`; generally, the task's output
   dir). Files minutes old = a live unclaimed session; do not claim, surface
   it and ask. Caught live 2026-08-07: two sessions independently picked the
   same five records and the unclaimed one's writes landed one minute ahead
   (`feedback_claim_check_write_frontier`).
4. **Claim it before doing any work**: flip that row's `status` to `active` and
   write its `session` cell as `YYYY-MM-DD #sid8` — today's date and the
   `session: #<sid8>` line the SessionStart hook printed into context (after a
   compaction, the refresh hook prints it again). No `session: #…` line in
   context → write the date alone, never a placeholder. Edit only that row; never rewrite the file, since other sessions
   may be claiming other rows of it. Do **not** write `active_task`.
   The claim must land *before* the work starts — a vault file has no lock, so writing it after is
   the same read-check-then-act bug the plan tables themselves often describe.
5. If a plan has **no claimable task** (all `done`, or every remaining one is
   `blocked` / dependency-gated) → say so and recommend the close-out move: move
   a fully-done plan to `_plans/done/`, or surface what the `blocked` rows need
   from Kevin.

Then continue to Step 2 for the track brief that gives the *narrative* context
(the plan names its `track`). Plans carry the task; briefs carry the story — read
both.

**If no plan is open** → skip to Step 2 unchanged. Plans are for bounded
multi-task problems; unbounded work is track-driven, which is the existing and
still-correct default.

### Step 1a: Intake — the arguments are plain words

Bin opens a session and says what he wants; this step binds the session to the
task it continues, or to new work, so a crash before wrapup still leaves a
trail. **Binding is bookkeeping and reversible; starting work is not.** The
two are decided separately: bind generously, start only on a clean bind
(step 9).

**What counts as plain words.** The arguments are *not* plain words when they
are (a) a track slug (a file `_next/<slug>.md` exists), alone or followed by one
`<plan>:<id>`-shaped token (`name:` then a row id such as `T3`, `S2`, `M2.6`),
or (b) a single `<plan>:<id>`-shaped token, read as `<that plan's track>
<plan>:<id>`. Those go through Step 1 item 2, including when the plan or row no
longer exists: say so and stop, never substitute. Everything else is plain
words. `cable-drum 的图` is plain words even though it starts with a slug, and
`match` binds it to that slug. If the words are a question rather than work
("what is a sheath loss?"), answer it and bind nothing.

**Storage does not change.** A binding is a plan-row claim, or an edit to
`_next/<track>.md`, plus the billing tag. There is no intake store, and plan
rows never enter the task app. **One claim at a time:** if this session's
`#sid8` already stamps an `active` row anywhere in `_plans/`, close or release
it before claiming another, or ask.

1. **Match.** `python scripts/session_board.py match "<the words>" --json --limit 30`
   → `data.verdict` ∈ `confident` / `unsure` / `new`, `data.pick` (the winner
   when confident), `data.groups` (the top 3 group names), `data.candidates`
   (each with `kind`, `project`, `track`, `plan`, `row`, `title`, `why`,
   `note`, `command`, `group`, `quotes_sentence`). The script ranks; you judge.
2. **Judge the pick by its subject, not its shared words.** A row or brief
   that *quotes* the sentence matches every word of it, whether or not it is
   about it. Often it is (a command or name retyped from that track); sometimes
   it is not (a test fixture, an example, a note about intake itself). `match`
   flags such a candidate `quotes_sentence: true` and does not call it
   `confident`, but keeps its rank, so it can still come out on top. When the
   top candidate quotes the sentence, it stays the first option in step 4 and
   is never bound unasked; when its subject looks like a fixture or an
   example, say so in its description. A `confident` pick whose subject is
   not the subject of the words is `unsure` all the same (step 4).
3. **A named row is read, not guessed.** When the words name a plan *and* a
   row (`<plan> T3`, `<plan> 的 S2`), read that row in that plan's table. If
   it is anything but claimable (`active`, `done`, blocked, a dependency still
   open, missing), say so and stop, as the colon form does in Step 1. A row
   id with no plan named (`T7` alone) names nothing: many plans share ids.
4. **Unsure → `AskUserQuestion`.** One option per name in `data.groups`, each
   built from the first candidate in `data.candidates` with that `group`
   (label = track or `plan:row`, description = title + `why`), plus **New
   work**, in the script's order. No option is marked recommended, whatever
   made the verdict `unsure`: options the script could not separate, more
   than one group named, a top candidate that may only quote the sentence
   (`quotes_sentence`; its `why` says so, and that is a reason to ask, not
   evidence against it), or your own demotion in step 2. Bin's choice then
   goes through step 5 like a confident pick.
5. **Find the row, then apply the row rules.** For the chosen candidate,
   look for a plan row that covers the words: the pick itself, a row in its
   group, or an open row of any plan whose `track` is the chosen track (read
   those plans' tables). With one, the row rules decide; with none, the
   chosen track is bound with a stub (step 7). The row rules:
   - claimable and untagged → claim it exactly as Step 1 items 3–4 (write
     frontier, then the row edit).
   - tagged `[blocked-human]` / `[decision-Kevin]` → claim it only if the
     words name it outright; otherwise ask. Either way the work waits for
     Bin (step 9).
   - `waits on …` (a dependency still open) → do not bind it. Ask: the
     dependency, another candidate, or new work.
   - `claimed by … no live session` → never take it silently: ask (take over
     the stale claim / another candidate / new work).
   - `active` with a live holder → it is another session's. Say so and stop.

   Where the chosen candidate is not a row:
   - `track` → the track. A note `a session is on it now` goes into the bound
     line: two sessions now share one brief, and the later wrapup will
     overwrite whatever the earlier one wrote there.
   - `project` → its track when it owns exactly one; several → pick the one
     whose `purpose` covers the words, else ask; none → new work under that
     project (step 6).
   - `unhandled-session` → its track, and lead with its `command` (step 9).
     One with no track (it was never bound) names nothing to bind: ask. One
     with several (its `tests.remembered.briefs` in `check`; the candidate
     shows only the first) → the one whose purpose covers the words, else ask.
6. **New work** (verdict `new`, or Bin picked it):
   - **New work never duplicates a row.** If an existing row covers it (one
     step 5 found and asked about, say), that row's rules decide; a fresh
     row is never appended beside it to get round a dependency or a claim.
   - Read the projects (`python scripts/session_board.py --json` →
     `data.projects.rows`: `id`, `goal`, `tracks`, `plans`) and pick the one
     whose goal covers the work. Several fit → ask.
   - **A project fits, and one of its plans covers the work as a
     session-sized task** → append a `queued` row (next free id, `depends_on`
     `—`) as a single-row edit after re-reading the file, then claim it.
   - **A project fits, no plan covers it** → add
     `- **[open-code] <the words>** (#sid8, YYYY-MM-DD)` under `## Open threads`
     in its track's brief, plus the stub. A project with no track gets one:
     first an unowned track about the same subject (one that appeared in the
     same match, such as visa-docs for visa-track) is adopted rather than a
     second track started; ask when that is not clear. If none fits and
     `_next/<project-id>.md` already exists, that brief **is** its track:
     adopt it (below), never write over it. Otherwise create it (frontmatter
     `type: next-session-brief`, `track`, `purpose`, `written`,
     `last_session`, `last_session_title`; then `## Where things stand`
     holding the stub and `## Open threads` holding the thread) and adopt it.
     An id that is not kebab-case (spaces, capitals) is not a slug: ask Bin
     for one. Wrapup adds the `_index.md` row.
   - **No project fits → propose one and wait.** A new project is Bin's scope
     call, so nothing is created before his OK. Propose: id (kebab-case),
     `area` from the `###` headings under `## Areas` in
     `{vault}/30_Resources/EmptyOS/projects/areas.md` (a closed vocabulary),
     `start` today, a `deadline`, and a `## Goal` saying what done means. On
     OK: `POST /projects/api/create` with `{name: <the id>, goal, area, start,
     deadline}` (the route derives the id from `name`; bearer token and
     `127.0.0.1`: `.claude/rules/environment.md` § Probing the daemon from
     Python). Check the body for `error`, use the **returned** `id` from then
     on, and give it a track as above. Bin may instead say "no project, just
     a track": then the new brief only, unowned.
   - **Adopt.** When the bound track has no owning project (no project lists
     it in `tracks:`) and a project clearly owns its subject (it appeared in
     the same match, or Bin chose it), add the slug to that project's
     `tracks:` in `10_Projects/<id>/<id>.md` (block-style list, re-read just
     before) and say so in the bound line. No clear owner → leave it
     unowned; never guess.
7. **Stub.** On any bind that is not a row claim, make the first bullet of
   `## Where things stand` in the track's brief
   `- #<sid8> started YYYY-MM-DD HH:MM — <the words, ≤100 chars>`. Brief with
   no such section → the stub goes on the line after its `#` title. Time:
   `date +%H:%M` (Bash) or `Get-Date -Format HH:mm` (PowerShell). Use the
   Edit tool where there is one: the board's live lane reads Edit/Write
   targets and a typed `/eos-session-resume <slug>`, and intake words rarely
   carry the second (`session_board.py::_names`); `check` also finds the
   `#<sid8>` in the brief. Wrapup's rewrite of the brief replaces the stub.
   No `session: #…` line in context → the stub without the sid, and skip
   step 8.
8. **Billing tag.**
   `python scripts/project_cost.py --tag-only --session <sid8> --track <track>`.
   A non-zero exit (daemon down, old code) is one line in the briefing and
   never blocks the bind. Tagging again overwrites, so a re-pick just
   re-tags, and wrapup's own tag corrects a bind that was never re-picked.
   The sid8 is the one the hook printed, for Claude and Codex alike: billing
   reads a Codex sid8 as its thread id's last 8 characters
   (`usage_ingest.session_matches`). A long Codex thread that continued into
   further rollout files is billed per file, so its tag covers only the
   first file's usage.
9. **Clean or not, then say it.** Run
   `python scripts/session_board.py check --json --hours 336` (14 days) and
   keep the **other** sessions (sid not yours) whose
   `tests.remembered.briefs` lists the bound track (that list includes the
   tracks of rows they claimed, when the track has a brief) and that are
   either still running (`tests.ended.running`) or in any state but ✅: a
   live session on the same work, a crashed one that left work behind, or
   one whose edits cannot be read (Codex shows ⚠️ until plan S6). For a row
   claim, a running session whose `tests.ended.holds` names a *different*
   row does not count: parallel rows are what per-row claims are for. The
   bind is **clean** only when it is
   a claim on an untagged claimable row or a track stub, no such session
   exists, the brief is not older than 14 days (Step 3's rule), and the work
   asked is neither irreversible nor external (a deploy, an outbound
   message). A clean bind starts on Bin's words after the briefing (Step 7);
   anything else waits for him, with those sessions named. Never resume
   another transcript yourself: a crashed session's `offer` is for Bin's own
   terminal. A crash Bin says is handled clears once a brief newer than its
   last work carries its `#sid8` (how `check` decides it was remembered):
   add `- #<sid8> handled YYYY-MM-DD — <one line>` to that track's brief.

   The bound line: `Bound to <plan:row | track> (<project>) — say 不对 to release.`
   On **不对**, undo only what this intake wrote: a claimed row back to its
   exact previous `status` and `session` cell (empty for a row that was
   `queued`; the old holder's stamp for a taken-over stale claim); the stub
   line removed; an appended row or thread removed; an adopted `tracks:`
   entry removed. A brief this intake created stays and is named (deleting
   a file needs Bin's OK for that file). The billing tag is re-tagged by a
   re-pick; with nothing re-picked, put back the track this conversation was
   tagged with before (`--tag-only`), or remove it with
   `python scripts/project_cost.py --untag --session <sid8>` when there was
   none. A project created on Bin's OK stays (deleting needs its own OK). The work
   itself was what Bin asked whichever task it was filed under, so 不对 moves
   the bookkeeping, never the edits. Then ask again: the other groups plus
   New work.

Then continue at Step 4 with the bound track (Steps 2–3 are decided). A
brand-new track has no dated log or brief to verify: go straight to Step 6.

### Step 2: Read the index

```
{vault}/10_Projects/emptyos/log/_next/_index.md
```

The index lists every active track with its `last_touched` date and the file containing its brief. Tracks are parallel work threads — `em-engines`, `career`, `publish-site`, etc. — so multiple briefs can coexist without one wrapup clobbering another.

**If the index doesn't exist** but the legacy single-slot file does (`{vault}/10_Projects/emptyos/log/_next.md`), fall back to reading that and tell the user the per-track structure hasn't been migrated yet.

**If neither exists** → tell the user no brief was written by the last wrapup and ask how they'd like to start. Do NOT invent context.

### Step 3: Pick a track

Three cases:

1. **User passed a track slug** (`/eos-session-resume career`) → open `_next/<slug>.md` directly.
2. **Bare `/eos-session-resume`** with one track in the index → open it.
3. **Bare `/eos-session-resume`** with multiple tracks → list them sorted by `last_touched` desc, with each track's `last_session_title` as a one-liner. Default to the most recently touched, but offer the alternatives so the user can redirect:

   ```
   Active tracks:
     1. em-engines (touched 2026-05-02) — EM Roadmap Phase A + GitHub Reuse Sweep
     2. career (touched 2026-05-01) — Outreach log + career strategy capture

   Defaulting to em-engines (most recent). Reply with a number or track name to switch.
   ```

   Wait for confirmation before reading a brief in the multi-track case unless auto mode is on AND the most recent track is unambiguous.

If the chosen brief is older than 14 days → flag it ("brief is stale — N days old") and confirm before acting on its recommended move.

### Step 4: Read the dated log it points to

The brief's `last_session` frontmatter field names a date. Read `{vault}/10_Projects/emptyos/log/<date>.md` for fuller context — open threads in the brief are usually 1-line distillations of richer items in the dated log.

If the dated log is missing → still proceed using the brief alone, but note it.

### Step 5: Verify the brief is still actionable

The brief was written N hours/days ago. State may have moved. Before acting on it:

- For each file path mentioned in the brief (recommended starting move, TODO markers): check the file exists with `Read` or `Glob`. If a referenced file has been moved, deleted, or renamed since the brief was written, flag it.
- Run `git log --oneline --since="<last_session date>" --no-merges` to see if anything has been committed since the brief was written. If yes, those commits may have already advanced one of the open threads — possibly within a *different* track that ran wrapup later.
- Run `git status --short` to see if there are uncommitted changes — they're either work-in-progress on the recommended move or unrelated drift from a parallel track.
- If the brief has a `## Working-tree snapshot` section, diff its contents against current `git status --short`. Files in the snapshot but no longer in status = committed since wrapup (good — fold into the commit summary). Files in status but not the snapshot = drift from another track or post-wrapup work (flag — these aren't covered by the brief's recommendations and may entangle the recommended starting move). A clean snapshot with a dirty current status is the load-bearing signal that the recommended commit shape no longer matches the diff.

This is a **read-only** verification pass. Don't fix discrepancies yet — surface them in Step 6.

### Step 6: Brief the user

Output a tight summary in this shape (keep it under 20 lines unless there's real complexity):

When Step 0 found `main` red, the briefing's first line is
`CI on main is red: <workflows>. Recommended first move: make it green.`.
Next, a crashed session found by Step 1a step 9, with its `offer`.
Then, when a plan task was claimed, in Step 1 or by the Step 1a intake, the
claim — it is the session's single deliverable and everything else is context.
After an intake, add its bound line with the 不对 undo beneath, then any
adoption or created project. An intake that bound a track (a stub, no claim)
puts its bound line where the claim would go:

```
Claimed <plan-slug> · <task-id>: <task text>
  (task N of M; deps satisfied: <ids or none>)

This session does only that. Anything else found gets appended as a new task row.
```

Then the track context:

```
Resuming track <slug> from <last_session date> — <session title>.

Where things stood: <one paraphrased sentence from "Where things stand">

Open threads:
  1. <thread 1>
  2. <thread 2>
  ...

Recommended starting move: <verbatim from brief>

Verification:
  - <files exist / files moved / commits since>
  - <any uncommitted changes>
  - <stale-brief warning if applicable>
  - <other tracks active, in case the user wants to switch>

Want me to start with the recommended move, or pick a different thread / switch tracks?
```

If the recommended move references files that no longer exist, lead with that — don't bury it. Demote the recommendation and ask the user to redirect.

### Step 7: Wait for user direction

Don't auto-execute the recommended move, even in auto mode. The brief is from yesterday's Claude — the user gets to confirm or redirect now. Once the user says "go" / "yes" / "start there" / picks a different thread, proceed normally.

**Intake exception:** after a Step 1a bind, Bin's own words are the
direction: start on what he asked (not the brief's recommended move) right
after the briefing, but only on a bind Step 1a step 9 calls clean and when
verification here found no blocker. Anything else waits for Bin, including a
proposed project waiting on his OK.

**Exception:** if auto mode is active AND the user invoked `/eos-session-resume <track>` with an explicit track slug AND the verification pass found zero blocking discrepancies, you MAY proceed directly to the recommended move after the briefing. Still print the briefing first so the user can interrupt.

## Output Format

Be terse. The user is reading this to remember context, not learn new things. Don't restate what's in the brief — paraphrase and verify. Lead with the most concrete actionable info, end with a single question.

## Edge Cases

- **Empty index**: only `_index.md` with no track files → tell the user the index exists but no track briefs have been written; suggest reading the most recent dated log instead.
- **Index points to missing track file**: e.g. `career.md` listed but the file was deleted. Skip that row, surface it as a warning, fall through to other tracks.
- **Brief points to a deleted file**: flag it prominently, ask if the work was completed and the file removed intentionally, or if something went wrong.
- **Commits in the diff that don't belong to the chosen track**: that's normal — another track ran wrapup on a different day. Don't treat them as discrepancies for *this* track.
- **User pastes the brief content directly into the chat**: skip Steps 2–3 and use the pasted content. Still do Steps 5+.
- **Legacy `_next.md` still present alongside `_next/`**: prefer the new structure; flag the stale single-slot file and offer to remove it.

## Vault Connection

This skill requires vault connection. Check `.claude/vault-connection.json` first.

## Relationship to Other Systems

- **Session plans** (`_plans/*.md`, `.claude/rules/session-plans.md`): carry the *task* (bounded, ordered, one per session). Track briefs carry the *story* (unbounded, prose). This skill claims a plan task in Step 1 and `/eos-session-wrapup` closes it. Plans take precedence when open — the next task is already decided, so there's nothing to choose.
- **Intake (Step 1a)**: `scripts/session_board.py match` ranks, `scripts/project_cost.py --tag-only` tags; `scripts/session_board.py check` reads the same binding back as ✅ ⚠️ ❌.
- **`/eos-session-wrapup` Step 6**: writes the chosen track's `_next/<track>.md` and refreshes its row in `_index.md`. Without that step the brief doesn't exist.
- **Dated session logs** (`YYYY-MM-DD.md`): the source of truth for session detail. The brief is the on-deck card.
- **`git log` / `git status`**: authoritative state. Always trust these over the brief if they conflict.
- **Memory system**: persistent preferences and facts. Briefs are per-track per-session context; memory is across-session context. Both apply at session start.
