"""One definition of "the same note text" for every editor that saves a note.

The phone (notebook ``/api/save``) and the web note editor
(``/api/vault/write``) both send the fingerprint of the text an edit started
from, and a note that changed in between is refused rather than written over.
That only works while every surface fingerprints the same thing, so the rule
lives here once:

- the text is the file's UTF-8 characters with each ``\\r\\n`` read as ``\\n``,
  so a note saved on Windows and the same words saved elsewhere agree;
- a save over an existing note is written back in that note's line endings:
  CRLF throughout if the file has any CRLF, else LF. For a file with one
  consistent ending (nearly all), only the lines that changed differ on disk;
  a mixed-ending file comes back uniformly CRLF.

Stdlib only: the kernel-side web routes import it, and they must not pull in
``emptyos.sdk`` (which imports ``base_app``).
"""

from __future__ import annotations

import hashlib
from pathlib import Path


def fingerprint(text: str) -> str:
    """SHA-256 hex of the note's text, line endings read as ``\\n``."""
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def read_exact(path: Path) -> tuple[str, bool]:
    """The note's text with ``\\n`` line endings, and whether the file uses ``\\r\\n``.

    Read as bytes: a text-mode read hides the file's own endings, and a save
    would then rewrite every line of a Windows-made note. Blocking; raises
    ``OSError`` or ``UnicodeDecodeError``.
    """
    raw = path.read_bytes().decode("utf-8")
    return raw.replace("\r\n", "\n"), "\r\n" in raw


def encode_like(text: str, crlf: bool) -> bytes:
    """``text`` as the bytes of a note that uses ``\\r\\n`` when ``crlf``, else ``\\n``."""
    text = text.replace("\r\n", "\n")
    return (text.replace("\n", "\r\n") if crlf else text).encode("utf-8")
