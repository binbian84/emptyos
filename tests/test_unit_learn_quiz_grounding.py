"""Only source-verified questions may be served or cached."""
import asyncio
import json

import pytest
from helpers import load_app_module

srs = load_app_module('learn', 'srs')

CASES = [
    ('Each attempt has a fee. Cheating prevents a retake for six weeks.',
     'An ordinary failed attempt requires a six-week wait.',
     'The six-week restriction is for cheating.', 'Cheating penalty was generalized to all failures.'),
    ('The 60 km/h car hits at 5 km/h; the 65 km/h car hits at 32 km/h.',
     'The second impact is 32 km/h faster.', 'The second car hits at 32 km/h.',
     'An absolute impact speed was changed into a difference.'),
    ('The bank has 27 questions. Each mock exam scores 15 formal items and passes at 12 points.',
     'The pass mark is 12 out of 27.', 'The mock pass mark is 12 out of 15.',
     'The bank size was substituted for the exam denominator.'),
]


def question(source, answer):
    return dict(q='Which statement is supported by the lesson?',
                options=dict(A=answer, B='Alternative B', C='Alternative C', D='Alternative D'),
                answer='A', explanation=answer, evidence_ids=[1], evidence=[source])


def verdict(ok=True, issue=''):
    return {'verdicts': [dict(index=0, correct_option='A', supported=ok, single_answer=ok,
                              explanation_supported=ok, issue=issue)]}


