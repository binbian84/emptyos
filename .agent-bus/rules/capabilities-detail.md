---
paths:
  - "emptyos/capabilities/**"
  - "emptyos/speechlang.py"
  - "emptyos/cli/commands/send.py"
  - "plugins/edge-tts/**"
  - "plugins/voice-api/**"
  - "plugins/footage/**"
  - "plugins/translate/**"
  - "plugins/email-smtp/**"
  - "emptyos/sdk/i18n.py"
---

# Capabilities — provider notes behind the CLAUDE.md table

Moved out of CLAUDE.md § Architecture (2026-09-25). CLAUDE.md keeps the
capability → provider-chain table; the caveats live here.

- **speak** — edge-tts is **cloud**: an in-process client, but synthesis happens at Microsoft's endpoint, so it declares `trust = "service"`. A Chinese line is routed to edge-tts when the caller pinned nothing — kokoro's Mandarin measured 43% intelligible against edge-tts's 85% through a Whisper round-trip — so intelligible Mandarin here means an off-machine send. `emptyos/speechlang.py` owns the language rule. Every cloud `speak` send passes `emptyos/capabilities/speech_guard.py`, asked once per call by the speak chain before consent and before any provider runs: a scan keeps personal/secret-looking text on the device and a refusal skips every cloud voice whatever the chain order; `[speech] cloud_enabled` (env `EOS_SPEECH_CLOUD_ENABLED`) and the Settings switch are a kill switch read per call; a failed cloud voice is not retried in pass 2, falls back and alerts; each send (written before the text leaves), refusal and failure is audited to `data/speech/cloud-audit.jsonl` (length, app, time, never the text). `[speech] cloud_sources` + `cloud_max_chars` (set by the hosted build) admit only a declared `source="word"`/`"lesson"` via `BaseApp.speak(..., source=)`; the dictionary declares `word` only for a definition-pack headword or picture name.
- **search** — two lessons measured 2026-11-14 on a 24,805-note vault.
  - **A ripgrep pass is CPU-bound and uses every core, so concurrent passes cost their sum.** One pass took about 0.5 s whatever it looked for and 3.9 s on one thread; seven passes run with `asyncio.gather` took about seven times one. Reading fewer files afterwards changed nothing measurable (0.1-0.5 s of a 1.5-4 s search). To make a text search faster, cut the number of passes: note-text search now tallies every word in one pass (`grep_search.py` `mode="tally"`) plus one for the phrase. A tally prints a line per match, so it carries a size and a time bound and answers `{"tally": False}` past either; it never raises, because a raise hands the question to the next provider, which at a terminal is the person.
  - **`es.exe` writes paths in the console code page and prints every other character as `?`.** A file with a Chinese name came back as a path that does not exist: no date, no size, cannot be shown or opened. On the vault that was 134 of the 300 newest files, and a 20x over-fetch hid it as "a few unreadable rows". Run it with `-cp 65001`; a build that refuses the switch exits 6, which the probe reads (`EverythingSearchProvider._probe_reachable`). When rows of a file listing have no metadata, check the tool's output encoding before blaming the index.
  - **The search app's ranked `search.find` (`_search`) is a recall tool, not a relevance filter: it splits the query into words, keeps two-letter ones, and matches them as substrings.** A term with no real hits still comes back with notes: `zzqqxx-no-such-word` returned a practice log and test fixtures for holding "no" or "such" (2026-11-14, Work's source picker). A caller that treats its top results as "notes about X" must check each note holds X itself; Work does it with `mentions_term` (whole words, a plural counts) in `apps/public/labs/work/app.py`. Ask once per term, too: the query keeps at most 8 keywords, so a joined query of four terms drops the last term's words.
- **browse** — playwright (headless Chromium), no human fallback; raises when no provider, the app catches.
- **send** — email-smtp (outbound email, incl. `attachments=[abs paths]`) → human (interactive: deliver by hand). Outbound to third parties → consent gate + leak-scan apply; SMS/Resend/SES plug in here. **The general entry point is `eos send`, a CLI on purpose** — outbound is permanently human-gated, and an HTTP route would be POST-able by any page/agent/`[DO:]` token, so one does not exist. An app may still wire the capability for its own domain (`bookme` does, for booking confirmations).
- **footage** — footage plugin: pexels → pixabay (keyword → downloaded royalty-free clip, content-addressed cache) → human (supply a file). Dark until an API key is set; cloud providers consent-gated. **Built but unconsumed** — no app declares or calls it (verified 2026-08-28); the intended consumers are staged-generation pipelines (MV / podcast slideshow), which still source clips directly.
- **translate** — `translate` plugin: NLLB-200 (local, deterministic, ~200 langs via CTranslate2) → `llm-translate` (think-backed fallback, any language). No human fallback. English is the single authored language; everything else is derived + cached (`data/i18n/`). Powers the UI-chrome layer (`eos-i18n.js`) + `BaseApp.translate()`. See `emptyos/sdk/i18n.py`.
- **pronounce** — no human fallback: a human can't score per-phone accuracy by ear.
- **model** — domains `articulated` (joints) / `static_mesh` (single rigid body); cloud providers (Articraft API, MeshyAI) plug in here.
- **artifact** — shapes: `3d-scene` (Three.js), `immersive-scene` (modern Three.js ESM — PBR + bloom + GLSL), `svg-diagram`, `schematic`, `network-graph` (vis-network), `chart` (Chart.js), `anim-explainer`, `slide-deck` (reveal.js), `math-explainer` (KaTeX), `mermaid`, `game-2d` (Kaboom.js). Cloud "render via claude.ai artifacts" backends plug in here.
