"""Publish — site deployment: git push, static-mirror, Firebase.

Extracted from app.py to keep the core spine atomic (P4 Atomic, CLAUDE.md
rule 4). Owns everything about pushing a built site to a host:

  * `deploy` — vault-built sites → force-push to gh-pages (the default mode).
  * static-mirror mode (`mode == "static-mirror"`) — pre-built HTML mirrored
    into a cloned target repo, pushed non-force on a long-lived branch
    (`_resolve_static_source`, `_validate_static_mirror_source`,
    `_ensure_static_mirror_clone`, `_mirror_to_site_dir`,
    `_deploy_static_mirror`). The non-force-push invariant is pinned by
    tests/test_unit_publish_static_mirror.py::test_no_force_flag_in_deploy_path.
  * `deploy_firebase` — Firebase Hosting.
  * `_run_git` (subprocess wrapper), `_unpushed_commit` (a commit an
    interrupted deploy left unpushed still gets pushed, without force) +
    `_chatbot_refresh_after_deploy` (post-deploy corpus cache bust).
  * the `/api/deploy` + `/api/deploy/firebase` web routes.

Note `_validate_static_mirror_source` is also called by `build()` (which
stays in app.py) for the static-mirror no-op build — resolved via `self`
after the class re-binds these functions.

Functions here are bound onto PublishApp as methods (see the wiring section
in app.py), so they receive `self` as their first argument. Reaches into
other modules via `self.` only (`self._active_site`, `self._site_dir`,
`self._site_config`, `self._save_state`, `self._site_from_request`, …).
Do not import from `.app` (it imports us, which would cycle).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from emptyos.sdk import web_route

from .shared import post_url

if TYPE_CHECKING:
    from .app import PublishApp  # noqa: F401 — for type hints only


# ─── Bind to PublishApp class as ─────────────────────────────────────
#   deploy                        = _deploy.deploy
#   _new_posts_since_deploy       = _deploy._new_posts_since_deploy
#   _chatbot_refresh_after_deploy = _deploy._chatbot_refresh_after_deploy
#   _run_git                      = _deploy._run_git
#   _unpushed_commit              = _deploy._unpushed_commit
#   _resolve_static_source        = _deploy._resolve_static_source
#   _validate_static_mirror_source= _deploy._validate_static_mirror_source
#   _ensure_static_mirror_clone   = _deploy._ensure_static_mirror_clone
#   _mirror_to_site_dir           = _deploy._mirror_to_site_dir
#   _deploy_static_mirror         = _deploy._deploy_static_mirror
#   deploy_firebase               = _deploy.deploy_firebase
#   api_deploy                    = _deploy.api_deploy
#   api_deploy_firebase           = _deploy.api_deploy_firebase
# Adding a new method here? Add a matching binding line in app.py.
# ────────────────────────────────────────────────────────────────────


def _diff_new_slugs(prev: list[str], current: list[dict]) -> list[dict]:
    """Return the current post items whose slug wasn't in the prior snapshot.

    Pure — unit-testable without a daemon. `prev` is the last deploy's list of
    published slugs; `current` is scan()'s post items (each carries `slug`).
    """
    seen = set(prev or [])
    return [it for it in (current or []) if it.get("slug") and it["slug"] not in seen]


def _new_posts_since_deploy(self, site: dict) -> list[dict]:
    """Posts newly published since the last deploy of this site.

    Diffs the current published-post slugs against the `published_slugs`
    snapshot in site state, then records a fresh snapshot. Powers the
    `new_posts` field on `publish:deployed` (promote's distribution trigger).

    First-deploy seeding: if this site has never recorded a snapshot, save the
    current slugs and return [] — so enabling the engine can't draft the whole
    back catalogue at once. Fail-soft: any error returns [] (the deploy itself
    must never fail because the diff did).
    """
    try:
        items = [it for it in self.scan(site) if it.get("type") == "post"]
        current_slugs = [it["slug"] for it in items if it.get("slug")]
        state = self._site_state(site)
        seeded = "published_slugs" in state
        new_items = _diff_new_slugs(state.get("published_slugs", []), items) if seeded else []
        self._save_state({"published_slugs": current_slugs}, site)
        domain = (site.get("domain") or "").strip()
        return [
            {
                "slug": it["slug"],
                "title": it.get("title", ""),
                "relative": it.get("relative", ""),
                "tags": it.get("tags", []),
                "date": it.get("date", ""),
                "type": it.get("type", "post"),
                # Additive. The distribution tracker's job is to be joinable
                # against external analytics, so it needs the SAME url the
                # sitemap and feed publish — hence the shared helper rather
                # than a third copy of the formula. "" when no domain is set.
                "canonical_url": post_url(domain, it["slug"]),
            }
            for it in new_items
        ]
    except Exception:
        return []


def _date_only_commit_env(today: str) -> dict[str, str]:
    """Pin a deploy commit's author + committer dates to date-only midnight.

    The deployed site repo (gh-pages) is public, so a normal commit timestamp
    would leak the exact clock-time of every deploy — i.e. reveal work done
    during employer work hours. The site's own footer is already date-only;
    this keeps the git metadata consistent, and collapses multiple same-day
    deploys to one indistinguishable date. Privacy floor, not cosmetic.
    """
    stamp = f"{today} 00:00:00"
    return {"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}


async def deploy(self, site: dict | None = None) -> dict:
    """Deploy site to static hosting via git push.

    Two modes:
      - vault-built (default): build markdown → push to gh-pages with force-push
      - static-mirror: clone target repo, mirror source files in, push to main with normal push (never force)
    """
    s = site or self._active_site()
    if s.get("mode") == "static-mirror":
        return await self._deploy_static_mirror(s)

    site_dir = self._site_dir(s)
    if not site_dir.exists() or not (site_dir / "index.html").exists():
        return {"error": "No built site found. Run build first."}

    config = self._site_config(s)
    repo = config.get("repo", "")
    if not repo:
        return {"error": "No repo configured. Set repo in site settings."}

    remote_url = f"https://github.com/{repo}.git"

    git_dir = site_dir / ".git"
    if not git_dir.exists():
        await self._run_git(site_dir, "init")
        await self._run_git(site_dir, "checkout", "-b", "gh-pages")
        await self._run_git(site_dir, "remote", "add", "origin", remote_url)
    else:
        await self._run_git(site_dir, "remote", "set-url", "origin", remote_url)

    await self._run_git(site_dir, "add", "-A")
    today = datetime.now().strftime("%Y-%m-%d")
    out, err, code = await self._run_git(
        site_dir, "commit", "-m", f"publish: {today}",
        env=_date_only_commit_env(today),
    )
    push_args = ["push", "-u", "origin", "gh-pages", "--force"]
    if code != 0 and "nothing to commit" in (out + err).lower():
        pending = await self._unpushed_commit(site_dir, "gh-pages")
        if "error" in pending:
            return {"error": pending["error"]}
        if not pending["push"]:
            return {"status": "nothing_changed", "message": "Site already up to date."}
        # An earlier deploy committed but never pushed. Push it without force:
        # it is ahead of the remote, and a deploy that lands on the remote in
        # the meantime then refuses the push instead of being overwritten.
        push_args = ["push", "-u", "origin", "gh-pages"]

    out, err, code = await self._run_git(site_dir, *push_args)
    if code != 0:
        return {"error": f"Push failed: {err}"}

    self._save_state(
        {
            "last_deploy": datetime.now().isoformat(),
            "deploy_repo": repo,
            "deploy_target": "github",
        },
        s,
    )

    await self.emit(
        "publish:deployed",
        {
            "repo": repo,
            "target": "github",
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "site": s["id"],
            "new_posts": self._new_posts_since_deploy(s),
        },
    )
    # Auto-refresh chatbot corpus cache so the new content is live without
    # waiting for the service's TTL (default 1h). Best-effort — failure
    # here doesn't fail the deploy, since the cache will refresh on TTL.
    await self._chatbot_refresh_after_deploy(s)

    domain = config.get("domain", "")
    url = (
        f"https://{domain}"
        if domain
        else f"https://{repo.split('/')[0]}.github.io/{repo.split('/')[-1]}"
    )
    return {"status": "deployed", "url": url}


async def _chatbot_refresh_after_deploy(self, site: dict) -> None:
    """Fire-and-forget POST /admin/refresh/{site_id} on the chatbot service.
    Silent no-op if site has chatbot disabled or chatbot endpoint not set."""
    cb = site.get("chatbot") or {}
    if not cb.get("enabled"):
        return
    try:
        await self._chatbot_admin_request(
            "POST",
            f"/admin/refresh/{site['id']}",
            site=site,
        )
    except Exception:
        # The proxy already swallows errors — this is belt-and-braces
        # so a failed refresh never prevents the user seeing "Deployed".
        pass


async def _run_git(
    self, cwd: Path, *args: str, env: dict[str, str] | None = None
) -> tuple[str, str, int]:
    proc = await asyncio.create_subprocess_exec(
        "git",
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(cwd),
        env={**os.environ, **env} if env else None,
    )
    stdout, stderr = await proc.communicate()
    return (
        stdout.decode(errors="replace"),
        stderr.decode(errors="replace"),
        proc.returncode or 0,
    )


async def _unpushed_commit(self, site_dir: Path, branch: str) -> dict:
    """Does local `branch` hold a commit origin's `branch` lacks?

    A deploy cut off between its commit and its push leaves the commit only
    here. The next deploy then has nothing to commit, and used to stop at that
    point and report the site up to date while the remote stayed old (a daemon
    restart mid-deploy, 2026-11-29).

    Returns `{"push": True}` only when the local branch is strictly ahead of
    the remote's, or the remote has no such branch yet; `{"push": False}` when
    they are equal, when there is no local branch, or when the remote moved on
    or diverged (another machine's deploy, which is left alone); and
    `{"error": …}` when the remote cannot be asked, rather than guessing.
    The caller pushes the result without force, so a remote that moves after
    this check refuses the push instead of being overwritten.
    """
    ref = f"refs/heads/{branch}"
    local, _, code = await self._run_git(site_dir, "rev-parse", "--verify", "--quiet", ref)
    if code != 0:
        return {"push": False}  # nothing committed on this branch
    local = local.strip()
    out, err, code = await self._run_git(
        site_dir, "ls-remote", "origin", ref, env={"GIT_TERMINAL_PROMPT": "0"}
    )
    if code != 0:
        return {"error": f"Could not reach the remote to check for an unpushed deploy: {err.strip()}"}
    # ls-remote matches the pattern against the END of each ref name, so a ref
    # like refs/heads/x/refs/heads/<branch> also prints: take the exact name.
    remote = next((ln.split()[0] for ln in out.splitlines()
                   if len(ln.split()) == 2 and ln.split()[1] == ref), "")
    if not remote:
        return {"push": True}  # the branch does not exist on the remote yet
    if remote == local:
        return {"push": False}
    # A remote commit that is an ancestor of ours is already in this clone; a
    # remote commit we do not have (another machine's deploy) makes this exit
    # non-zero, which is the answer: do not push.
    _, _, code = await self._run_git(site_dir, "merge-base", "--is-ancestor", remote, local)
    return {"push": code == 0}


# --- Static-mirror mode (mode == "static-mirror") -----------
# Source is pre-built HTML living at site["source_repo_path"] inside the
# EmptyOS repo (e.g. brand/plekto/site/). No markdown build step. Deploy
# clones the target repo, mirrors source files into it, pushes a normal
# (non-force) commit to site["branch"] (default "main"). Files listed in
# site["exclude_files"] are preserved in the target when missing from
# source — required for things like Cloudflare's auto-generated
# wrangler.jsonc that lives only on the deployed side.


def _resolve_static_source(self, site: dict) -> Path:
    """Turn site['source_repo_path'] into an absolute Path.

    Relative paths resolve against the EmptyOS repo root (parent of
    emptyos.toml). Absolute paths pass through.
    """
    raw = (site.get("source_repo_path") or "").strip()
    if not raw:
        raise ValueError("static-mirror site missing 'source_repo_path'")
    p = Path(raw)
    if not p.is_absolute():
        p = self.kernel.config.path.parent / p
    return p.resolve()


def _validate_static_mirror_source(self, site: dict) -> dict:
    """No-op 'build' for static-mirror — source IS the output. Returns stats."""
    try:
        source = self._resolve_static_source(site)
    except ValueError as e:
        return {"error": str(e)}
    if not source.exists():
        return {"error": f"static-mirror source not found: {source}"}
    files = sum(1 for f in source.rglob("*") if f.is_file())
    return {"mode": "static-mirror", "source": str(source), "files": files, "status": "ready"}


async def _ensure_static_mirror_clone(
    self, site_dir: Path, repo: str, branch: str
) -> dict:
    """Make sure site_dir contains a fresh-from-origin clone of repo@branch.

    First run: clone into site_dir (deleting any non-git contents).
    Subsequent runs: fetch + pull --ff-only (refuses divergent state — caller
    must resolve manually rather than force-pushing).
    """
    git_dir = site_dir / ".git"
    if git_dir.exists():
        _, err, code = await self._run_git(site_dir, "fetch", "origin", branch)
        if code != 0:
            return {"error": f"git fetch failed: {err.strip()}"}
        _, err, code = await self._run_git(
            site_dir, "pull", "--ff-only", "origin", branch
        )
        if code != 0:
            return {
                "error": (
                    f"git pull --ff-only failed: {err.strip()}. "
                    f"Clone at {site_dir} has divergent local commits — "
                    "resolve manually before retrying."
                )
            }
        return {"ok": True}

    # No clone yet — start fresh.
    if site_dir.exists():
        shutil.rmtree(site_dir)
    site_dir.parent.mkdir(parents=True, exist_ok=True)
    remote_url = f"https://github.com/{repo}.git"
    _, err, code = await self._run_git(
        site_dir.parent,
        "clone",
        "--branch",
        branch,
        "--single-branch",
        remote_url,
        site_dir.name,
    )
    if code != 0:
        return {"error": f"git clone failed: {err.strip()}"}
    return {"ok": True}


def _mirror_to_site_dir(
    self, source: Path, site_dir: Path, exclude_files: list[str]
) -> dict:
    """Copy source → site_dir. Mirror semantics:
      - Files in source get copied into site_dir.
      - Files in site_dir not in source get deleted, EXCEPT:
        * .git/ (always preserved)
        * Anything whose top-level path segment matches an entry in exclude_files
          (e.g. 'wrangler.jsonc' for Cloudflare auto-config).
    """
    excluded = set(exclude_files or [])
    excluded.add(".git")

    # Index source files (relative paths, POSIX-style).
    source_files: set[str] = set()
    if source.exists():
        for f in source.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(source).as_posix()
            top = rel.split("/", 1)[0]
            if top in excluded:
                continue
            source_files.add(rel)

    # Copy each source file into site_dir.
    copied = 0
    for rel in source_files:
        dst = site_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / rel, dst)
        copied += 1

    # Delete target files not in source (mirror semantics) — respecting excludes.
    deleted = 0
    if site_dir.exists():
        for f in site_dir.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(site_dir).as_posix()
            top = rel.split("/", 1)[0]
            if top in excluded:
                continue
            if rel not in source_files:
                f.unlink()
                deleted += 1

    return {
        "copied": copied,
        "deleted": deleted,
        "preserved": sorted(excluded - {".git"}),
    }


async def _deploy_static_mirror(self, site: dict) -> dict:
    """Static-mirror deploy: clone target → mirror source → commit + push (never force-push)."""
    repo = (site.get("repo") or "").strip()
    if not repo:
        return {"error": "static-mirror site missing 'repo' field"}
    branch = (site.get("branch") or "main").strip()

    try:
        source = self._resolve_static_source(site)
    except ValueError as e:
        return {"error": str(e)}
    if not source.exists():
        return {"error": f"static-mirror source not found: {source}"}

    site_dir = self._site_dir(site)

    # Step 1: ensure clone is up to date with origin.
    clone_result = await self._ensure_static_mirror_clone(site_dir, repo, branch)
    if "error" in clone_result:
        return clone_result

    # Step 2: mirror source files in (preserving excludes like wrangler.jsonc).
    exclude_files = site.get("exclude_files") or []
    mirror = self._mirror_to_site_dir(source, site_dir, exclude_files)

    # Step 3: stage + commit.
    await self._run_git(site_dir, "add", "-A")
    today = datetime.now().strftime("%Y-%m-%d")
    out, err, code = await self._run_git(
        site_dir, "commit", "-m", f"publish: {today}",
        env=_date_only_commit_env(today),
    )
    nothing_new = code != 0 and "nothing to commit" in (out + err).lower()
    if nothing_new:
        pending = await self._unpushed_commit(site_dir, branch)
        if "error" in pending:
            return {"error": pending["error"], "mirror": mirror}
        if not pending["push"]:
            return {
                "status": "nothing_changed",
                "message": "Site already up to date.",
                "mirror": mirror,
            }
    if code != 0 and not nothing_new:
        return {"error": f"git commit failed: {err.strip()}", "mirror": mirror}

    # Step 4: push. Never force-push on static-mirror — would clobber
    # third-party commits (Cloudflare auto-config etc.) on the long-lived
    # branch. If push fails, the test test_no_force_flag_in_deploy_path
    # pins this invariant.
    out, err, code = await self._run_git(site_dir, "push", "origin", branch)
    if code != 0:
        return {
            "error": f"git push failed: {err.strip()}",
            "recovery": (
                f"Resolve manually in {site_dir}: "
                f"`git pull --ff-only origin {branch}` then `git push origin {branch}`. "
                "Do NOT force-push on a static-mirror site."
            ),
            "mirror": mirror,
        }

    # Step 5: record state + emit.
    self._save_state(
        {
            "last_deploy": datetime.now().isoformat(),
            "deploy_repo": repo,
            "deploy_target": "github",
            "mode": "static-mirror",
            "branch": branch,
        },
        site,
    )
    await self.emit(
        "publish:deployed",
        {
            "repo": repo,
            "target": "github",
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "site": site["id"],
            "mode": "static-mirror",
            "branch": branch,
            "new_posts": [],
        },
    )

    domain = (site.get("domain") or "").strip()
    url = f"https://{domain}" if domain else f"https://github.com/{repo}"
    return {"status": "deployed", "url": url, "mirror": mirror}


@web_route("POST", "/api/deploy")
async def api_deploy(self, request):
    """Deploy a site to static hosting. Body: {"site_id": "..."} optional; defaults to active."""
    try:
        site = await self._site_from_request(request)
    except ValueError as e:
        return {"error": str(e)}
    return await self.deploy(site=site)


async def deploy_firebase(self, site: dict | None = None) -> dict:
    """Deploy site to Firebase Hosting."""
    s = site or self._active_site()
    site_dir = self._site_dir(s)
    if not site_dir.exists() or not (site_dir / "index.html").exists():
        return {"error": "No built site found. Run build first."}

    config = self._site_config(s)
    project_id = config.get("firebase_project", "")
    if not project_id:
        svc = self.kernel.services.get_optional("settings")
        if svc:
            project_id = svc.get("publish.firebase_project", "")
    if not project_id:
        return {
            "error": "No Firebase project configured. Set firebase_project in site settings or publish.firebase_project in settings."
        }

    fb_json = site_dir / "firebase.json"
    if not fb_json.exists():
        fb_json.write_text(
            json.dumps(
                {
                    "hosting": {
                        "public": ".",
                        "ignore": ["firebase.json", ".git/**"],
                        "rewrites": [{"source": "**", "destination": "/index.html"}],
                    }
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    proc = await asyncio.create_subprocess_exec(
        "firebase",
        "deploy",
        "--only",
        "hosting",
        "--project",
        project_id,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(site_dir),
    )
    stdout, stderr = await proc.communicate()
    out = stdout.decode(errors="replace")
    err = stderr.decode(errors="replace")

    if proc.returncode != 0:
        return {"error": f"Firebase deploy failed: {err or out}"}

    import re

    url_match = re.search(r"https://[\w.-]+\.web\.app", out + err)
    url = url_match.group(0) if url_match else f"https://{project_id}.web.app"

    self._save_state(
        {
            "last_deploy": datetime.now().isoformat(),
            "deploy_target": "firebase",
            "firebase_project": project_id,
        },
        s,
    )

    await self.emit(
        "publish:deployed",
        {
            "target": "firebase",
            "project": project_id,
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "site": s["id"],
            "new_posts": self._new_posts_since_deploy(s),
        },
    )
    await self._chatbot_refresh_after_deploy(s)

    return {"status": "deployed", "url": url, "target": "firebase"}


@web_route("POST", "/api/deploy/firebase")
async def api_deploy_firebase(self, request):
    """Deploy a site to Firebase Hosting. Body: {"site_id": "..."} optional; defaults to active."""
    try:
        site = await self._site_from_request(request)
    except ValueError as e:
        return {"error": str(e)}
    return await self.deploy_firebase(site=site)
