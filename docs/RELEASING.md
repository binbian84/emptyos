# Releasing — Private → Public → VPS

The canonical flow for shipping a change. Three locations, three commands.

## Architecture

```
LOCAL                       PRIVATE GIT                PUBLIC GIT             DEMO VPS
D:/emptyos          ──>     binbian84/         ──>     binbian84/      ──>    /opt/emptyos
(working tree)              emptyos-private            emptyos                (demo.binbian.net)
                            (full WIP history)         (one commit per        (visitors land here)
                                                        release; tags too)
```

| Repo | Visibility | History | Purpose |
|---|---|---|---|
| `emptyos-private` | private | Full WIP — every commit | Your scratch + backup |
| `emptyos` | public | Curated — one squashed commit per release, accumulates over time | What strangers see |
| `/opt/emptyos` on VPS | public clone | Same as `emptyos` | What the demo serves |

Why two repos: avoids leaking past mistakes (early commits had a Google Maps API key, personal paths). Lets you make rough commits without polishing them for public.

## Daily flow — making a change

1. Work in `D:/emptyos`. Local origin points at `emptyos-private`.
2. Commit freely. Imperfect messages are fine; the public never sees them.
3. Push to private when convenient: `git push origin main`

Nothing special. This is just normal git.

## Release flow — when you want a change public

Three steps. **Always in this order.**

### Step 1 — Bump the version

```bash
python scripts/bump_version.py 0.X.Y
```

This sets `[release].version` in `release.toml` and `[project].version` in `pyproject.toml`, which must match (`release-public.py` refuses a release where they differ, or where its tag argument differs from `release.toml`). Do not edit either by hand.

Versioning: patch for bug fixes (0.2.5 → 0.2.6), minor for breaking changes (0.2.x → 0.3.0).

### Step 2 — Commit + push to private

```bash
cd D:/emptyos
git add release.toml pyproject.toml <other-changes>
git commit -m "<your message>

Co-Authored-By: ... (if Claude Code helped)"
git push origin main
```

### Step 3 — Snapshot to public

```bash
python scripts/release-public.py v0.X.Y
```

Script does:
1. Verifies working tree is clean (refuses dirty)
2. Runs `check-personal.py` + `check-branding.py` against the working tree
3. Runs the same scans against the snapshot
4. Strips known-cruft (caddy.exe, results/, dist/, __pycache__, *.pyc)
5. Clones the existing public repo
6. Replaces tracked files with the fresh snapshot
7. Commits ("EmptyOS v0.X.Y"), tags v0.X.Y, pushes to public main
8. Tags the private HEAD with the same version

Always test with `--dry-run` first when in doubt: `python scripts/release-public.py v0.X.Y --dry-run`

## Deploy flow — when you want the live demo updated

After the release lands on public, the VPS needs to fetch + rebuild:

On the VPS via SSH:

```bash
cd /opt/emptyos && bash scripts/redeploy-demo.sh
```

Script does:
1. `git fetch origin && git reset --hard origin/main` (force-sync; handles divergence)
2. `docker compose down`
3. `docker compose build --no-cache` (so dep changes in pyproject.toml take effect)
4. `docker compose up -d`
5. Polls `/api/health` for up to 60s
6. Smoke-checks critical Python deps (fastapi, edge_tts, etc.)
7. Greps startup logs for known-good / known-bad lines

If it errors, the script exits cleanly with the failing message — paste that for diagnosis. Does **not** wipe the data volume; user-created vault content survives across rebuilds (only the daily reset cron clears it).

## Pre-release checklist

Before bumping the version, verify locally:

