# Queue drains and large-batch playbooks

Moved verbatim out of SKILL.md § Delta disposition (2026-11-28). Open the
section for the queue or situation in front of you.

## Native provider export fast paths

For a complete Claude data export, build the resumable queue before opening
individual conversations:

```powershell
python .agents/skills/eos-ai-conversation-ingest/scripts/claude_export_queue.py build `
  --export data/imports/<export-folder> `
  --config emptyos.toml `
  --output data/imports/<export-folder>/ingestion-queue.json
```

The helper streams large `conversations.json` arrays, reads the ledger through
the EmptyOS vault API, and treats only the first provider UUID on each completed
ledger row as processed. UUIDs in `next:` pointers are not processed IDs. Use
`render --id <provider-id> --captured-at <ISO timestamp>` to render an exact,
hashed source note for the next queue item. Add `--private` for sensitive work,
financial, health, relationship, or identifying material.

Process the rendered item through the normal atomic sequence below. The queue
is telemetry, not proof of ingestion: do not advance until source readback,
digest, derived routing, and the ledger entry all succeed.
Claude native-export digests use
`YYYY-MM-DD-<slug>--<provider-id-short>.md`. Titles are not identities: same-day
`Untitled` and generated-title collisions are common. Older title-only digest
paths remain valid legacy locations, but no new native-export write may target
one.

For a ChatGPT data-export ZIP, use the provider-native sharded JSON directly.
Do not fall back to scrolling the browser list when the ZIP is available:

```powershell
python .agents/skills/eos-ai-conversation-ingest/scripts/chatgpt_export_queue.py build `
  --export "C:/path/to/chatgpt-export.zip" `
  --config emptyos.toml `
  --output data/imports/<export-folder>/ingestion-queue.json
```

The ChatGPT queue helper reads every `conversations-NNN.json` member without
bulk-extracting unrelated binary assets. It renders the selected mapping
branch first and then every remaining exported message node as
alternate-branch evidence. Use `render --id <provider-id> --captured-at <ISO
timestamp>` for the next item, and add `--private` whenever the conversation
is sensitive.

During reviewed apply, the deterministic writer resolves each conversation's
provider asset IDs against the ZIP, writes every recoverable original to a
conversation-scoped `originals/chatgpt/assets/<id-short>/` path through
`POST /api/vault/write-bytes`, and verifies its SHA-256 by byte readback. The
source note records the Vault path, provider asset ID, size, and hash. Mark the
source `export-native` only when every referenced binary is recovered and
verified; otherwise describe the unavailable payload and keep fidelity
`partial`. Never bulk-copy unreferenced ZIP members into the Vault.

The queue also reports `exact_content_duplicate_groups`. ChatGPT can export
different conversation UUIDs that reuse the same selected/alternate message
content. Keep a source and ledger receipt for every provider ID, but route
durable deltas only from the group's `canonical_provider_id`. Each noncanonical
digest must name the canonical conversation and use `duplicate-of` for repeated
domains; do not repeat fact checking or mutate the same living note again.

## Optional local candidate staging for large queues

For a large native-export backlog, semantic review may be staged with the
configured local Ollama model:

```powershell
python .agents/skills/eos-ai-conversation-ingest/scripts/generate_candidate_specs.py `
  --provider chatgpt `
  --export "C:/path/to/chatgpt-export.zip" `
  --queue data/imports/<export-folder>/ingestion-queue.json `
  --output data/imports/<export-folder>/candidate-specs.json `
  --limit 10
```

This helper is deliberately read-only with respect to the Vault. It renders
the native source locally, treats conversation content as untrusted data,
requires exactly one classification for every routing domain, and atomically
checkpoints a resumable candidate file after each conversation. Native-export
candidates default to `private` regardless of the model's privacy suggestion.

`candidate_review.safe_auto_apply` is a triage signal, not authorization or
proof of completion. It can be true only for small, complete, attachment-free,
high-confidence conversations with no non-transient delta, review flag, or
external fact check. Review the candidate, search living-note destinations
when any durable domain is present, perform required fact checks, and correct
the spec before applying it.

Only the deterministic writer may mutate the Vault:

```powershell
python .agents/skills/eos-ai-conversation-ingest/scripts/apply_native_export_batch.py `
  --provider chatgpt `
  --export "C:/path/to/chatgpt-export.zip" `
  --spec data/imports/<export-folder>/reviewed-specs.json
```

