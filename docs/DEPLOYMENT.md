# Deployment Guide

EmptyOS deployments fall into **5 lanes**. Pick the one that matches your runtime + audience; compose multiple lanes for complex products.

## Decision rules

Two one-line discriminators that resolve 90% of "which lane is this?" questions:

- **Service vs Daemon:** A *service* has no vault. A *daemon* has a vault. The chatbot service fetches `corpus.json` from a published static site — it's a service. The demo at `demo.binbian.net` mounts a vault — it's a daemon.
- **Bundled vs SaaS:** A *bundled product* has one tenant per deploy with configuration baked into the image. A *SaaS deployment* serves many tenants per deploy with runtime-dynamic per-tenant config.

## The 5 lanes

| # | Lane | Runtime | Audience | Mechanism | Status |
|---|---|---|---|---|---|
| 1 | **Service** | HTTP container behind Caddy, no vault | Power users, infra | `services/<name>/` + `deploy-service.sh` | ✓ Built |
| 2 | **Daemon** (single-tenant) | Full EmptyOS instance, vault mounted | One owner | `docker-compose.{yml,demo.yml}` + `redeploy-demo.sh` | ✓ Built |
| 3 | **Static site** | Pre-rendered, no runtime | Public readers | `eos publish deploy` (git push or Firebase) | ✓ Built |
| 4 | **Bundled product** | Daemon preconfigured + branded | Single downstream customer | `profiles/<name>/` + `deploy-profile.sh` | 📐 Designed, not built |
| 5 | **Multi-tenant product** | Daemon-per-user (control-plane) + shared commons + live co-doc — NOT one daemon serving many | Many users | `services/englishos-control-plane` + `services/emptyos-commons` + `services/emptyos-codoc` (live collaboration, behind the proxy) | ◐ Spine built |

## Variants (compose with lanes, don't multiply them)

| Variant | Applies to | Effect |
|---|---|---|
| `worker` | Lane 1 | `vhost = ""` in `service.toml`; no Caddy block, no public port. For cron / file watchers / queue workers. |
| `edge` | Lanes 1, 2, 4 | ARM/low-resource image; documented constraints (smaller models, reduced concurrency). |
| `air-gapped` | Lanes 1, 2, 4, 5 | No internet egress. Local providers only. BYOK paths disabled. |
| `hybrid` | composition | One product = N lanes. E.g. eos.binbian.net = Lane 3 (static) + Lane 1 (chatbot). Document each lane separately, link them. |

## Out of scope

- **Serverless functions** (Lambda, CF Workers). EmptyOS's vault-state model doesn't decompose into stateless functions cleanly; intentionally not supported.
- **Native distribution** (PyPI release, desktop installer, mobile app). These are *distribution channels*, not deployments. Two browser-delivered channels ARE standardized for export-enabled apps — single-html file + MV3 Chrome extension: `.claude/rules/standalone-distribution.md` (`python scripts/build_standalone_release.py <app_id>`). Exe products: `.claude/rules/product-packaging.md`.
- **Federation / CRDT sync** between EmptyOS instances. An orthogonal protocol, not a deployment lane.
- **Helm / Kubernetes operators**. Premature for current scale (one VPS, two domains). Revisit when fleet > ~10 deploys.

## Quick start by situation