- [ ] `git status` is clean (or all WIP intentional)
- [ ] No personal data in changes: `python scripts/check-personal.py`
- [ ] No third-party brand names in user-facing text: `python scripts/check-branding.py`
- [ ] Optional (the release script enforces it anyway): `python scripts/check_snapshot_boot.py` — compiles every shipping module and boots the tree in a throwaway daemon. `release-public.py` runs this against the final tier-filtered snapshot before pushing, which closes the v0.2.7-v0.2.10 churn ("ship → fail to boot on VPS → patch → re-ship"). Run it yourself to get the failure in 30s instead of mid-release.
- [ ] If touching demo config or docker-compose.demo.yml: re-read the file end-to-end before commit
- [ ] If adding a Python dep: confirm it's in `pyproject.toml` (not just installed locally). The boot smoke runs against your local site-packages, so a dep you installed but never declared still boots locally and still breaks the VPS Docker build.
- [ ] **List every new top-level folder and decide whether each one ships.** `release-public.py` filters apps, plugins and engines by tier. Beyond that it removes only build cruft, private-marked skills, and the paths named in `PUBLIC_DOC_DROP` and `PUBLIC_SERVICE_DROP`, so any other new folder ships automatically. List the top-level folders in the last public release with `gh api repos/<owner>/<repo>/git/trees/<last-tag> --jq '.tree[] | select(.type=="tree") | .path'`. Compare them with `git ls-files | cut -d/ -f1 | sort -u` in the private tree. For each folder that is new and not already in a drop list, either let it ship or add it to `PUBLIC_SERVICE_DROP`.

## Post-release check

- [ ] **Read a clone of the new public tag for personal data that `check-personal.py` cannot see.** That gate matches a fixed list of patterns, so it misses personal data in a shape nobody wrote a pattern for. Examples: a real record committed as a test fixture, a named contact used in an example, a personal goal in a doc's wording. A dry run deletes its snapshot when it finishes, so this check runs after the push. Clone the new tag into a scratch folder and search its docs, tests, fixtures and skills for names, dates, places and records that came from your own files. If something turns up, fix it and ship the next version with `--reset-history`. Deleting the content in a new commit is not enough, because it stays in the public history.

## Pitfalls + recovery

### "Working tree dirty" — release script refuses

Either commit the pending changes (good) or stash them (`git stash` → release → `git stash pop`).

The script exits before any push, so you can fix and rerun safely.

### "ImportError" on the VPS after redeploy