The apply helper must return successful source, digest, derived/disposition,
and ledger receipts with readback. A generated candidate alone never advances
the ledger. Every runner emits exactly one agent-cli envelope on stdout —
`{ok, code, message, data}` — on success and on refusal alike, so a failure is
readable rather than a traceback (`.claude/rules/agent-cli.md`).

**A multi-item spec is not atomic, and `ok: false` does not mean nothing was
written.** The writer applies each spec item in turn and refuses at the item
that fails its prospective evidence-graph audit, so every item *before* that
one has already landed — source, digest, derived, ledger, backup, all four
layers complete. The envelope then reports only the refused item, which reads
like a whole-batch rejection and is not one. After any non-`ok` batch, query
the Vault for the items you sent before re-running: re-applying an item that
already succeeded aborts on its existing backup
(`RuntimeError: Unexpected existing content at 99_Attachments/temp-backup/…`),
which is the writer refusing to overwrite evidence, not a new fault. Above all,
do not read a refusal as licence to retry the batch unchanged.

## Another session may be digesting the same records

The Vault has no write lock across sessions, and this backlog is large enough
that two agents can reasonably be pointed at it at once. Last-write-wins, so a
second session re-digesting the same conversation silently replaces the first's
digest — the note stays structurally valid and the ledger row is reused, which
is exactly why it is invisible unless you look for it.

Check for it explicitly; the whole procedure is three cheap reads:

1. **Before a batch**, rebuild whatever manifest tracks your set and note which
   records are already complete.
2. **Immediately before writing**, rebuild again and drop any record that
   became complete in between. That gap is minutes, not hours.
3. **After writing**, compare each note's `digested_at` against your own write
   time, and its `## Digest` length against the digest you sent. A timestamp
   that is not yours, or a length that is not the one you supplied, means
   someone else owns that record now.

If a collision is confirmed, **stop and surface it rather than rewriting**. Two
sessions overwriting each other converge on nothing, and the loser is whichever
ran first — which may be the better digest. Preserve your findings on disk, say
which records are contested, and let the human decide who owns the range.
Splitting the work by conversation date (one session forward, one backward)
separates them for a while but does not hold once the two meet.

## A Vault-relative path is an API payload, never a local join

**The daemon is the only writer.** A string like
`30_Resources/Technology/Methodology/<note>.md` is an argument to
`/api/vault/write`; it is never joined to a local root. Every local artifact
these scripts produce lives in `data/imports/<key>/` as `staging-*.md`,
`digest-*.md`, or `derived-*.md`.

This is not hypothetical hygiene. Four throwaway `apply-*.py` scripts computed
`REPO = Path(__file__).resolve().parents[2]` and then wrote their staging text
to `REPO / <vault-relative path>` — producing shadow copies of four notes at
the *repository* root, ~30 minutes stale relative to the real Vault write that
followed. The same scripts got their append targets right two lines away, so
the correct convention was already present in the file; only the create case
drifted.

**A `/` in a note title is not a path separator.** The same batch pasted the
title `Import/export and mutation transaction contract` straight into a path
literal, and `/api/vault/write` did exactly what it was asked: it created an
`Import/` directory holding one file, inside a folder of fifty flat siblings.
Sanitise the title before it becomes a path — but note that
`require_path_segment` from `emptyos.sdk.utils` is the wrong tool: its regex
forbids spaces, and every note in these folders has spaces in its filename.
It guards slug-shaped ids, not titles.

After each evidence audit, build the semantic routing-review queue:

```powershell
python .agents/skills/eos-ai-conversation-ingest/scripts/build_routing_review_queue.py `
  --audit data/imports/<export-folder>/evidence-audit.json `
  --output data/imports/<export-folder>/routing-review-queue.json
```

Process this queue atomically like the provider queue. It contains structurally
legacy records plus records whose no-mutation claim lacks search/comparison
evidence. A schema-complete count is not a substitute for an empty routing
review queue.

