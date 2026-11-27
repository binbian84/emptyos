---
name: eos-session-wrapup
visibility: public
description: End-of-session housekeeping in sequence — docs-sync (patch CLAUDE.md and derived docs to match the codebase), personal-data + branding leak checks, tag the session's token cost to its track and sort every project by cost (subscription and per-token usage alike), record a dev log so it references accurate numbers, then commit scoped changes (POSIX git -m, parallel-session-safe) + push with upstream tracking, and live-verify against the :9000 daemon. First checks the session is ready to wrap up (Step 0; `check` runs only that). Use at the end of a meaningful development session, or when the user says "can I wrap up", "is this session done", "ready to wrap up", "wrapup", "wrap up", "session done", "devlog", "docs-sync", "sync docs", "commit and push", or "verify it works", or after adding/removing apps or plugins. Distinct from eos-week-review (personal life, not dev work).
---

# EmptyOS Session Wrapup

End-of-session housekeeping: sync docs, check for personal data leaks, rank project cost, then record what happened. Run all steps in sequence — docs-sync first (so CLAUDE.md reflects current state), safety checks second (catch leaks before they persist), project cost before the devlog (so the log carries the session's cost), then devlog (so the log references accurate numbers).

## When to Use

- End of a meaningful development session
- User says "wrapup", "wrap up", "session done", "devlog", "docs-sync", "sync docs"
- User asks "can I wrap up?" / "is this session done?" → `/eos-session-wrapup check` (Step 0 only)
- After adding/removing apps or plugins
- After any session that changed code

## Reference files (read on demand)

`SKILL_DIR` = `D:/emptyos/.claude/skills/eos-session-wrapup/`. The harness loads
only this file; read a sibling with the Read tool when you reach the step that
needs it.

| File | Priority | Read when |
|---|---|---|
| `<SKILL_DIR>/docs-sync-commands.md` | Required for Steps 1, 3.8, 4, 5, 6.5 | Before scanning manifests, gathering session data, or regenerating the site — it holds every command + the CLAUDE.md patch patterns |
| `<SKILL_DIR>/report-templates.md` | Required for every step's output | When writing a step's report, the devlog entry, or the next-session brief body |

---

## Process

### Step 0: Readiness — can this session wrap up at all?

Runs first, every time. `/eos-session-wrapup check` runs **only** this step and
stops: it answers "can I wrap up?" without touching anything.

**Mechanical half — a script.** List every file this session created, edited,
renamed (both sides) or deleted — only yours; a parallel session's dirty files
are not on the list — and run:

```bash
python scripts/wrapup_check.py --paths <file> <file> ...
```

Blockers (exit 1): uncommitted paths in this repo (or `apps/personal`) for
which no commit form has a matching adversarial-review receipt, a named path
git has never seen, a path outside any work tree, a merge-conflict marker.
The gate keys on the index at commit time, so a receipt opens only one way of
committing; the report names which (`git commit <paths>`, `git add <paths> &&
git commit`, or the index as already staged) — Step 7 must commit that way.
Notes: gitignored paths that will not be committed, uncommitted vault files (no
gate there), a clone without the gate hook, the `test_sys_<app>.py` files
covering touched apps, touched tests that still need a red run, daemon-imported
`.py` changes that need a restart before live-verify, unpushed commits.

**Judgment half — answer each in one line, from this conversation:**

1. **Scope.** Did everything the user asked for land? Name each requested
   item and its state. Walk the EmptyOS Workflow loop (build → conform → walk →
   simplify → adversarial review → commit → live-verify) and name any step
   skipped without the user narrowing scope.
2. **Open promises.** Anything said and not done: "I'll fix that next",
   "after this", a TODO left in code this session, a question to the user that
   never got answered.
3. **Tests run.** Which test files actually ran green this session, against
   the script's list of the ones that should have run.
4. **Plan row.** If a `_plans/` row was claimed, can it close, or does it stay
   `active` with a note?

**Verdict, one of three, stated first:**

| Verdict | When | Then |
|---|---|---|
| **Ready** | No blockers, no open scope items | Continue to Step 1 (bare `check` mode: stop and say so) |
| **Not ready — N items** | Blockers or open items the session can finish now | List them, finish them, re-run Step 0. Do not start Step 1 |
| **Stop here, hand off** | Open items too big for this session | Commit only what is reviewed and done, and put every open item in the Step 6 brief as a thread. The wrapup runs; the brief carries the rest |

Never let a wrapup paper over an unfinished item: an open item goes in the
brief by name, never into the devlog as "done".

### Step 1: Docs Sync — Update CLAUDE.md to match reality

Scan the codebase and patch documentation sections that are derived from code.
Read `<SKILL_DIR>/docs-sync-commands.md` §Step 1 for the scan commands, the
`release.toml` tier rules, the public-docs list, and the exact CLAUDE.md patch
patterns. Report per `report-templates.md` §Step 1; if counts already match,
report "no changes needed" and skip patching.

#### Safety rules

- **Never modify manual sections** — only patch lines matching exact count patterns
- **Preserve formatting** — only change numbers, not surrounding text
- Do not commit files that contain secrets

---

### Step 2: Release Safety Check

Run both safety scanners. If violations are found, fix them before proceeding.

```bash
python scripts/check-personal.py
python scripts/check-branding.py
```

**If violations found:** report each (file, line, pattern), fix them — replace
personal data with generic placeholders, branding with generic terms — then
re-run until clean. This ensures no personal information or unwanted branding
leaks into the codebase between releases.

---

### Step 2.5: Name Check — the current name only, never the retired nickname

The user's current name and its spellings live in the user-name **memory**
(and, for Codex, in `~/.codex/AGENTS.md` § Personal name in outward
materials) — deliberately not here: this file is tracked, and a real name in a
tracked file is the leak rule 13 forbids. The old workplace nickname, "Kevin",
is being retired from every current material, including immigration paperwork.
Step 2's scanners only read tracked repo files, so they never see the vault,
where most session text lands.

Scan **every file this session created or edited** — repo, vault and home-dir
config alike:

```bash
grep -n -i -w "kevin" <file> <file> ...
```

Judge each hit:

| Hit | Action |
|---|---|
| Prose, a display name, greeting, signature or byline **written this session** that uses the nickname (alone, possessive, or with the surname) | **Fix** → in vault and outward text, the current name from memory (or 本人); in a **tracked repo file**, "the user" — never the real name |
| A technical identifier — the remote machine's Windows account and its profile path, the GitHub account handle, a working URL | Keep |
| An existing filename or wikilink target (an older CV note, say), an issued record, a verbatim quote of someone else's message | Keep — renaming files is a separate decision |
| The legacy machine tag `[decision-Kevin]` in an older brief or plan | Keep — `scripts/session_board.py` reads it and `[decision-Bin]` alike; new threads use `[decision-Bin]` |

Then, if the session touched tracked repo files, **re-run `python
scripts/check-personal.py` after this step's fixes**: it is the check that
catches a real name, a profile path or a name+surname pair landing in the repo.

Fix only text this session wrote; never bulk-rewrite older notes. If the scan
turns up **older outward material** that still shows the name (a CV, cover
letter, email signature, profile), name it in the Step 9 summary and leave it
for the user.

Report: `Name: CLEAN (N files)` or `Name: 2 fixed (path:line), 3 kept (technical ids)`.

---

### Step 3: Vault Ripple — Propagate facts that changed in this session

A Claude Code session produces three durable outputs: **code** (git + devlog), **behavioral learnings** (auto-memory), and **vault-tracked facts that changed** (this step). Steps 1+2 handle code-side state. This step handles vault-side facts so notes don't go stale silently.

**The ripple is NOT scoped to personal-life domains.** The test for "should this ripple" is **vault footprint**, not "code vs. life." Any durable fact a vault note references can go stale — a career posture *and* a renamed helper a KB `implemented_in:` points at. There are two classes, each with its own mechanism. A session can trigger one, both, or neither.

#### When to run — two fact classes

**Class A — personal-life facts** (career, status, finance, strategy, project, relationship, health). Routed to the `vault-info-ripple` skill (user-global skill — lives in `~/.claude/skills`, not in the repo). Signals:

- Career / posture changes — "switching to X", "stopped pursuing Y", "we decided to leave Z"
- Status changes — "the offer came in", "the interview happened", "RFI is now active", "deadline moved to…"
- Strategic decisions — "we're picking A over B", "dropping the C plan", "the experiment finished"
- Income / finance shifts — new salary number, expense pattern change, financial decision
- Project pivots — "Foo project is dead", "Bar is now the priority", "rebuilding Baz"
- Relationship / health updates — anything the user stated about people, body, energy

**Class B — system/technical facts that vault notes document.** A "pure-code" session routinely lands these, and they make KB / `docs/` / `.claude/rules/` notes silently wrong. This is exactly the gap a personal-life-only ripple misses — **don't skip it because the session was "just code."** Signals:

- A symbol a KB `formula`/`pattern` note's `implemented_in:` points at was **renamed, moved, or removed** (e.g. extracting a helper to the SDK, deleting an inline path).
- A pattern, convention, or approach a KB `lesson`/`pattern`/`concept` note (or a `.claude/rules/*.md` file) **teaches as current** was **superseded** — the note now describes how it *used* to work.
- An app / plugin / capability a vault note names was **retired, renamed, or had its contract changed**.
- A `docs/` page or a `_vault-map.toml` entry references a path / function / flag this session changed.

#### Skip when

Skip only when **no durable fact that any vault note references changed**. Genuinely skippable:

- Pure exploration without commitments ("let's investigate X" without a decision).
- Internal code with **no vault footprint** — a new app's manifest, a private refactor of a path no KB note cites, a UI tweak, a dependency bump, a scanner cleanup.

The discriminator is *vault footprint*: a refactor that renames a symbol a KB note cites HAS one (Class B); a refactor of an uncited internal helper does NOT. If nothing qualifies, **skip silently** — report "Vault Ripple: no fact changes this session, skipped." Do NOT invent fact changes to justify running.

#### How to run — route by class

**Class A → `vault-info-ripple` skill** (user-global skill — lives in `~/.claude/skills`, not in the repo). One-line summary per fact. It scans Bin's personal-life zones for the **old** state, surfaces what's stale, proposes edits, and logs a wellbeing-tagged milestone to today's journal.

```
Skill: vault-info-ripple
Args: <one-line-per-fact summary of what changed>
```

**Class B → KB / docs / rules scan (NOT `vault-info-ripple`).** Its personal journal-milestone + wellbeing-dimension shape is wrong for "renamed a helper." Instead:

1. Run the mechanical KB integrity scanners (commands in `docs-sync-commands.md` §Step 3) — they catch broken claims / links deterministically.
2. For prose that *teaches* the now-changed fact (a `lesson` note describing the old pattern, a rule describing the old convention), targeted-`Explore` over `30_Resources/EmptyOS/kb/`, `docs/`, and `.claude/rules/` for the old name / approach. Surface stale notes with path + 1-line "what's now wrong."
3. **Surface, don't auto-edit.** Present the stale KB / docs / rules notes; the user approves. Same propose-before-apply discipline as `vault-info-ripple` and `.claude/rules/proposed-action.md`. (Note: `.claude/rules/*` are *code-side* docs synced in Step 1's spirit, but a KB `lesson` that teaches a now-dead pattern is a genuine vault fact — flag it here.)