You shipped a Python file that doesn't import cleanly. Symptom: `bash scripts/redeploy-demo.sh` reports `daemon didn't respond in 60s` and the smoke check shows missing modules or stack traces.

This should no longer reach the VPS: `release-public.py` boot-smokes the snapshot before pushing, so an un-importable module (or an app that fails to load) aborts the release. If you see this anyway, the likely cause is the one blind spot — a dependency installed locally but absent from `pyproject.toml`, so the tree boots here and the container's `pip install` never gets it.

Fix:
1. Find the import error in `docker logs emptyos-demo`
2. Patch locally (if it's a missing dep, add it to `pyproject.toml`)
3. Bump patch version (v0.X.Y → v0.X.Y+1)
4. Release + redeploy

Reproduce locally with `python scripts/check_snapshot_boot.py`.

### "Dep not installed in container" after redeploy

You added a Python dep in pyproject.toml but the rebuild used a stale Docker layer cache. Symptom: `pip show <pkg>` returns "not found" inside the container even though the dep is in pyproject.toml.

Fix: `bash scripts/redeploy-demo.sh` always uses `--no-cache` to prevent this. If you ran `docker compose up -d --build` manually instead, that may use the cache. Always use the script.

### "Public repo history diverged from private"

If the public repo got force-pushed at some point (early in the project lifetime this happened), the VPS's local clone has the old branch and `git pull` may stall. The redeploy script's `git fetch + git reset --hard origin/main` handles this.

### "I shipped a secret to public"

Damage-control sequence:
1. **Rotate the secret immediately** at the provider (don't just delete from code; the value is permanently in the public history)
2. Patch the code (replace the value with an env-var read or remove it)
3. Bump version + release as normal
4. Optionally `git filter-repo` the public repo to remove the secret from history. Strangers may have already cloned, but new clones won't see it.

The release-public.py runs `check-personal.py` + `check-branding.py` **on every release** to prevent this. Add new patterns to `.eos-personal` / `.eos-branding` whenever you find a new class of secret to guard against.

## When NOT to release

- The local daemon doesn't boot — fix locally first
- Tests are red on the changed app — fix or document the regression
- You haven't actually committed the change to private — release-public.py will refuse on dirty tree
- It's not actually ready — bump the version when there's something users will care about, not on every commit

## Reference: the four scripts

| Script | What | When |
|---|---|---|
| `scripts/check-personal.py` | Scans tracked files for personal-data patterns | Every commit (CI) + every release |
| `scripts/check-branding.py` | Scans tracked files for forbidden brand-name leaks in user-facing text | Every commit (CI) + every release |
| `scripts/release-public.py vX.Y.Z` | Snapshot working tree → public repo | Each release |
| `scripts/redeploy-demo.sh` | Pull + rebuild + verify on the VPS | Each VPS update |

All four are idempotent and safe to re-run.

## Tiered / engineering bundles

To package a **tiered bundle** use `python scripts/release.py <target>` or
`scripts/package-release.py <tier>` → `dist/emptyos-<tier>-v<ver>/`.

## Holding engineering / internal IP from public

The public snapshot is a *subset* — `release-public.py` holds back code AND docs
that aren't meant to ship:

- **Code:** `filter_to_tiers` keeps only apps/plugins/**engines** in a public
  tier (`release.toml`). Engines are filtered like apps: each public tier declares
  `engines = [...]` (only generic ones, e.g. `sheet`, `articulated`); every other
  `engines/<x>` is dropped — including the power/cable engineering engines and the
  held CAD/cable SDK engine cluster. Tests bound to dropped apps/engines are pruned.
  The removal itself is verified: if a held track/plugin/engine is still on disk
  afterwards the release aborts (`PruneError`) rather than reporting a clean drop
  — the shared pruning lives in `emptyos/sdk/release_filter.py`.
- **Skills:** every skill in every tracked skill tree (`skills/`, `.claude/skills/`,
  `.agents/skills/`, `.agent-bus/skills/` — all four ship in a snapshot of HEAD)
  declares `visibility: public` or `visibility: private` in its `SKILL.md`
  frontmatter, and a reference file inside a public skill may declare
  `visibility: private` on its own. The trees are read as one: a skill private in
  any tree is private in all of them, a copy marked otherwise stops the release, and
  a path into a private skill is a dead link from any tree. Mark every copy alike.
  `_retired/` containers and `.agents/skills-retired/` are dropped whole. A test that
  quotes a private skill's path is dropped with it (`release_filter._TREE_PATH_RE`).
  Shipped text may name a private skill but not link into it
  (`test_no_shipped_text_links_into_a_private_skill`). `drop_private_skills`
  removes what is private and stops the release on a skill that says nothing, or
  on a public file still linking to a private one outside a public-exclude block.
  It runs under `--all` too: that flag skips the tier filter, and a private mark is
  a privacy declaration, not a tier. (`--all` still skips the docs filter, so
  public-exclude blocks ship unstripped.) Only markdown can be marked; a skill's
  other files ship with it.
  `scripts/check_skills.py` gates the same reading at preflight (`skills`,
  `release`), and also fails when a public tier lists a private skill. Edit the
  mark in both copies (`~/.claude/skills` and `skills/`): `sync_user_skills.py`
  keeps a file whose visibility the user copy would change.
- **Docs:** `filter_docs` drops `PUBLIC_DOC_DROP` (engineering + internal planning
  docs and the private MV docs; an entry may be a file or a directory) and strips blocks between a `<!-- public-exclude -->` comment and its closing `/public-exclude` comment from
  otherwise-public docs (kept in private source, gone from the snapshot).
- **Gate:** `check_docs_no_held_refs` fails the release if a held engine-path or
  engineering app-id appears in any shipped doc — the prose analogue of the
  `code_archaeology` dispatch gate. Drop the doc or mark the section; don't widen
  the token list to pass.
- **Purge:** `release-public.py --reset-history` force-pushes a single fresh orphan
  commit, wiping all prior public history/tags and deleting every other GitHub
  Release entry with its assets — use when already-public IP must not remain
  reachable at an older commit. Needs an authenticated `gh`; `--dry-run` lists
  the tags and releases it would delete.

When you add a new engineering app/engine/doc, keep it out of the public tier and
(for docs) add it to `PUBLIC_DOC_DROP` or mark the section.