For routing-only backfill of an already verified immutable archive, set
`reuse_existing_source: true` in the reviewed native-export spec. The writer
may reuse it only when its provider ID, archive contract, body hash, internal
message count, and native-export message count all agree. Never regenerate or
overwrite a historical source merely to revise its digest/routing outcome.

Two invocation traps, both of which read as something other than what they are:

- **`--export` takes the `conversations.json` file, not the batch folder.**
  Passing the folder raises a `PermissionError` that the envelope reports as
  `daemon_unreachable`, which sends you to check a daemon that is fine.
- **`repair_source_digest_link: true` is silently ignored without
  `reuse_existing_source: true`.** It is read inside that branch only — no
  error, no receipt field, and the legacy digest keeps the `related:` link, so
  the auditor goes on reading the stale note. Set both, always.

If a just-applied ChatGPT source was falsely forced to `partial` because a
staging inventory saw `sediment://` pointers before the reviewed writer resolved
their ZIP members, stop and reconcile the asset receipts immediately. Set
`repair_source_capture_metadata: true` only after every referenced asset was
written and hash-verified. The applier accepts the repair only when it can
reverse exactly one injected `Unavailable payloads` block, change only
`capture_fidelity`, `raw_status`, and the body hash in frontmatter, preserve all
provider message evidence byte-for-byte, and back up the superseded source.

## Draining `digest-contained-search-review`

The bulk of that queue is one defect: a `digest-contained` row asserted with no
search receipt. The fix is a single table cell, not a re-digest, so it has its
own pair of scripts. Do not route these through
`apply_native_export_batch.py` — for digests written in a foreign format it
would rewrite the whole note, lossily, to add one column.

```powershell
python .agents/skills/eos-ai-conversation-ingest/scripts/stage_routing_evidence.py `
  --queue data/imports/<export-folder>/routing-review-queue.json `
  --output data/imports/<export-folder>/routing-evidence-staged.json --limit 400

python .agents/skills/eos-ai-conversation-ingest/scripts/apply_routing_evidence_batch.py `
  --staged data/imports/<export-folder>/routing-evidence-staged.json --limit 60
```

The stager reads the Vault and never writes to it; the writer writes and never
reasons. Staging is resumable — the output is rewritten after every item and a
re-run skips what is already done, so an interrupted run costs nothing and a
transient daemon error retries itself.

Four rules this pair encodes, each of which cost something to learn:

- **The disposition is always `digest-contained`.** The local model may record
  an opinion that an existing note already covers the delta, but it never acts
  on it. Measured on the first three upgrades it proposed, it was wrong three
  times out of three — matching topic adjacency and routing boilerplate, not
  content. Leaving a fact in the digest changes nothing; asserting the vault
  already holds it changes meaning, and the auditor validates only that the
  target *exists*. Promote `model_suggests_reuse` rows by hand or not at all.
- **`checked:` names only notes actually read.** The auditor never opens those
  paths, so nothing but this discipline makes the citation worth anything.
  Conversation archives, backups, PDF extracts and sync-conflict copies are
  filtered out — citing one as the place a fact already lives satisfies the
  grammar while saying nothing.
- **Patching is scoped to the disposition section by name.** `## Domain
  coverage` is also a table headed `Domain` with domain labels down column
  one; a document-wide row match rewrites it too, and `domain_statuses` keeps
  passing because it reads by position.
- **An ambiguous row is refused, not guessed.** Cell count cannot distinguish
  a five-column row from a four-column row whose reason contains a pipe —
  `markdown_table_cells` splits on the raw character and the `\|` that
  `routing_table` writes does not survive the read back.

Verify a batch by diffing a patched digest against the backup the writer left
in `99_Attachments/temp-backup/`, then re-running the evidence audit and
rebuilding the queue. A falling `routing_review_required` is the only proof
that counts.

## Completing legacy digests (`semantic-routing-review`)

A digest written before the v4 contract fails on `missing-domain-coverage`,
`missing-evidence-chain`, `domain-coverage-incomplete` and
`derived-notes-frontmatter-missing`. That reads like "re-digest it" and is
not: the digest, decisions, fact-check and routing note already exist and were
reviewed once. Only the later machinery is absent.

```powershell
python .agents/skills/eos-ai-conversation-ingest/scripts/stage_legacy_schema.py `
  --queue data/imports/<export-folder>/routing-review-queue.json `
  --output data/imports/<export-folder>/legacy-schema-staged.json --limit 200

