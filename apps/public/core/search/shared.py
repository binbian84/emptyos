"""search — module-level constants + pure helpers shared across helper modules.

Extracted from app.py so helper modules (semantic, indexer) can import these
directly without cycling through the spine `.app` module.

Pure functions only — no `self`, no kernel access, no I/O.
"""

from __future__ import annotations

from emptyos.frontmatter import strip_frontmatter

# Names what a note's vector covers. The index manifest stamps it on every entry
# (indexer.py), so changing what `embed_text` returns, or semantic's
# _EMBED_TEXT_LIMIT, needs a new value here: entries carrying another value are
# re-read and re-embedded by the sweep while their old vectors keep serving.
EMBED_TEXT_VERSION = "body-1500"


def embed_text(text: str, limit: int) -> str:
    """The part of a note that gets embedded: its body head, frontmatter removed.

    The cut used to apply to the raw file. On KB notes frontmatter takes a
    median ~500 of the 1,500 characters (up to ~800), so sections further down
    were never embedded. In an offline run on 2026-11-28 (harness not in the
    repo; rag-eval run 20261127T160532-ee9980's four KB cases over the 12,000
    served candidates), one of the four cases moved into the top 5 and the
    Method-1 question's two notes rose from #21/#19 to #2/#1; one case fell
    from #1 to #3. Four cases is a small sample.

    A note that is frontmatter and nothing else keeps its raw head, so it does
    not drop out of the index.
    """
    body = strip_frontmatter(text)
    if not body.strip():
        body = text
    return body[:limit]