class QuizApp:
    _generate_quiz_for_slug = srs._generate_quiz_for_slug

    def __init__(self, directory, source, responses):
        self._quiz_cache_dir, self.source, self.responses = directory, source, iter(responses)
        self.calls = []
        self.solve_option = 'A'

    async def _resolve_lesson_source(self, slug):
        return dict(title='Test lesson', body_md=self.source)

    async def think(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        if kwargs['system'] == srs.QUIZ_SOLVE_SYSTEM:
            return json.dumps({'answers': [dict(index=0, correct_option=self.solve_option,
                                                source_answer=self.source, evidence_ids=[1])]})
        return json.dumps(next(self.responses))

    def log_warn(self, message):
        raise AssertionError(message)


@pytest.mark.parametrize('source,bad,good,issue', CASES)
def test_reviewer_rejects_bad_draft_then_only_replacement_is_cached(tmp_path, source, bad, good, issue):
    app = QuizApp(tmp_path, source, [dict(questions=[question(source, bad)]), verdict(False, issue),
                                   dict(questions=[question(source, good)]), verdict()])
    result = asyncio.run(app._generate_quiz_for_slug('test'))
    assert result['questions'][0]['options']['A'] == good
    assert len(app.calls) == 6
    assert app.calls[1][1]['system'] == srs.QUIZ_SOLVE_SYSTEM
    assert source in app.calls[1][0] and bad in app.calls[1][0]
    assert '"answer"' not in app.calls[1][0]  # auditor must solve before seeing a marked answer
    assert '"explanation"' not in app.calls[1][0]
    assert '"evidence"' not in app.calls[1][0]
    assert issue in app.calls[3][0]  # repair receives the actual failed audit
    assert good in next(tmp_path.glob('*.json')).read_text(encoding='utf-8')
    cached = asyncio.run(app._generate_quiz_for_slug('test'))
    assert cached['cached'] is True and cached['questions'] == result['questions']
    assert len(app.calls) == 6


@pytest.mark.parametrize('review', [None, {}, {'verdicts': []},
    {'verdicts': [dict(index=True, supported=True, single_answer=True, explanation_supported=True)]},
    {'verdicts': [dict(index=0, correct_option='A', supported='true', single_answer=True, explanation_supported=True)]},
    {'verdicts': [dict(index=0, correct_option='B', supported=True, single_answer=True, explanation_supported=True)]},
    verdict(False, 'Unsupported claim')])
def test_failed_or_incomplete_review_never_returns_or_caches_questions(tmp_path, review):
    source = CASES[0][0]
    draft = dict(questions=[question(source, CASES[0][1])])
    app = QuizApp(tmp_path, source, [draft, review, draft, review])
    result = asyncio.run(app._generate_quiz_for_slug('test'))
    assert result.get('verification_failed') is True and 'questions' not in result
    assert not list(tmp_path.glob('*.json'))


def test_fabricated_evidence_is_rejected_before_semantic_review(tmp_path):
    source = CASES[0][0]
    draft = dict(questions=[question('All failures require a six-week wait.', CASES[0][1])])
    draft['questions'][0]['evidence_ids'] = [999]
    app = QuizApp(tmp_path, source, [draft, draft])
    result = asyncio.run(app._generate_quiz_for_slug('test'))
    assert result.get('verification_failed') is True
    assert len(app.calls) == 2 and all(c[1]['system'] != srs.QUIZ_REVIEW_SYSTEM for c in app.calls)
    assert not list(tmp_path.glob('*.json'))


def test_source_ids_resolve_to_original_table_not_model_quotation():
    source = '| Right turn | 4 seconds from right | 6 seconds from left |'
    q = question('Invented table with a missing right-hand value.', '6 seconds from left')
    srs._quiz_attach_evidence([q], [source])
    assert q['evidence'] == [source]
    assert srs._quiz_errors([q], 1, source) == []
    q['evidence'] = ['Invented table with a missing right-hand value.']
    assert srs._quiz_errors([q], 1, source)


def test_cached_quiz_without_verification_is_not_served(tmp_path):
    source = CASES[0][0]
    good = dict(questions=[question(source, CASES[0][2])])
    app = QuizApp(tmp_path, source, [good, verdict(), good, verdict()])
    asyncio.run(app._generate_quiz_for_slug('test'))
    cache = next(tmp_path.glob('*.json'))
    data = json.loads(cache.read_text(encoding='utf-8'))
    data.pop('verification_version')
    data['questions'][0]['options']['A'] = CASES[0][1]
    cache.write_text(json.dumps(data), encoding='utf-8')
    result = asyncio.run(app._generate_quiz_for_slug('test'))
    assert result['cached'] is False and result['questions'] == good['questions']
    assert len(app.calls) == 6


def test_source_solver_disagreement_never_reaches_explanation_review_or_cache(tmp_path):
    source = CASES[0][0]
    draft = dict(questions=[question(source, CASES[0][1])])
    draft['questions'][0]['correct_answer'] = 'A'
    draft['questions'][0]['metadata'] = {'correct': 'A'}
    app = QuizApp(tmp_path, source, [draft, draft])
    app.solve_option = 'C'
    result = asyncio.run(app._generate_quiz_for_slug('test'))
    assert result.get('verification_failed') is True
    assert not list(tmp_path.glob('*.json'))
    for prompt, kwargs in app.calls:
        assert kwargs['system'] != srs.QUIZ_REVIEW_SYSTEM
        if kwargs['system'] == srs.QUIZ_SOLVE_SYSTEM:
            assert '"explanation"' not in prompt and '"evidence"' not in prompt
            assert '"correct_answer"' not in prompt and '"metadata"' not in prompt


def test_short_source_can_be_verified_and_large_evidence_is_not_repeated_in_review(tmp_path):
    for source in ['Ice cold.', 'Long source sentence. ' * 250]:
        # Pin single-question content here; a large valid source should be sent only once per audit.
        q = question(source, 'Source fact')
        srs._quiz_attach_evidence([q], [source])
        assert srs._quiz_errors([q], 1, source) == []
    app = QuizApp(tmp_path, 'Ice cold.', [dict(questions=[question('Ice cold.', 'Ice cold.')]), verdict()])
    assert not asyncio.run(app._generate_quiz_for_slug('test')).get('error')
    review = app.calls[2][0]
    assert review.count('Ice cold.') <= 4

    source = 'A long source paragraph. ' * 950
    count = srs._quiz_question_count(source)
    class LargeApp(QuizApp):
        async def think(self, prompt, **kwargs):
            self.calls.append((prompt, kwargs))
            if kwargs['system'] == srs.QUIZ_SOLVE_SYSTEM:
                return json.dumps({'answers': [dict(index=i, correct_option='A', source_answer=source,
                                                     evidence_ids=[1]) for i in range(count)]})
            if kwargs['system'] == srs.QUIZ_REVIEW_SYSTEM:
                if getattr(self, 'reject_once', False):
                    self.reject_once = False
                    return json.dumps({'verdicts': [dict(index=i, correct_option='A', supported=False,
                        single_answer=True, explanation_supported=False, issue='Revise the explanation.') for i in range(count)]})
                return json.dumps({'verdicts': [dict(index=i, correct_option='A', supported=True,
                    single_answer=True, explanation_supported=True) for i in range(count)]})
            qs = [question(source, 'Supported fact') for _ in range(count)]
            for i, q in enumerate(qs):
                q['q'] = f'Distinct question {i}?'
            return json.dumps({'questions': qs})
    app = LargeApp(tmp_path, source, [])
    assert not asyncio.run(app._generate_quiz_for_slug('long')).get('error')
    review = app.calls[2][0]
    assert review.count(source.strip()) == 1  # neither generated evidence nor solver quotations multiply the source
    assert len(review) < len(source) + 10000
    app = LargeApp(tmp_path, source, [])
    app.reject_once = True
    assert not asyncio.run(app._generate_quiz_for_slug('long-retry')).get('error')
    repair = app.calls[3][0]
    assert repair.count(source.strip()) == 1
    assert len(repair) < len(source) + 15000


def test_material_ignores_link_addresses_and_uses_whole_lesson(tmp_path):
    source = 'A lesson sentence. ' * 350 + '\nThe final section must also be checked.'
    linked = source + '\n[Related lesson](/kb/#' + 'long-slug-' * 100 + ')'
    plain = source + '\nRelated lesson'
    assert srs._quiz_material(linked) == plain
    assert srs._quiz_question_count(linked) == srs._quiz_question_count(plain)
    app = QuizApp(tmp_path, source, [dict(questions=[]), dict(questions=[])])
    asyncio.run(app._generate_quiz_for_slug('test'))
    assert all('The final section must also be checked.' in c[0] for c in app.calls)