| What you want | Lane | Where to start |
|---|---|---|
| Run EmptyOS on my laptop | — | [GETTING-STARTED.md](GETTING-STARTED.md), `eos start` |
| Personal EmptyOS on a VPS | 2 | [§ Lane 2 — Self-hosted daemon](#lane-2--self-hosted-daemon-on-a-vps) |
| Public demo of EmptyOS | 2 | [§ Public demo](#public-demo) |
| Add a chatbot to a published site | 3 + 1 | [services/chatbot/README.md](../services/chatbot/README.md) |
| Add a generic backend service | 1 | [§ Lane 1 — Service](#lane-1--service) |
| Ship "EmptyOS for X" branded product | 4 | [§ Lane 4 — Bundled product (future)](#lane-4--bundled-product-future) |
| Multi-user product (daemon-per-user + commons) | 5 | [§ Lane 5 — Multi-tenant product](#lane-5--multi-tenant-product-daemon-per-user--commons) |

---

## Lane 1 — Service

A *service* is a containerized HTTP backend with no vault, deployed alongside or independent of an EmptyOS daemon. Examples shipped or planned: chatbot, webhook handler, analytics collector.

### Standard layout

```
services/<name>/
├── Dockerfile
├── docker-compose.yml          ← Compose file (no `<name>` infix)
├── .env.example                ← Documented secrets + defaults
├── caddy.snippet               ← Drop-in vhost block
├── service.toml                ← Manifest (read by deploy-service.sh)
└── README.md
```

### `service.toml`

```toml
[service]
name = "chatbot"
description = "Site chatbot for publish-app sites"
vhost = "chat.binbian.net"      # empty string for worker variant
port = 9100                     # bound to 127.0.0.1:<port> on host
healthcheck = "/health"         # path the deploy script polls after up
healthcheck_timeout = 30        # seconds

[deploy]
build = true                    # docker compose --build
restart = "unless-stopped"
```

### Deploy

```bash
# First-time on a VPS
git clone <repo> /opt/emptyos
cd /opt/emptyos/services/chatbot
cp .env.example .env && nano .env
sudo cp caddy.snippet /etc/caddy/sites/<name>.caddy   # or import from main Caddyfile
sudo systemctl reload caddy

# Then (and on every redeploy)
bash /opt/emptyos/scripts/deploy-service.sh chatbot
```

`deploy-service.sh` reads `service.toml`, runs `docker compose --env-file .env up -d --build`, then polls the healthcheck endpoint until 200 (or fails, with rollback hint).

### Variant: worker (no port, no vhost)

For background workers — cron jobs, file watchers, queue processors:

```toml
[service]
name = "render-queue"
vhost = ""                      # opts out of Caddy snippet generation
port = 0                        # no host port binding
healthcheck = ""                # skip post-deploy health poll
```

Same `deploy-service.sh` script — it just skips the Caddy + healthcheck steps.

---

## Lane 2 — Self-hosted daemon on a VPS

A *daemon* is a full EmptyOS instance with a mounted vault. One owner runs it; one vault.

### What you'll end up with

- EmptyOS daemon running in Docker on a small VPS
- HTTPS via Caddy (automatic Let's Encrypt certs)
- Auth token gates every request
- Reachable at `https://eos.yourdomain.com`
- Your vault persists across restarts in a Docker volume (or a host bind-mount)

Reference target: a **Hetzner CX22** (€4.51/mo, 2 vCPU, 4 GB RAM) running Ubuntu 24.04. Any small VPS with Docker works — DigitalOcean's $6 droplet, Linode's Nanode, a $5 Vultr instance. CPU-only LLM inference (Ollama with `phi3:mini` or similar) is the floor; if you want decent local AI, size up to 8 GB RAM or BYOK to a cloud provider.

### Step 1 — Provision the VPS

```bash
# On your local machine, create the VPS via your provider's UI or CLI.
# SSH in:
ssh root@your.vps.ip

# Create a non-root user (recommended)
adduser eos
usermod -aG sudo eos
su - eos
```

### Step 2 — Install Docker + Caddy

```bash
# Docker (official one-liner)
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
newgrp docker

# Caddy (Debian/Ubuntu)
sudo apt install -y debian-keyring debian-archive-keyring apt-transport-https curl
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | \
  sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | \
  sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt update && sudo apt install -y caddy
```

### Step 3 — Point your domain

Add an A record at your DNS provider:

```
eos.yourdomain.com.   A   your.vps.ip
```

Wait for propagation (`dig eos.yourdomain.com` should return your VPS IP).

### Step 4 — Clone EmptyOS and configure

```bash
git clone https://github.com/binbian84/emptyos.git
cd emptyos

# Copy the example config and edit it
cp emptyos.example.toml emptyos.toml
```

Edit `emptyos.toml` for private mode:

```toml
[notes]
path = "/vault"             # mounted from a Docker volume in step 5
watch = true

[network]
mode = "private"
port = 9000
# auth_token comes from the EOS_NETWORK_AUTH_TOKEN env var — don't put it here

[cloud]
consent = "ask"             # default; safest for a private instance
```

Generate an auth token and save it to `.env`:

```bash
echo "EOS_NETWORK_AUTH_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" > .env
chmod 600 .env
```

Save the token value somewhere safe (password manager) — you'll need it on every device that calls the daemon.

### Step 5 — Boot the daemon

`docker-compose.yml` ships with the right shape — a vault volume, the config bind-mounted read-only, the data volume persisted, and the auth token threaded in from `.env`.

```bash
docker compose --env-file .env up -d --build     # --build is required on first boot
docker compose logs -f emptyos                    # watch it boot
```

The `--build` flag is load-bearing on first run. Without it, Docker tries to pull `emptyos:latest` from a registry — there is no such image — and stalls with `pull access denied`. After the first build, plain `up -d` reuses the local image.

Health check:

```bash
curl -fsS -H "X-Auth-Token: $(grep EOS_NETWORK_AUTH_TOKEN .env | cut -d= -f2)" \
  http://127.0.0.1:9000/api/health
```

### Step 6 — Caddy in front of it

Edit `/etc/caddy/Caddyfile`:

```caddy
eos.yourdomain.com {
    reverse_proxy 127.0.0.1:9000
    encode gzip

    # Optional: rate limit unauthenticated probes
    @no_token not header X-Auth-Token *
    handle @no_token {
        respond "unauthorized" 401 {
            close
        }
    }
}
```

Reload Caddy:

```bash
sudo systemctl reload caddy
sudo systemctl status caddy
```

Caddy will request a Let's Encrypt cert automatically the first time `eos.yourdomain.com` is requested over HTTPS.

### Step 7 — Verify

From your laptop:

```bash
curl -fsS -H "X-Auth-Token: <your-token>" https://eos.yourdomain.com/api/health
```

Open `https://eos.yourdomain.com/?token=<your-token>` in a browser. The daemon stores the token in `localStorage` after the first authenticated load.

### Operating notes

- **Updating**: `git pull && docker compose --env-file .env up -d --build`
- **Backups**: snapshot the `emptyos-data` Docker volume + your vault. The vault is plain markdown — `rsync` it to a backup target.
- **Logs**: `docker compose logs -f emptyos`; system events at `https://eos.yourdomain.com/system`
- **Hardening**: `ufw allow 22 && ufw allow 80 && ufw allow 443 && ufw enable` — block direct access to port 9000

---

## Public demo

The reference public demo is engineered for **$0/month AI cost** and **frictionless visitor onboarding**. The ingredients:

- **Local Ollama (`phi3:mini`)** as the default LLM — slow but free, runs on the VPS CPU
- **BYOK (Bring Your Own Key)** for cloud quality — visitors paste their OpenAI/Anthropic key in Settings; the key is session-scoped in browser storage and never touches your server
- **No server-side cloud key** in the shipped config — your bill stays $0 for AI even if every visitor wanted gpt-4 quality
- **Public auth_token** pre-filled in the landing-page link — deters bot scraping, zero friction for humans
- **Cloudflare in front** (free tier) — DDoS protection + rate limiting without Caddy plugins
- **Daily reset cron** — wipes user-created content every morning so the demo starts clean

Total cost: **~€4.50/month for the VPS, $0 for AI, $0 for Cloudflare.**

Reference setup is fully scripted in `docker-compose.demo.yml` + `demo/emptyos.toml`.

### Step 1 — Seed the demo vault

```bash
python scripts/demo-setup.py --output ./demo/vault --force
```

This creates a sanitized vault with sample tasks, journal entries, projects, and notes. The repo also ships `demo/vault/` with a baseline you can use as-is.

### Step 2 — Generate the auth token

```bash
echo "EOS_NETWORK_AUTH_TOKEN=$(python -c 'import secrets; print(secrets.token_urlsafe(32))')" > .env.demo
chmod 600 .env.demo
```

The token is **public** — it's how visitors access the demo, not a real secret. Treat it like a "are you human?" gate. Two ways to share it:

- **Open demo (recommended for HN / Twitter / portfolio):** pre-fill it in your landing-page link. First load sets `localStorage`; visitors never see the token themselves.
  ```
  https://demo.<yourdomain>/?token=<EOS_NETWORK_AUTH_TOKEN>
  ```
- **Soft password (recommended for recruiters / clients):** publish the token in your README and visitors copy-paste once. Light gate, easy to share, easy to revoke (regenerate the token + restart).

### Step 3 — Boot

On a 4 GB VPS, add 4 GB swap before booting — Ollama + the daemon will otherwise OOM-kill under load. Skip if your VPS has ≥8 GB RAM.

```bash
sudo fallocate -l 4G /swapfile && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

Then boot the stack:

```bash
docker compose -f docker-compose.demo.yml --env-file .env.demo up -d --build
docker exec emptyos-demo-ollama ollama pull phi3:mini
```

`--build` is required on first boot — without it, Docker tries to pull `emptyos:latest` from a registry that doesn't exist and hangs.

### Step 4 — Caddy

```caddy
demo.yourdomain.com {
    reverse_proxy 127.0.0.1:9000
    encode gzip
}
```

That's it for the proxy — rate limiting comes from Cloudflare in step 6.

### Step 5 — Reset cadence

The demo vault (`./demo/vault`) is bind-mounted into the container, so visitor-created notes persist across restarts on the host filesystem. To actually wipe them, the daily reset has to discard the working-tree changes (`git checkout`) and then restart the container:

```cron
0 4 * * *  cd /opt/emptyos && git checkout demo/vault/ && python3 scripts/refresh-demo-dates.py && docker compose -f docker-compose.demo.yml --env-file .env.demo restart emptyos-demo >> /var/log/emptyos-demo-reset.log 2>&1
```

The `refresh-demo-dates.py` step shifts every 📅 / ✅ ISO date in `demo/vault/` by `today - SEED_BASELINE` days, preserving the relative spread (overdue / today / week / done buckets) but anchoring everything to today. Without this, the seed dates drift further from "today" each day until the pulse-stats panel looks broken. Skip it only if you don't want date-relative tasks.

What this does:
1. `git checkout demo/vault/` — discards any visitor edits, restoring the seeded content from the latest committed state
2. Container restart — clears the daemon's in-memory state (sessions, autoloaded apps, anything cached)

The container's own `[demo].reset_on_restart = true` flag handles the daemon's `data/` directory (events DB, syslog DB) — those wipe on restart automatically. Vault files need the explicit `git checkout` because bind mounts bypass the daemon's filesystem layer.

If you ever update `demo/vault/` content (add new sample notes via `git pull` from a release), the cron picks them up automatically — `git checkout` always pulls from the current HEAD's state.

### Step 5.5 — Demo data lifecycle

The demo's vault content (`demo/vault/` in this repo) is bind-mounted into the container at `/vault`. Three operations you'll do over time:

#### Get new seed files from a fresh release onto the VPS

When you ship a release that adds notes to `demo/vault/`:

```bash
cd /opt/emptyos
git pull origin main
docker compose -f docker-compose.demo.yml --env-file .env.demo restart emptyos-demo
```

The bind-mount means new files appear immediately; restart clears in-memory state.

#### Manually reset the demo to clean seeded state right now

When visitors have polluted the vault and you want it pristine before a daily cron fires:

```bash
cd /opt/emptyos
git checkout demo/vault/                    # discard all visitor edits
docker compose -f docker-compose.demo.yml --env-file .env.demo restart emptyos-demo
```

`git checkout demo/vault/` reverts the directory to its committed state (i.e. throws away anything visitors created/edited that isn't in git). Then restart clears the daemon's session state.

#### Automate the reset (daily cron)

Edit the crontab:

```bash
crontab -e
```

Add (or update existing demo-restart line to match):

```cron
0 4 * * *  cd /opt/emptyos && git checkout demo/vault/ && docker compose -f docker-compose.demo.yml --env-file .env.demo restart emptyos-demo >> /var/log/emptyos-demo-reset.log 2>&1
```

Verify:

```bash
crontab -l | grep emptyos
```

Now every 04:00 UTC: discard visitor edits → restart → demo serves the seed content unchanged.

#### Add more seed content

1. Edit / add files under `demo/vault/` locally in `D:/emptyos`
2. Commit + push to private + `python scripts/release-public.py vX.Y.Z`
3. On VPS: `git pull origin main` (or wait for the daily cron to do `git checkout`, which pulls the latest committed state)

The personal-data scan (`scripts/check-personal.py`) runs at release time, so any sensitive content accidentally added gets caught before shipping.

#### Why bind-mount + git, not a Docker volume?

Two reasons:
- **Inspectable**: you can read demo content directly on the host (`cat demo/vault/...`) without docker exec
- **Versioned**: the seed lives in git; updates ship via normal release flow; rollback is `git checkout` to a tag
- The trade-off: visitor edits persist on the host until `git checkout` discards them. The daily cron handles this automatically.

### Step 6 — Cloudflare (rate limiting + DDoS)

Caddy's built-in rate limiter requires a custom build. Cloudflare's free tier gives you the same protection plus DDoS shielding without touching Caddy.

1. Add `demo.<yourdomain>` to a Cloudflare zone (the apex domain doesn't need to be on Cloudflare — only the demo subdomain).
2. DNS record: `demo` → your VPS IP, with the **orange cloud icon ON** (proxied).
3. In Cloudflare → Security → WAF → Rate limiting rules:
   - Match: `(http.request.uri.path contains "/")`
   - Rate: 60 requests per 1 minute per source IP
   - Action: Challenge (Managed Challenge — friction-free for humans, blocks bots)
4. In Cloudflare → SSL/TLS → set mode to **Full (strict)**. Your Caddy + Let's Encrypt cert handles the origin side.

This catches scrapers and abusive traffic before it reaches your VPS. Visitors hitting the demo through a normal browser see no friction.

### Step 6.5 — Redeploying after upstream changes

When the upstream repo gets a new release and you want to update the demo, the script `scripts/redeploy-demo.sh` does the safe sequence in one command:

```bash
cd /opt/emptyos
bash scripts/redeploy-demo.sh
```

What it does:
1. `git fetch + git reset --hard origin/main` — force-syncs local to public, handles any history divergence (e.g. if public was force-pushed during a snapshot transition)
2. `docker compose down`
3. `docker compose build --no-cache` — full rebuild, so dep changes in `pyproject.toml` actually take effect (Docker's layer cache otherwise reuses stale `pip install` results)
4. `docker compose up -d`
5. Polls `/api/health` for up to 60s
6. Smoke-checks that critical Python deps (`fastapi`, `edge_tts`, `multipart`, etc.) are installed
7. Greps the startup log for known-good / known-bad lines

Safe to re-run. Doesn't touch the data volume — user-created content survives across rebuilds and is wiped only by the daily reset cron.

If you'd rather run the steps manually:

```bash
cd /opt/emptyos
git fetch origin && git reset --hard origin/main
docker compose -f docker-compose.demo.yml --env-file .env.demo down
docker compose -f docker-compose.demo.yml --env-file .env.demo build --no-cache
docker compose -f docker-compose.demo.yml --env-file .env.demo up -d
```

The `--no-cache` is the load-bearing bit — without it, Docker may reuse the cached pip-install layer and silently keep an old set of dependencies.

### Step 7 — Cost ceiling (defense in depth)

`demo/emptyos.toml` ships with `[billing.budgets]` set to $5/month for OpenAI + Anthropic. Even though you're not shipping a server-side cloud key, this guarantees that if you (or a fork) ever does, the spend is capped. `apps/public/standard/billing/` disables the provider when the budget trips.

If you want to fund a server-side cloud fallback (so visitors get quality without BYOK), set the provider's API key in `.env.demo`:

```bash
echo "OPENAI_API_KEY=sk-..." >> .env.demo
```

…and add `openai` to the providers list in `demo/emptyos.toml`:

```toml
[capabilities.think]
providers = ["ollama", "openai"]   # tries local first, falls back to cloud
```

The $5 monthly budget is your safety net — once tripped, OpenAI drops out and visitors fall back to Ollama again. Adjust the cap to whatever you're willing to pay.

### Demo-specific cautions

- **Don't reuse this config on a personal instance.** `cloud.consent = "always"` and `billing.budgets` defaults are demo-calibrated. On your real machine, set `cloud.consent = "ask"` and either remove the budgets or raise them.
- **Don't put real vault content in `demo/vault/`.** Anything mounted under `/vault` is visible to every visitor — treat it as public.
- **Don't ship a server-side cloud key by default.** Visitors will use it freely. BYOK is the safe path; explicit funded fallback is opt-in (Step 7).
- **Rotate the auth_token periodically.** Even though it's public, rotation gives you a way to invalidate stale bookmarks if abuse patterns emerge.

---

## Lane 3 — Static site

A *static site* is the rendered output of the publish app — markdown notes in vault → HTML/CSS/JS, deployed to GitHub Pages or Firebase Hosting. No runtime, no vault on the host. Public readers consume it.

### Mechanism

The publish app owns this lane end-to-end. It is **not** a separate deploy script — `eos publish deploy` (per site profile) runs:
1. Scan vault → emit `corpus.json` + per-page HTML
2. Copy widget assets if site has chatbot enabled
3. `git push` to a `gh-pages` branch (or `firebase deploy --only hosting`)

Hosts that *also* expect the chatbot widget meta tags assume Lane 1 (chatbot service) is deployed somewhere reachable. The widget JS is shipped with the static site; the runtime endpoint is independent.

### Per-site config

Site profiles live in `data/apps/publish/sites.json`. Each site declares its source folder, theme, deploy target, and (optionally) chatbot integration. See `apps/public/standard/publish/app.py` `_DEFAULT_SITE`.

### When to use Lane 3 alone

- Read-only blog, marketing, docs
- Exported portfolio SPA (interactive but data-baked, no backend) — `apps/public/standard/publish/portfolio_template.html` pattern

### When to compose Lane 3 + Lane 1

Add a chatbot, contact form, or any backend interaction. The static site stays reachable when the service is down — graceful degradation is the design.

---

## Lane 4 — Bundled product

A *bundled product* is EmptyOS preconfigured for one purpose, branded, and deployed as a customer-facing instance. Examples (hypothetical): "CableOS" for cable engineers, "JobHunter" for job seekers, "MusicStudio" for songwriters.

**Status:** initial profile built for EnglishOS. The generic profile builder remains future work.

### Standard layout (proposed)

```
profiles/<name>/
├── profile.toml                ← Manifest: bundle, home, branding, deploy
├── branding/
│   ├── logo.svg
│   └── favicon.png
└── README.md
```

### `profile.toml` schema

```toml
[profile]
name = "cableos"
display_name = "CableOS"
tagline = "A mind companion for cable engineers"
version = "0.1.0"

[bundle]
tier = "minimal"                                # base from release.toml
apps_extra = ["cable-rating", "projects"]
apps_excluded = ["finance", "music-studio"]
plugins = ["health", "telegram"]

[home]
mode = "redirect"                                # redirect | landing | app
target = "/projects/cable-reticulation/"

[branding]
hide_emptyos_chrome = true
theme = "void-dark"

[deploy]
image = "cableos-emptyos:{version}"
vhost = "cable.client.com"
```

### Mechanism (when built)

`scripts/deploy-profile.sh <name>` will:
1. Run `scripts/build-bundle.sh <name>` — strip excluded apps/plugins into `./build/<name>/`, apply branding, set home route in baked-in `emptyos.toml`
2. `docker build -t <image>:<version> ./build/<name>/`
3. `docker compose -f profiles/<name>/docker-compose.yml up -d`
4. Reload Caddy with profile's vhost

**What already exists that this builds on:** `release.toml` tier definitions, `scripts/release-public.py` (file-stripping logic), the `[provides.export]` app contract for standalone builds.

### EnglishOS cloud profile

`englishos-cloud/` is the first concrete bundled-product profile. It packages
English Academy as one isolated learner daemon per learner:

1. `python scripts/package-release.py englishos-cloud --definition-pack=<file>`
   creates a filtered distribution from the direct allowlist tier, with the
   dictionary's generated definition pack (see `englishos-cloud/README.md`).
2. `englishos-cloud/Dockerfile` builds the learner image from that filtered
   distribution.
3. `englishos-cloud/docker-compose.yml` starts one loopback-only learner
   container with separate vault and data volumes.
4. An external OIDC control plane maps each authenticated learner to one
   private learner container.

This uses the multi-instance path pinned in `docs/AUTH.md`. It does not add
users, roles, or shared learner state inside the EmptyOS daemon. The Phase 1
profile and next implementation steps are documented in
`apps/extension/english-learning/academy/CLOUD-PLAN.md`.

The external Firebase-backed routing service lives in
`services/englishos-control-plane/`. It verifies Firebase ID tokens, creates
opaque server-side sessions, resolves the authenticated learner to one private
daemon route, and injects that daemon's distinct inner token while proxying.
Provisioning remains an operator or worker responsibility; the web service
does not receive a Docker socket.

The same external service includes an operator lifecycle command for AES-GCM
encrypted learner-volume backup, verified restore, ZIP export, curriculum
seed, and confirmation-gated deletion. Production staging should run that
command from a narrow worker and place encrypted backups on protected storage.

---

## Lane 5 — Multi-tenant product (daemon-per-user + commons)

A multi-tenant *product* serves many users from one deployment. EmptyOS does **not**
do this by making one daemon serve many tenants — that's the path `docs/AUTH.md`
refuses (vault-routing-per-request, tenant claims, per-tenant key isolation inside a
shared process: a privacy-bug minefield). Instead the multi-tenancy lives in the
**orchestration layer**, and each user gets their own single-tenant daemon (Lane 2).

**Status:** the spine is **built** (no longer "future, TBD").

### The realized shape

```
              control-plane  (services/englishos-control-plane)
   user ──▶  auth (Firebase/…) → resolve user → route to THEIR daemon
              │ provisions + scale-to-zero (docker-compose / Fly Machines)
        ┌─────┼─────┐
        ▼     ▼     ▼
     daemon daemon daemon      ← each: one user, one vault (Lane 2 × N)
        └─────┴─────┘
              │ each publishes outbound to
              ▼
          commons  (services/emptyos-commons)  ← the ONE shared layer:
          accounts + per-item owner/visibility/ACL (RLS), not a vault
```

- **Per-user isolation** is *physical* (a separate daemon + vault per user), not
  per-request routing inside one process. The hard list above (key isolation, vault
  routing, per-tenant context) simply doesn't arise — there's nothing shared to leak.
- **The shared layer** (cross-user content + access control) is the **commons**, a
  Lane-1 service. "Private to A" is enforced server-side; A's private vault never
  reaches B.
- **An account can exist without a daemon** (`commons_instances` is nullable): a
  commons-only account is a cheap row (the bulk of a public userbase); a full account
  also gets a provisioned daemon (premium). So "go public" is open self-serve signup +
  auto-provisioning — a policy/config flip, not a re-architecture.

### What this lane is, in deploy terms

- **Lane 2 daemon-per-user**, provisioned + routed by `services/englishos-control-plane`
  (`DockerComposeProvisioner` for a single VPS, `FlyMachinesProvisioner` for
  scale-to-zero production). `services/englishos-cloud/` is a working example.
- **+ a Lane-1 commons service** (`services/emptyos-commons`) for the shared layer.

The single-user **daemon** constraint holds throughout — multi-tenancy never enters
the daemon. The remaining work to ship a public product is operational (trust &
safety, moderation, privacy-law obligations, per-user compute economics), not
architectural. See `docs/AUTH.md` and `services/emptyos-commons/NEXT-STEPS.md`.

---

## Sizing

| Workload | Min RAM | Notes |
|---|---|---|
| EmptyOS daemon alone | 512 MB | API + apps + vault watcher |
| + small Ollama model (`phi3:mini`, `qwen2.5:1.5b`) | 4 GB + 4 GB swap | CPU inference, slow but works; swap is required on 4 GB to avoid OOM |
| + medium Ollama model (`llama3.1:8b`, `qwen2.5:7b`) | 8 GB | Tolerable on CPU; usable on a small GPU |
| + ComfyUI image generation | 16 GB + GPU | Don't try this on a CPU VPS |

For demos, BYOK to OpenAI/Anthropic is cheaper than running a big local model — visitors paste their own key, you pay for nothing.

---

## Troubleshooting

**Daemon won't start in public mode.** `EOS_NETWORK_AUTH_TOKEN` is empty or missing. Check `.env` and `docker compose config | grep EOS_NETWORK_AUTH_TOKEN`.

**HTTPS works but every request returns 401.** You're not sending the auth token. Browsers store it in `localStorage` after the first authenticated load — visit `https://your.domain/?token=<your-token>` once.

**Caddy fails to get a cert.** Port 80 must be reachable from the public internet for the HTTP-01 challenge. Check `ufw status` and your VPS firewall rules.

**Ollama is slow.** CPU inference on a small VPS is slow. Either upgrade to a GPU instance, switch to a smaller model (`phi3:mini` is the floor), or BYOK a cloud provider.

**Vault changes don't appear.** The watcher only sees files written by the host. If you're editing the vault from another container or a remote sync, make sure the file events propagate — bind mounts work, named volumes work, NFS often doesn't.
