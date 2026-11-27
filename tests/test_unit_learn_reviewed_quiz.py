"""Reviewed quizzes remain usable without a model and cannot silently drift."""
import asyncio
import hashlib
import json

import pytest
from helpers import load_app_module

srs = load_app_module('learn', 'srs')
SOURCE = 'Cheating prevents a retake for six weeks. Each attempt has a fee.'


def bank():
    return dict(version=1, reviewed=True, source_sha256=hashlib.sha256(SOURCE.encode()).hexdigest(),
                questions=[dict(q='Which condition triggers the stated six-week penalty?',
                  options=dict(A='Cheating', B='Ordinary failure', C='Changing language', D='Doing practice items'),
                  answer='A', explanation='The stated restriction concerns cheating.', evidence=[SOURCE])])


class App:
    _generate_quiz_for_slug = srs._generate_quiz_for_slug
    def __init__(self, payload, source=SOURCE):
        self.source = dict(title='Lesson', body_md=source, reviewed_quiz_json=payload)
    async def _resolve_lesson_source(self, slug):
        return self.source
    async def think(self, *args, **kwargs):
        pytest.fail('Reviewed banks must not call any model, including on invalid/stale banks')


def test_reviewed_bank_is_used_before_model_or_cache(tmp_path):
    app = App(json.dumps(bank()))
    # No cache directory is needed: the bank is the durable source.
    got = asyncio.run(app._generate_quiz_for_slug('lesson'))
    assert got['origin'] == 'reviewed_bank'
    assert got['slug'] == 'lesson'
    assert got['questions'] == bank()['questions']


def test_changed_source_requires_review_without_model_fallback():
    got = asyncio.run(App(bank(), SOURCE+' Additional material.')._generate_quiz_for_slug('lesson'))
    assert got.get('review_required') is True and 'questions' not in got


@pytest.mark.parametrize('payload', ['{bad json', [], {}, dict(version=1, reviewed='true'),
    {**bank(), 'questions': []},
    {**bank(), 'questions': [{**bank()['questions'][0], 'evidence': ['Made-up source text.']}]},
])
def test_invalid_bank_does_not_fall_back_to_model(payload):
    got = asyncio.run(App(payload)._generate_quiz_for_slug('lesson'))
    assert got.get('review_required') is True and 'questions' not in got


def test_missing_bank_keeps_existing_generation_path():
    assert srs._reviewed_quiz({}, SOURCE, 1) is None


def test_lesson_resolver_passes_reviewed_bank_from_note_properties():
    app_module = load_app_module('learn', 'app')
    payload = json.dumps(bank())
    class SourceApp:
        async def call_app(self, *args, **kwargs):
            return dict(body=SOURCE, properties=dict(title='Lesson', reviewed_quiz_json=payload))
    source = asyncio.run(app_module.LearnApp._resolve_lesson_source(SourceApp(), 'lesson'))
    assert source['reviewed_quiz_json'] == payload
    assert srs._reviewed_quiz(source, SOURCE, 1)['questions'] == bank()['questions']
