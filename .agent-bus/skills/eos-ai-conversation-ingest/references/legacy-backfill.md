# Legacy audit and backfill

Moved verbatim out of SKILL.md (2026-11-28).


Run:

```powershell
python .agents/skills/eos-ai-conversation-ingest/scripts/audit_conversation_archive.py `
  --root "{vault}/30_Resources/conversations" --format markdown
```

The scanner is read-only. It classifies, but does not rename or rewrite,
legacy notes.

After strengthening the digest or evidence contract, audit processed native
exports through the API:

```powershell
python .agents/skills/eos-ai-conversation-ingest/scripts/audit_evidence_graph.py `
  --export data/imports/<export-folder> `
  --config emptyos.toml `
  --output data/imports/<export-folder>/evidence-audit.json
```

When the user-owned daemon is offline, keep the audit read-only and point both
the evidence audit and queue build at the mounted vault directly:

```powershell
python .agents/skills/eos-ai-conversation-ingest/scripts/audit_evidence_graph.py `
  --export data/imports/<export-folder> `
  --vault-root "{vault}" `
  --output data/imports/<export-folder>/evidence-audit.json

python .agents/skills/eos-ai-conversation-ingest/scripts/claude_export_queue.py build `
  --export data/imports/<export-folder> `
  --vault-root "{vault}" `
  --output data/imports/<export-folder>/coverage-queue.json
```

Direct mode resolves every requested note beneath `--vault-root` and rejects
absolute or escaping paths. It is a read-only fallback, not a second evidence
store.

This audit verifies expected source/digest paths, source-contract fields,
read-back hashes, message counts, all domain rows, required digest sections,
provider IDs, and reciprocal links for `derived_notes`. Treat its output as a
backfill queue, not permission to rewrite or delete legacy notes.

Legacy rules:

- A turn-by-turn note without provider identity, message count, fidelity, and a
  verified body hash is `legacy-unverified`, not a complete source archive.
- A summary or digest is `digest-only`; never reconstruct a raw archive from it.
- When the provider chat still exists, capture a fresh source archive and link
  the old digest to it.
- When the source no longer exists, keep the note and record
  `source-unavailable`. Missing provenance is information, not a reason to
  delete the note.
- Resolve duplicate source archives by identity and hash only after human
  review. Never auto-delete vault files.
- Resolve a proven wrong-full-UUID record with the explicit append-only
  `provider-identity-alias` receipt above; keep both historical and canonical
  source links in that receipt.
