"""Read the primary PDF itself, never the lesson's copied transcript.

Bindings live with the lesson as primary_sources_json. Page numbers are explicit:
pdf_page is one-based physical position; printed_page is the source's label.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
from pathlib import Path

from emptyos.basepath import is_within_base

# Working request bounds, not claims about model capacity. Reject, never truncate.
MAX_PRIMARY_PAGES = 100
MAX_PRIMARY_CHARS = 100000
MAX_PDF_BYTES = 50 * 1024 * 1024
IMPLEMENTATION_ROOT = Path(__file__).resolve().parents[4]


class PrimarySourceError(ValueError):
    pass


def normalize(text: str) -> str:
    # PDF extractors disagree about spaces before punctuation ("HPT ," vs "HPT,").
    return re.sub(r'\s+([,.;:!?])', r'\1', ' '.join(text.split()))


def load_primary_sources(vault_root: Path, source: dict) -> dict | None:
    """Strict local PDF extraction; missing/broken declared originals stop generation."""
    payload = source.get('primary_sources_json')
    if payload is None:
        saved = source.get('reviewed_quiz_json')
        try:
            saved = json.loads(saved) if isinstance(saved, str) else saved
        except (ValueError, TypeError):
            saved = None  # The reviewed-bank validator will reject malformed payloads.
        has_primary_review = isinstance(saved, dict) and bool(saved.get('original_source_review') or saved.get('primary_source_sha256'))
        # A declared PDF must not quietly become a Chinese-note-only quiz.
        body = str(source.get('body_md') or '')
        cited_original = re.search(
            r'data-pdf-path\s*=|\[\[[^\]\n]+\]\]\s*pp?\.?\s*\d|'
            r'\[\[[^\]\n]+\.pdf(?:#|\||\]\])|\]\([^\n)]*\.pdf(?:#|\))', body, re.I)
        if (source.get('local_pdf') or re.search(r'\.pdf\b', str(source.get('source') or ''), re.I)
                or re.search(r'(?m)^## 手册英文原文', body) or cited_original or has_primary_review):
            raise PrimarySourceError('Bind the original PDF and its lesson pages before generating this lesson or quiz.')
        return None  # A standalone authored note is itself the source.
    try:
        specs = json.loads(payload) if isinstance(payload, str) else payload
        if not isinstance(specs, list) or not specs:
            raise ValueError('empty source bindings')
        from pypdf import PdfReader
        documents, blocks = [], []
        total_pages = 0
        for spec in specs:
            if not isinstance(spec, dict) or spec.get('language') != 'en':
                raise ValueError('an English primary-source binding is required')
            rel = spec.get('path')
            if not isinstance(rel, str) or Path(rel).is_absolute() or not rel.lower().endswith('.pdf'):
                raise ValueError('expected a vault-relative PDF path')
            if not is_within_base(rel, vault_root):
                raise ValueError('primary source is outside the vault')
            path = (vault_root / rel).resolve()
            if not path.is_file():
                raise ValueError('original PDF is not an available regular file')
            if path.stat().st_size > MAX_PDF_BYTES:
                raise ValueError('PDF is too large')
            raw = path.read_bytes()  # Immutable bytes bind extraction and fingerprint to the same version.
            reader = PdfReader(io.BytesIO(raw))
            pages = spec.get('pages')
            if not isinstance(pages, list) or not pages:
                raise ValueError('explicit lesson pages are required')
            total_pages += len(pages)
            if total_pages > MAX_PRIMARY_PAGES:
                raise ValueError('split the lesson into smaller page ranges')
            seen = set()
            for page in pages:
                if not isinstance(page, dict):
                    raise ValueError('invalid page mapping')
                number = page.get('pdf_page')
                if type(number) is not int or not 1 <= number <= len(reader.pages) or number in seen:
                    raise ValueError('invalid or duplicate physical PDF page')
                seen.add(number)
                label = page.get('printed_page')
                if type(label) not in (int, str) or not str(label).strip():
                    raise ValueError('printed page label is required')
                text = (reader.pages[number-1].extract_text() or '').strip()
                if not text:
                    raise ValueError(f'PDF page {number} has no text layer; OCR and review the original before using it')
                blocks.append(dict(path=rel, pdf_page=number, printed_page=label, text=text))
            documents.append(dict(path=rel, sha256=hashlib.sha256(raw).hexdigest(), pages=pages))
        if sum(len(b['text']) for b in blocks) > MAX_PRIMARY_CHARS:
            raise ValueError('primary source exceeds the review limit; split the lesson')
        fingerprint = hashlib.sha256(json.dumps(documents, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        return dict(blocks=blocks, documents=documents, sha256=fingerprint)
    except PrimarySourceError:
        raise
    except Exception as exc:
        raise PrimarySourceError(f'Cannot read the original English source: {exc}') from exc


def source_prompt(primary: dict, fencer=None) -> str:
    parts = []
    for i, b in enumerate(primary['blocks'], 1):
        label = f"{b['path']} — printed p.{b['printed_page']} (PDF page {b['pdf_page']})"
        content = fencer.wrap(b['text'], label=label) if fencer else b['text']
        parts.append(f'[S{i}] {label}\n{content}')
    return '\n\n'.join(parts)


def attach_primary_evidence(questions: list[dict], primary: dict) -> None:
    for q in questions:
        q['source_evidence'] = [dict(kind='handbook', path=b['path'], pdf_page=b['pdf_page'],
                                     printed_page=b['printed_page'], quote=b['text'])
                                for i in dict.fromkeys(q['evidence_ids']) for b in [primary['blocks'][i-1]]]


def reviewed_primary_errors(bank: dict, primary: dict) -> list[str]:
    """A saved bank's primary review expires when the original PDF changes."""
    review = bank.get('original_source_review')
    review = review if isinstance(review, dict) else {}
    # Compatibility with original-PDF human reviews made before explicit bindings.
    if (bank.get('primary_source_sha256') == primary['sha256']
            or (len(primary['documents']) == 1 and review.get('vault_path') == primary['documents'][0]['path']
                and review.get('sha256') == primary['documents'][0]['sha256'])):
        for q in bank['questions']:
            refs = q.get('source_evidence')
            if not isinstance(refs, list) or not refs:
                return ['The saved quiz lacks original-source evidence.']
            for ref in refs:
                if not isinstance(ref, dict) or not isinstance(ref.get('quote', ''), str):
                    return ['Invalid original-source evidence.']
                if ref.get('kind') not in ('handbook', 'simulation_implementation'):
                    return ['Unknown original-source evidence kind.']
                if ref['kind'] == 'simulation_implementation' and (
                        not isinstance(ref.get('path'), str) or not ref['path'].strip()
                        or not (ref.get('quote') or ref.get('quotes') or ref.get('note'))):
                    return ['Incomplete manually reviewed implementation evidence.']
                if ref['kind'] == 'simulation_implementation':
                    rel = ref['path'].replace('\\', '/')
                    if Path(rel).is_absolute() or not rel.startswith('apps/') or not is_within_base(rel, IMPLEMENTATION_ROOT):
                        return ['Implementation evidence is outside the application source tree.']
                    try:
                        file = IMPLEMENTATION_ROOT/rel
                        if not file.is_file() or file.stat().st_size > MAX_PDF_BYTES:
                            return ['The reviewed implementation source is unavailable or too large.']
                        digest = hashlib.sha256(file.read_bytes()).hexdigest()
                    except OSError:
                        return ['The reviewed implementation source is unavailable.']
                    if ref.get('sha256') != digest:
                        return ['The implementation source changed or has not been fingerprinted.']
                if ref.get('kind') == 'handbook' and (not normalize(ref.get('quote', '')) or not any(
                        str(b['printed_page']) == str(ref.get('printed_page'))
                        and ref.get('path', primary['documents'][0]['path'] if len(primary['documents']) == 1 else None) == b['path']
                        and normalize(ref.get('quote', '')) in normalize(b['text'])
                        for b in primary['blocks'])):
                    return ['The saved quiz evidence no longer matches the original pages.']
        return []
    return ['The original source changed or has not been reviewed for this quiz.']
