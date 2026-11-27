"""Locate captured excerpts for quantitative assertions in research reports."""

from __future__ import annotations

import re
import string
from decimal import Decimal

from emptyos.sdk.markdown_render import strip_code
from emptyos.sdk.passages import query_terms


_SENTENCES = re.compile(r"[\r\n]+|(?<=[。！？])\s*(?=\S)(?!\[)|(?<=[.!?])\s+(?=\S)(?!\[)")
_CITATION = re.compile(r"(?<!\[)\[([0-9]{1,3})\](?!\()")
_CITATIONS_AFTER_SENTENCE = re.compile(
    r"([.!?。！？](?:[^\S\r\n]*\[[0-9]{1,3}\])+)(?=[^\S\r\n]+[^\s\[]|[\u3040-\u30ff\u3400-\u9fff])"
)
_NUMBER = r"[+−-]?[0-9]+(?:\.[0-9]+)?"
_UNIT = r"[%％]|percent\b|(?:×|x\b)(?!\s*[+−-]?(?:\d|\.\d))"
_FIGURE = re.compile(
    rf"(?<![a-z0-9_.,+−–-])({_NUMBER})\s*({_UNIT})",
    re.IGNORECASE,
)
_RANGE = re.compile(
    rf"{_NUMBER}\s*(?:{_UNIT})?\s*(?:[-–—~～至到]|\bto\b)\s*{_NUMBER}\s*(?:{_UNIT})"
    rf"|\bbetween\s+{_NUMBER}\s*(?:{_UNIT})?\s+and\s+{_NUMBER}\s*(?:{_UNIT})",
    re.IGNORECASE,
)
_PUNCTUATION_ENTITIES = str.maketrans({
    **{char: f"&#{ord(char)};" for char in string.punctuation},
    # Marked decodes numeric brackets before Assistant linkifies vault attachments.
    "[": "&lbrack;",
    "]": "&rbrack;",
})
_MAX_CLAIMS = 8
_MAX_SENTENCE = 400


def _figures(text: str) -> frozenset[tuple[Decimal, str]]:
    if _RANGE.search(text):
        return frozenset()
    return frozenset(
        (Decimal(number.replace("−", "-")), "%" if unit.lower() in ("%", "％", "percent") else "×")
        for number, unit in _FIGURE.findall(text)
    )


def _sentences(text: str):
    for part in _SENTENCES.split(text):
        sentence = " ".join(part.split())
        if sentence and len(sentence) <= _MAX_SENTENCE:
            yield sentence


def quantitative_excerpts(report: str, sources: list[dict]) -> str:
    """Render a bounded appendix with literal matches from the cited sources.

    A match means that a captured sentence contains the same quantities and
    shares terms with the claim. It gives readers something to inspect, without
    deciding whether the source supports the claim or its interpretation.
    """
    excerpts = {}
    for source in sources:
        items = []
        for sentence in _sentences(source["text"]):
            figures = _figures(sentence)
            if figures:
                items.append((sentence, figures, set(query_terms(sentence))))
        excerpts[source["n"]] = items

    rows = []
    seen = set()
    prose = _CITATIONS_AFTER_SENTENCE.sub(r"\1\n", strip_code(report))
    for claim in _sentences(prose):
        citations = list(dict.fromkeys(int(n) for n in _CITATION.findall(claim)))
        figures = _figures(claim)
        if not citations or not figures or claim in seen:
            continue
        seen.add(claim)
        terms = {term for term in query_terms(claim) if not term.isdigit()}
        lines = [f"- {claim.translate(_PUNCTUATION_ENTITIES)}"]
        for number in citations:
            if number not in excerpts:
                lines.append(f"  - Citation {number} · Source unavailable.")
                continue
            best = None
            best_overlap = 1
            for sentence, values, source_terms in excerpts[number]:
                overlap = len(terms & source_terms)
                if figures <= values and overlap > best_overlap:
                    best = sentence
                    best_overlap = overlap
            if best is None:
                lines.append(f"  - Source {number} · No matching excerpt in the captured text.")
            else:
                lines.append(f"  - Source {number} · {best.translate(_PUNCTUATION_ENTITIES)}")
        rows.append("\n".join(lines))
        if len(rows) >= _MAX_CLAIMS:
            break
    if not rows:
        return ""
    return (
        "\n\n### Quantitative claims and source excerpts\n\n"
        "Matches compare figures and shared terms in the captured text. "
        "Check the source for context.\n\n" + "\n".join(rows)
    )