python .agents/skills/eos-ai-conversation-ingest/scripts/apply_legacy_schema_batch.py `
  --staged data/imports/<export-folder>/legacy-schema-staged.json `
  --queue data/imports/<export-folder>/routing-review-queue.json --limit 25
```

The local model classifies the fifteen domains against prose that already
exists; it never writes prose. The writer inserts the coverage table, the
evidence chain and the `derived_notes:` key around that text without changing
a word of it.

**Then run the routing-evidence pair over the same records.** Completing the
coverage table is what first makes a legacy record's deltas visible, and the
writer emits their disposition rows with the receipt cell left as a
placeholder — deliberately, because earning a receipt means searching the
Vault. A legacy record graduates into an ordinary routing-review record and is
held to the same bar as a fresh one. Skipping this step leaves the record
looking structurally complete while still owing every receipt.

Two failure modes worth knowing before running it at scale: the classifier
will not return all fifteen rows in one response (it is asked only for the
domains it can evidence, and the rest default to `not-present` with a note
saying so), and a record already completed will refuse on the staleness check
if you re-apply stale staging — re-stage with `--force` rather than fighting
it.

## Draining a project cluster

Some conversations are not independent records: they are one project, spread
over days, where a decision made on day 6 silently invalidates what day 2
concluded. Digest them one at a time in queue order and you port snapshots
instead of conclusions — which is the failure mode that shipped a 48 % error in
an exposure calculator for a year.

**A per-record gate cannot see a cluster.** Measured 2026-08-06 on the
EMFieldCalc arc: 34 conversations, T1's thin-digest gate flags **18** — 53 %
recall. The 16 it misses are not better digested; eleven have fewer than seven
messages and five cross 300 characters by a handful. The largest digest in the
whole eight-day project was 567 characters. Any threshold on one record will do
this, because a short conversation inside a long project is normal.

1. **Find the membership marker.** A durable identifier the records already
   share — a project tag, an artefact filename, a paper. Corroborate it with a
   second, structurally different detection before trusting the boundary; the
   tag scan and the filename scan agreeing on the same 34 is what made that
   count worth acting on. One method alone has produced a confident wrong
   number repeatedly in this backlog.
2. **Build a manifest, don't hold it in your head.** Date-ordered, with message
   count, digest size, gate flag and *source size* per record. It is what makes
   the work resumable across sessions and what lets you measure progress
   instead of estimating it. `data/imports/t2-work/build_cluster.py` is the
   worked example; re-run it to see the count move.
3. **Check the extracted size before committing to a record.** These archives
   inline the whole artefact on every turn, so compression is wildly uneven —
   `arc_extract.py` took one record from 219 KB to 23 KB (11 %) and the next
   from 82 KB to 63 KB (77 %), because the second was mostly prose. A 63 KB arc
   is a session's reading on its own; find that out before you start, not after.
4. **Work it in date order and read to the end of each conversation.** The
   defect lives in the gap between what a conversation *tried* and what it
   *concluded* (`/eos-agent-diff-review`).
5. **Repeat the cluster tag in every spec.** The writer rewrites `tags:`
   wholesale, so a marker survives only if the spec carries it — see below.

**The cluster marker is fragile in the one direction nobody checks.** A
re-digest that improves a record can silently evict it from its group: the note
reads *better* afterwards, and nothing reported that it left. `02741e03` — the
64-message record that found the error above — lost `emfieldcalc` when it was
properly digested, and was invisible to a cluster scan until the tag was
restored by hand. The writer now prints a stderr warning naming any non-churn
tag the predecessor carried and the spec drops, and records it as
`digest.dropped_carryover_tags` in the receipt. It is advisory: dropping a tag
is often right, the point is that it should be a decision rather than a side
effect. Sibling segments of a deliberately split conversation are excluded, so
the cross-linked pair does not report forever.