#### Safety

- **Always surface before applying** — both classes propose; the user approves each batch. Wrapup never auto-applies vault edits.
- **One-line summaries, not transcripts** — feed distilled facts, not raw conversation (transcript-shaped is `eos-ai-conversation-ingest`'s job, wrong tool here).
- **Don't double-write to the journal** — Class A logs to today's journal; Step 4 (devlog) writes the project log under `10_Projects/emptyos/log/`. Different files, no conflict. Class B does **not** write a journal milestone (it's not a wellbeing-shaped event).

---

### Step 3.5: Knowledge Capture — record what this session *learned*

Step 3 propagates facts that **changed**. This step captures a fact that is
**new** — a durable lesson the session produced that no note yet holds. Different
question, so a separate step; do not fold it into the ripple's staleness framing.

**Ask once:** did this session produce a transferable fact that outlives the
files it touched?

#### The bar — all three, or it isn't a lesson

1. **Transferable.** It holds beyond this session's files. *"The button was
   misaligned"* is not. *"A rendered-DOM audit must settle animations before
   measuring"* is.
2. **Statable in one sentence.** If you can't, it isn't a lesson yet — it's
   still a story. Write the sentence first; if it comes out as a narrative,
   skip.
3. **Not already held.** Grep the destination before proposing. Restating what
   a rule already says is not capture.

#### Qualifying shapes and where each belongs

| Shape | Destination |
|---|---|
| A **measured result that overturns an assumption** (INT8 beat fp16 3:29 vs 16:44 — paging, not arithmetic) | KB `lesson` note via `vault-note-factory`, **plus** a `.claude/rules/dev-gotchas.md` row if it will bite code again |
| A **defect class that will recur** (a check green because it checks nothing) | `.claude/rules/audits.md` or `dev-gotchas.md`; graduate to a real checker via `eos-graduate-audit` when the signal is mechanical |
| A **build / borrow / build-nothing verdict** | `docs/OPEN-SOURCE-BORROWING-PLAN.md`, **plus** a `docs/DEFERRED-WORK.md` row when it defers a substantive feature, **plus** a `*-borrow-verdict` memory |
| A **domain fact** (a clause's behaviour, a validation anchor, a method) | KB note via `vault-source-digest` / `vault-note-factory` |
| **Guidance about how I should work** (a correction that recurred) | auto-memory, `feedback` type — never the KB |

#### Two ordering constraints

- Runs **before Step 4**, so the devlog can name what was captured.
- If the destination is a **repo file** (`dev-gotchas.md`, a rule, CLAUDE.md,
  `DEFERRED-WORK.md`), the edit must land **before Step 7's commit** — otherwise
  the capture misses the commit and surfaces as an orphan diff next session.

#### Safety

- **Propose, don't write.** Name the candidate, its destination, and the
  one-sentence form; the user approves each. Same discipline as Step 3 and
  `.claude/rules/proposed-action.md`.
- **Skip loudly, and often.** "No durable lesson this session" is the common and
  correct outcome — 4 of 136 devlogs carry one, and that ratio is roughly
  honest. **Do not invent a lesson to justify the step.** A KB accreting a note
  per session is worse than one accreting none.
- **Not a transcript digest.** Same boundary as Step 3: distilled facts only.
  Turning a whole conversation into notes is `eos-ai-conversation-ingest`'s
  job, invoked deliberately, not here.

---

### Step 3.8: Project Cost — tag this session, sort every project by cost

Every wrapup records what this session cost and ranks all projects by cost,
counting token usage whether it was billed per token or covered by a
subscription. The `billing` app owns the numbers (`apps/public/standard/billing/usage_ingest.py`);
this step only feeds it the session's project and reads the ranking back.

1. **Pick the track now** (the rules are in Step 6 § Pick the track; the dated
   log they mention is not written yet at this point, so go by the apps and
   files touched, or ask). Step 6 writes that same track's brief; it does not
   pick again.
2. **Run one command** — `python scripts/project_cost.py --session <sid8>
   --track <track>` (details in `docs-sync-commands.md` §Step 3.8), with the
   sid8 from the `session:` line in context; no sid → drop `--session` and say
   the session went untagged. The script talks to the daemon over HTTP only,
   never through `eos billing` — that CLI boots a local kernel when the daemon
   is down or its call times out (`daemon-handling.md` rule 4). It probes the
   daemon, checks the daemon is running the project-cost code, reads new
   session usage (waiting for the background read to finish), tags the
   session, and prints the table. Non-zero exit = report the line it printed
   (`Cost: daemon offline, skipped`, `… needs restart.bat, skipped`) and move on.
3. **Report** per `report-templates.md` §Step 3.8: this session's tokens and
   API-equivalent cost so far, then the projects month-to-date in the order
   the script prints them — **sorted by API-equivalent + other**.

How to read the figures, so the report says what they are:

- **API-equivalent** = what the tokens would cost at list API prices. For
  subscription use (Claude Code, claude-cli, Codex) this is not money spent;
  it is shown beside the total, never added into it. It (plus other spend) is
  the sort key, because sorting by money alone ranks a few cents of per-call
  spend above heavy subscription work whenever no plan fee is set.
- **Only models with a price count toward it.** Claude models are priced from
  the published list; Codex/OpenAI models have no rate, so their tokens show as
  **unpriced** and add nothing to API-equivalent — a Codex-heavy project ranks
  lower than its usage. Say so when such a project appears; name the unpriced
  tokens, never show them as $0. Add a rate (Billing → Model rates, or
  `POST /billing/api/model-rates`) only when Bin gives one; do not guess.
- **Total** = money for the period: actual per-call spend + fee share + other.
- **Fee share** = each plan's monthly fee, times the share of that month the
  period covers, split across projects by their share of that plan's use. It
  is $0 until the fees are set in Billing ⚙ Settings — say so rather than
  presenting $0 as the cost.
- **Other** = MV ledger credits dated inside the period, converted at the credit
  price when one is set (otherwise named as credits). Ledger rows with no date
  are listed as left out, not guessed into a period.
- **This session's figures are as of now** — the wrapup's own remaining turns
  are not in them yet.
- Sessions before this step existed carry no tag and group by repo (most fall
  under `emptyos`). Do not back-fill tags by guessing which track an old
  session was.

The track tag is a reversible internal write (it can be re-tagged), so it
runs without asking.

---

### Step 4: Dev Log — Record what happened this session

Write a structured session summary to `{vault}/10_Projects/emptyos/log/YYYY-MM-DD.md`.
Gather the data with the commands in `docs-sync-commands.md` §Step 4 (which also
covers the append-don't-overwrite check for multi-session days), then write the
entry using the template + format rules in `report-templates.md` §Step 4.

Keep it brief: 10-25 lines. A record, not a tutorial.

Then check its tags: `python scripts/check_devlog_tags.py <the devlog path>`.
A tag names a note's type, so a topic tag that an app reads as one (`countdown`,
`sheet`, `kb`, …) files the devlog as that kind of note: the countdown app listed
one as an untitled countdown, Sheet listed two as spreadsheets. Exit 1 names
each such tag; move it under `apps:` (or drop it) and re-run until exit 0.

---

### Step 5: Site Sync — Regenerate EmptyOS live site

If the vault is connected and the session changed app/plugin inventory,
capabilities, or system architecture, run the generator + rebuild trigger from
`docs-sync-commands.md` §Step 5. **Do not auto-push** — publishing to
`eos.binbian.net` is a deliberate user action.

If no changes detected → report "Site: up to date, no changes."

---

### Step 5.5: Close the claimed plan task

Skip entirely if this session didn't claim one (no plan was open at resume, or
the work was unbounded track work). Contract: `.claude/rules/session-plans.md`.

A conversation may have run **several claim cycles serially** (claim → close →
claim the next). Close **every** task it claimed, each with its own disposition
and the same `session` stamp. You know which rows those are **by id**, from the
claim you made earlier in this conversation. Before editing a row, confirm its
`session` cell is still the stamp you wrote (your `#sid8`, from the `session:`
line in context, or the date alone if you had none). A row whose stamp is not
yours is another session's; never touch it, even in the same plan. A row that
names this conversation's work but whose claim was lost to `/clear` or
compaction: surface it, don't guess. For each one, find its plan under
`{vault}/10_Projects/emptyos/log/_plans/` and:

1. Set that row's `status: done`, a `disposition`, and its `session` cell to
   `<today> #sid8` (the date alone when there is no sid in context). If the
   plan's legacy frontmatter `active_task` names this row, clear it to `""`.
   Dispositions (from `fix_queue.DISPOSITIONS`): `shipped` (built + landed) ·
   `deferred` (decided later — say where the trigger is recorded) · `declined`
   (decided against — say why) · `dismissed` (turned out unnecessary) · `done`
   (generic).
2. **Release the claim even when the task didn't finish** — set
   `status: active` → `queued`, empty its `session` cell, and append what's left
   to the task cell, so the next session can pick it up. A stale claim blocks
   that task. If the plan still has a legacy frontmatter `active_task` naming
   this row, clear it to `""`. Edit only your rows — other sessions may hold
   other rows of the same file.
3. **Close only the claimed task.** Work that turned out to be a different task
   gets **appended as a new row**, never folded into this one. Silently widening
   the claimed task is how the one-session-one-task constraint dies.
4. If that was the last open task → move the whole file to `_plans/done/<slug>.md`.
   The closed file **is** the record; there's no separate ledger. Say so in the
   report so the user sees the plan finished.

If a `blocked` row's blocker cleared this session, flip it to `queued` and drop
the `[blocked-human]` / `[decision-Bin]` tag (older rows may say `[decision-Kevin]`; both are read).

Report as: `Plan: <slug> · <id> → done (shipped) · N of M tasks closed` — or
`Plan: none claimed`.

---

### Step 6: Next Session Brief — Write a primer for the next conversation

While the session's context is still fresh, write a concise primer the **next** Claude can read to skip the warmup. Briefs are stored **per work track** so parallel tracks (engines, career, publish, infra) can't clobber each other when their wrapups land back-to-back.

```
{vault}/10_Projects/emptyos/log/_next/
  _index.md             ← list of active tracks + last_touched dates
  <track>.md            ← the on-deck card for that track
```

The skill writes/updates **one track's brief** per wrapup, plus the index. Other tracks are never touched. Long-form history lives in dated `YYYY-MM-DD.md` files; per-track briefs are just on-deck cards.

#### Pick the track

Step 3.8 already picked the track (and tagged the session's cost with it);
use that same slug here. The rules for picking it:

Identify which track this session advanced — by tags on the dated log, by the apps/files touched, or by asking the user if ambiguous. Common tracks at time of writing:

- `em-engines` — `engines/` work + cable/lightning/interference/earthing apps
- `career` — jobs app, outreach, applications, interview prep
- `publish-site` — `apps/public/standard/publish/`, `eos.binbian.net` content
- `core-infra` — kernel, SDK, capabilities, runtime, web framework
- `apps-other` — UI work on apps that don't fit the above

If the session straddles two tracks, write to **one** brief (whichever was the primary focus) and mention the secondary in that brief's "Open threads". If a brand-new track is needed, create the file with `track: <slug>` in frontmatter and add a row to `_index.md`. Slugs are kebab-case.

#### The frontmatter contract (`/eos-session-resume` reads these fields)

```yaml
type: next-session-brief
track: <track-slug>
written: <YYYY-MM-DD HH:MM>
last_session: <YYYY-MM-DD>
last_session_title: <Session Title>
threads_cleared: <N>     # open threads from previous brief resolved this session
threads_added: <N>       # new open threads introduced this session
threads_carried: <N>     # open threads still open at end of this session
```

The body (sections + a verbatim `git status --short` **working-tree snapshot**,
which resume diffs to detect drift) and the thread-count sourcing rules are in
`report-templates.md` §Step 6. Lead with concrete state, end with one specific
next move. Pad nothing.

#### Skip conditions

If the session was trivial (typo fix, single-line change, doc-only) write only the frontmatter + a one-line "Where things stand". Don't bulk it up.

If a previous brief exists for **the same track** and the session **didn't actually advance** any of its open threads (e.g. user pivoted to unrelated work *within the same track*), preserve the old recommended starting move alongside the new one — mark it `## Carried over from <date>`. Don't silently drop it.

This carry-over rule applies **only within a track**. If the session worked on a different track entirely, that other track's brief stays untouched at its existing path; nothing to carry over because nothing collided.

---

### Step 6.5: Reminders & Calendar — set what the session left with a date

Step 6 writes open threads for the next **Claude**. This step covers what the
**user** has to do on a date, which a brief cannot deliver: nobody opens a brief
at 9 on Tuesday morning. Runs after Step 6 so the open threads are already
written down.

**Ask once:** did this session leave something the user must do, check, pay or
decide at a known date or time?

| The session left | Set |
|---|---|
| A follow-up the user does on a day ("check the order filled Tuesday morning", "pay by the 28th") | A **reminder** |
| An event at a fixed time and place, or one other people attend (an appointment, an interview, a call) | A **calendar entry**, and a reminder too |
| A thread only the next session can act on, or one with no date | Nothing here — it is already in the Step 6 brief |

#### Before setting anything — read what is already scheduled

`.claude/rules/time-dimension.md`: read the committed future first. List active
reminders (command in `docs-sync-commands.md` §Step 6.5) and look for a vault
task with the same `📅` date. If one already covers the follow-up, report it as
`already set` and add nothing. A recurring vault task (`🔁`) does not ping
anyone, so it does not count as a reminder for a one-off, time-critical check.

#### Reminder — set it

A reminder to the user is internal and reversible (it can be completed or
deleted), so it is set without asking. Command: `docs-sync-commands.md`
§Step 6.5 (HTTP to the daemon, never an import of the app). Give it:

- **Text the user can act on with nothing else open**: the action, then where
  the detail lives. No account number, case number or other identifier that
  logs in anywhere — a reminder is delivered to the vault inbox and can reach
  the phone.
- **A due date and time on the daemon machine's clock** (the user's local time
  when the session runs on that machine), set for when the thing can first be
  done, not when it was promised.
- **Some slack for anything time-critical.** A reminder fires through the
  proactive gate, so quiet hours, the daily cap or the minimum gap can hold it
  for a while (`.claude/rules/proactive-comms.md`). For an event with a start
  time, set the reminder ahead of the start, not at it.
- Daemon offline, token refused, or the reminders app not installed → do not
  retry and do not start anything: list each reminder in the Step 9 summary
  under `not set` so the user can add it, and append the same line to the brief
  Step 6 wrote (re-read the brief first).

#### Calendar — hand over an entry, never write to the calendar

For a calendar entry, produce a pre-filled "add event" link or an `.ics` file
and give it to the user to add. Never create, change or delete an event through
a calendar connector, even when its write tools are listed: the connector is
authorised for reading only, and the user approves each event. Pin the
timezone on a link; write UTC times in an `.ics` and check which side of a
daylight-saving change the date falls on. Do not read the user's calendar to
look for clashes unless asked.

#### Skip when

No dated follow-up for the user → `Reminders: none needed`. Do not invent one
to justify the step, and do not turn every open thread into a reminder: a nudge
that fires for something the user would do anyway teaches them to ignore the
next one (`.claude/rules/proactive-comms.md`).

Report per `report-templates.md` §Step 6.5.

---

### Step 7: Commit & Push — Land this session's code changes

Run only after Steps 1–2 are clean (docs synced, secret + branding scans pass). This formalizes the standing practice "after a wrapup passes, commit the session's work" (memory `feedback_commit_after_wrapup`). The vault steps (3–6) write to the external vault, not the repo, so this commit is just the repo-side code + docs-sync edits.

Commands: `docs-sync-commands.md` §Step 7.

#### Safety — stage ONLY files scoped to this task

A parallel Claude session or Bin may have staged/modified files concurrently. **NEVER `git add -A` / `git add .`** — see `.claude/rules/environment.md` § Parallel-session staging.

- Review `git status --short` first; stage explicitly by path, only what THIS session touched.
- Decline to stage unfamiliar changes that belong to another session — surface them in the report and leave them for their owner. (Tip: if you want Step 6's brief working-tree snapshot to read `(clean)`, run this commit before capturing that snapshot.)
- One logical change per commit; scope the message to exactly what was staged.
- If the push is rejected (remote moved under a parallel session), pull/rebase and retry — **never force-push**.
- Re-confirm `git log --oneline -1` shows YOUR commit at HEAD.

---

### Step 8: Live-Verify — confirm the change works against a running daemon

After committing, verify the session's changes actually work end-to-end. Probe
`GET http://127.0.0.1:9000/api/health`, then hit the route / page / CLI this
session touched and confirm the expected behavior (status code + response shape,
or visible UI result). Commands: `docs-sync-commands.md` §Step 8.

#### If offline — do NOT restart :9000 yourself

`:9000` is user-owned. Per `.claude/rules/daemon-handling.md`, Claude **never** runs `restart.bat` / `taskkill` / `python -m emptyos start` against it. Two valid paths:

- **Ask Bin to restart** (`restart.bat`), then verify; or
- **Lease a sandbox member** and verify there without touching :9000 (`.claude/rules/sandbox-driven-testing.md`): `POST /sandbox/api/lease` → restart the member → probe its `<host>`.

---

### Step 9: Report Summary

After all steps, output the brief summary in `report-templates.md` §Step 9, then
suggest as a follow-up at next session start: `/eos-session-resume` (or
`/eos-session-resume <track>` to jump straight to a specific track).

## Vault Connection

This skill requires vault connection for the devlog step. Check `.claude/vault-connection.json` first.
The project log directory is: `{vault}/10_Projects/emptyos/log/`

## Relationship to Other Systems

- **Reactor journal ripple**: auto-logs individual commits as one-liners to daily journal (breadcrumbs, private)
- **This skill**: structured session summaries to project log + docs sync (end of session, private)
- **`/eos-devlog-publish`**: promotes session log sections into public posts on `eos.binbian.net` (discretionary, opt-in)
- **Git history**: raw commit messages (terse, code-focused)

Four layers: breadcrumbs (reactor) → private summary (this skill) → public post (eos-devlog-publish) → raw history (git). Each is deliberately separate so private dev notes never leak to the public site without an explicit promote step.
