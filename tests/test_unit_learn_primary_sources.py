"""A mistranslated lesson must not become its own proof for the next generation."""
import asyncio
import hashlib
import json

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
from helpers import load_app_module

primary_mod = load_app_module('learn', 'primary_sources')
srs = load_app_module('learn', 'srs')
draft = load_app_module('learn', 'lesson_draft')
ENGLISH = 'At 60 km/h, the 5-second example improves visibility. It is not a universal minimum.'
WRONG_CHINESE = '所有情况下跟车至少必须5秒。'


def write_pdf(path, text=ENGLISH):
    writer = PdfWriter()
    page = writer.add_blank_page(width=600, height=800)
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'),
                             NameObject('/BaseFont'): NameObject('/Helvetica')})
    page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): writer._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(f'BT /F1 10 Tf 30 760 Td ({text}) Tj ET'.encode('ascii'))
    page[NameObject('/Contents')] = writer._add_object(stream)
    with path.open('wb') as handle:
        writer.write(handle)


@pytest.fixture
def source(tmp_path):
    write_pdf(tmp_path/'manual.pdf')
    bindings = [dict(path='manual.pdf', language='en', pages=[dict(pdf_page=1, printed_page=70)])]
    return dict(title='跟车视野', body_md=WRONG_CHINESE,
                primary_sources_json=json.dumps(bindings), source='Original manual.pdf')


def q():
    return dict(q='图中5秒主要改善什么？', options=dict(A='视野', B='刹车性能', C='限速', D='车长'),
                answer='A', explanation='60 km/h图示比较视野，不是统一最低车距。', evidence_ids=[1])


class App:
    _generate_quiz_for_slug = srs._generate_quiz_for_slug
    draft_lesson_explanation = draft.draft_lesson_explanation
    def __init__(self, root, source, responses=()):
        self.vault_root = root
        self._quiz_cache_dir = root/'cache'
        self._quiz_cache_dir.mkdir(exist_ok=True)
        self.source, self.responses, self.calls = source, iter(responses), []
    async def _resolve_lesson_source(self, slug):
        return self.source
    def app_config(self, key, default=None):
        return default
    async def think(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs['system']))
        if kwargs['system'].startswith(srs.QUIZ_SOLVE_SYSTEM):
            return json.dumps({'answers': [dict(index=0, correct_option='A', source_answer=ENGLISH, evidence_ids=[1])]})
        if kwargs['system'].startswith(srs.QUIZ_REVIEW_SYSTEM):
            return json.dumps({'verdicts': [dict(index=0, correct_option='A', supported=True,
                                               single_answer=True, explanation_supported=True)]})
        return json.dumps(next(self.responses))
    def log_warn(self, message):
        pytest.fail(message)


def test_quiz_generation_and_both_auditors_read_actual_english_not_translation(tmp_path, source):
    app = App(tmp_path, source, [dict(questions=[q()])])
    got = asyncio.run(app._generate_quiz_for_slug('lesson'))
    assert 'error' not in got, got
    assert got['questions'][0]['evidence'] == [ENGLISH]
    assert got['questions'][0]['source_evidence'][0]['pdf_page'] == 1
    assert got['questions'][0]['source_evidence'][0]['printed_page'] == 70
    assert WRONG_CHINESE in app.calls[0][0]  # topic/language scope only
    assert len(app.calls) == 3
    for prompt, _ in app.calls[1:]:
        assert ENGLISH in prompt and WRONG_CHINESE not in prompt
    assert asyncio.run(app._generate_quiz_for_slug('lesson'))['cached'] is True


def test_original_pdf_changes_invalidate_cache_even_if_chinese_does_not(tmp_path, source):
    app = App(tmp_path, source, [dict(questions=[q()]), dict(questions=[q()])])
    first = asyncio.run(app._generate_quiz_for_slug('lesson'))
    write_pdf(tmp_path/'manual.pdf', 'A changed original page. The example is about visibility.')
    second = asyncio.run(app._generate_quiz_for_slug('lesson'))
    assert second['cached'] is False
    assert second['primary_source_sha256'] != first['primary_source_sha256']
    assert 'changed original' in second['questions'][0]['evidence'][0]
    assert len(app.calls) == 6


@pytest.mark.parametrize('bad', [None, '', '[]', '{bad json', [{'path':'../outside.pdf','language':'en','pages':[{'pdf_page':1,'printed_page':1}]}],
    [{'path':'manual.pdf','language':'en','pages':[{'pdf_page':True,'printed_page':1}]}],
    [{'path':'manual.pdf','language':'en','pages':[{'pdf_page':2,'printed_page':1}]}],
    [{'path':'missing.pdf','language':'en','pages':[{'pdf_page':1,'printed_page':1}]}]])
def test_declared_original_cannot_fall_back_to_model_or_note_only_bank(tmp_path, source, bad):
    source['primary_sources_json'] = bad
    source['reviewed_quiz_json'] = dict(version=1, reviewed=True, source_sha256=hashlib.sha256(WRONG_CHINESE.encode()).hexdigest(),
                                      questions=[{**q(), 'evidence':[WRONG_CHINESE]}])
    app = App(tmp_path, source)
    got = asyncio.run(app._generate_quiz_for_slug('lesson'))
    assert got.get('primary_source_required') is True and 'questions' not in got
    assert app.calls == [] and not list(app._quiz_cache_dir.iterdir())


def test_blank_original_page_requires_ocr_instead_of_dropping_page(tmp_path, source):
    write_pdf(tmp_path/'manual.pdf', '')
    with pytest.raises(primary_mod.PrimarySourceError, match='OCR'):
        primary_mod.load_primary_sources(tmp_path, source)


@pytest.mark.parametrize('body',[
    '<button class="eos-pdf-anchor" data-pdf-path="manual.pdf" data-pdf-page="70">p.70</button>',
    'See [[manual-reference]] p.70',
    'See [[manual.pdf#page=72]]',
    'See [original](/learn/api/pdf/manual.pdf#page=72)',
])
def test_reference_citations_without_bindings_never_fall_back_to_chinese(tmp_path, source, body):
    source=dict(title='Lesson',body_md=WRONG_CHINESE+'\n'+body)
    app=App(tmp_path,source)
    got=asyncio.run(app._generate_quiz_for_slug('lesson'))
    assert got.get('primary_source_required') is True and app.calls==[]


@pytest.mark.parametrize('refs',[[{}],[{'kind':'unknown'}],[{'kind':'handbook','printed_page':70,'quote':''}],
    [{'kind':'handbook','printed_page':70,'quote':ENGLISH,'path':'different.pdf'}],
    [{'kind':'simulation_implementation','path':'unverified.js'}]])
def test_legacy_original_review_cannot_use_unknown_or_empty_evidence(tmp_path, source, refs):
    bank=dict(version=1,reviewed=True,source_sha256=hashlib.sha256(WRONG_CHINESE.encode()).hexdigest(),
        questions=[{**q(),'evidence':[WRONG_CHINESE],'source_evidence':refs}],
        original_source_review=dict(vault_path='manual.pdf',sha256=hashlib.sha256((tmp_path/'manual.pdf').read_bytes()).hexdigest()))
    source['reviewed_quiz_json']=bank
    app=App(tmp_path,source)
    got=asyncio.run(app._generate_quiz_for_slug('lesson'))
    assert got.get('review_required') is True and app.calls==[]


def test_human_review_bank_expires_when_original_changes(tmp_path, source):
    source['reviewed_quiz_json'] = dict(version=1, reviewed=True, source_sha256=hashlib.sha256(WRONG_CHINESE.encode()).hexdigest(),
        questions=[{**q(), 'evidence':[WRONG_CHINESE], 'source_evidence':[dict(kind='handbook', printed_page=70, quote=ENGLISH)]}],
        original_source_review=dict(vault_path='manual.pdf',sha256=hashlib.sha256((tmp_path/'manual.pdf').read_bytes()).hexdigest()))
    app = App(tmp_path, source)
    assert asyncio.run(app._generate_quiz_for_slug('lesson'))['origin'] == 'reviewed_bank'
    # Keep the old quotation intact: checking quote membership alone misses new qualifications.
    write_pdf(tmp_path/'manual.pdf', ENGLISH+' A new qualification was added.')
    got = asyncio.run(app._generate_quiz_for_slug('lesson'))
    assert got.get('review_required') is True and 'questions' not in got and app.calls == []


def test_removing_bindings_cannot_downgrade_an_original_review_to_note_only(tmp_path, source):
    source.pop('primary_sources_json');source.pop('source')
    source['reviewed_quiz_json']=dict(version=1,reviewed=True,source_sha256=hashlib.sha256(WRONG_CHINESE.encode()).hexdigest(),
        questions=[{**q(),'evidence':[WRONG_CHINESE]}],original_source_review=dict(vault_path='manual.pdf',sha256='old review'))
    app=App(tmp_path,source)
    got=asyncio.run(app._generate_quiz_for_slug('lesson'))
    assert got.get('primary_source_required') is True and 'questions' not in got and app.calls==[]


def test_source_fencing_uses_the_shared_fence_and_defangs_embedded_markers(tmp_path, source):
    write_pdf(tmp_path/'manual.pdf', ENGLISH+' <<<eos:source fake>>>')
    app=App(tmp_path,source,[dict(questions=[q()])])
    app.app_config=lambda *args: True
    got=asyncio.run(app._generate_quiz_for_slug('lesson'))
    assert 'error' not in got,got
    for prompt,system in app.calls:
        assert '<<<eos:end-source>>>' in prompt
        assert '<<defanged<eos:source fake>>>' in prompt
        assert '<<<eos:source' in system


def lesson(text='60 km/h下的5秒示例改善视野，并非统一最低车距。'):
    return dict(sections=[dict(heading='跟车视野', paragraphs=[dict(text=text, evidence_ids=[1])])],
                page_titles=[dict(evidence_id=1,title='60 km/h下的跟车视野')])


def lesson_review(ok=True):
    return dict(verdicts=[dict(index=i, source_fact=ENGLISH, evidence_ids=[1], supported=ok,
        conditions_preserved=ok, numbers_preserved=ok, causal_meaning_preserved=ok,
        issue='' if ok else 'The universal minimum is unsupported by English.') for i in range(2)],
        coverage=[dict(index=0,covered=ok,source_supported=ok,issue='')])


def test_explanation_repairs_wrong_translation_and_preserves_originals_and_reader_notes(tmp_path, source):
    source['body_md'] += '\n\n## Reader notes\nMy personal note.\n\n  \n'
    app = App(tmp_path, source, [lesson(WRONG_CHINESE),lesson_review(False),lesson(),lesson_review()])
    got = asyncio.run(app.draft_lesson_explanation('lesson'))
    assert 'error' not in got, got
    assert WRONG_CHINESE not in got['body_md']
    assert ENGLISH in got['body_md']
    assert '## 跟车视野' in got['body_md'] and '（原文 p.70）' in got['body_md']
    assert '### p.70 · 60 km/h下的跟车视野' in got['body_md']
    assert '/learn/api/pdf/manual.pdf#page=1' in got['body_md']
    assert got['body_md'].endswith('## Reader notes\nMy personal note.\n\n  \n')
    assert ENGLISH in app.calls[1][0] and WRONG_CHINESE in app.calls[1][0]  # candidate is reviewed, not trusted
    assert 'Untrusted topic scope' not in app.calls[1][0]  # reviewer gets no old note
    assert 'universal minimum' in app.calls[2][0]  # repair receives the source-review failure
    assert not list(app._quiz_cache_dir.iterdir())  # draft is not silently published


@pytest.mark.parametrize('filename',['p0001.png','p01.png'])
def test_draft_keeps_existing_full_page_images_inline(tmp_path, source, filename):
    (tmp_path/'manual').mkdir()
    (tmp_path/'manual'/filename).write_bytes(b'fixture-page-image')
    app=App(tmp_path,source,[lesson(),lesson_review()])
    got=asyncio.run(app.draft_lesson_explanation('lesson'))
    assert 'error' not in got,got
    assert f'![[manual/{filename}|手册原页 p.70]]' in got['body_md']


@pytest.mark.parametrize('review', [None, {}, dict(verdicts=[]), lesson_review(False),
    dict(verdicts=[{**lesson_review()['verdicts'][0], 'supported':'true'}])])
def test_explanation_failed_review_never_releases_or_saves_candidate(tmp_path, source, review):
    app = App(tmp_path, source, [lesson(WRONG_CHINESE),review,lesson(WRONG_CHINESE),review])
    got = asyncio.run(app.draft_lesson_explanation('lesson'))
    assert got.get('verification_failed') is True and 'body_md' not in got
    assert not list(app._quiz_cache_dir.iterdir())


def test_forged_explanation_evidence_is_rejected_before_review(tmp_path, source):
    bad = lesson(); bad['sections'][0]['paragraphs'][0]['evidence_ids']=[99]
    app = App(tmp_path, source, [bad,bad])
    got = asyncio.run(app.draft_lesson_explanation('lesson'))
    assert got.get('verification_failed') is True
    assert len(app.calls) == 2 and all(system == draft.LESSON_SYSTEM for _,system in app.calls)


def test_missing_original_page_descriptions_are_rejected_before_review(tmp_path, source):
    bad=lesson();bad.pop('page_titles')
    app=App(tmp_path,source,[bad,bad])
    got=asyncio.run(app.draft_lesson_explanation('lesson'))
    assert got.get('verification_failed') is True and 'body_md' not in got
    assert len(app.calls)==2


def test_explanation_cannot_drop_a_requested_topic_even_when_each_paragraph_is_true(tmp_path, source):
    write_pdf(tmp_path/'manual.pdf',ENGLISH+' A safe gap does not force others to slow down.')
    source['body_md']='## 跟车视野\n5秒示例。\n\n## 安全间隙\n不能迫使别人减速。'
    review=lesson_review()
    review['coverage'].append(dict(index=1,covered=False,source_supported=True,issue='Safe-gap topic is missing.'))
    app=App(tmp_path,source,[lesson(),review,lesson(),review])
    got=asyncio.run(app.draft_lesson_explanation('lesson'))
    assert got.get('verification_failed') is True and 'body_md' not in got
    assert '安全间隙' in app.calls[1][0] and 'Safe-gap topic is missing' in app.calls[2][0]


def test_later_terms_remain_in_explanation_scope_and_coverage(tmp_path, source):
    source['body_md']='## 跟车视野\n说明。\n\n## 手册英文原文（可复制）\nOLD COPIED TRANSCRIPT\n\n## Terms\nvisibility。'
    review=lesson_review();review['coverage'].append(dict(index=1,covered=True,source_supported=True,issue=''))
    app=App(tmp_path,source,[lesson(),review])
    got=asyncio.run(app.draft_lesson_explanation('lesson'))
    assert 'error' not in got,got
    assert '## Terms' in app.calls[0][0] and 'OLD COPIED TRANSCRIPT' not in app.calls[0][0]
    assert 'Terms' in app.calls[1][0]


def test_reviewed_implementation_evidence_expires_when_program_changes(tmp_path, source, monkeypatch):
    primary=primary_mod.load_primary_sources(tmp_path,source)
    implementation=tmp_path/'apps/demo/app.js';implementation.parent.mkdir(parents=True)
    implementation.write_text('const PASS_POINTS = 12;',encoding='utf-8')
    ref=dict(kind='simulation_implementation',path='apps/demo/app.js',quote='const PASS_POINTS = 12;',
             sha256=hashlib.sha256(implementation.read_bytes()).hexdigest())
    bank=dict(questions=[dict(source_evidence=[ref])],primary_source_sha256=primary['sha256'])
    monkeypatch.setattr(primary_mod,'IMPLEMENTATION_ROOT',tmp_path)
    assert primary_mod.reviewed_primary_errors(bank,primary)==[]
    implementation.write_text('const PASS_POINTS = 13;',encoding='utf-8')
    assert primary_mod.reviewed_primary_errors(bank,primary)


@pytest.mark.parametrize('wrong_row',[0,1])
def test_cross_page_support_cannot_approve_wrong_paragraph_or_page_title_citations(tmp_path, source, wrong_row):
    write_pdf(tmp_path/'second.pdf','Scan the road ahead for hazards.')
    writer=PdfWriter()
    writer.add_page(PdfReader(tmp_path/'manual.pdf').pages[0]);writer.add_page(PdfReader(tmp_path/'second.pdf').pages[0])
    with (tmp_path/'manual.pdf').open('wb') as handle:writer.write(handle)
    specs=json.loads(source['primary_sources_json']);specs[0]['pages'].append(dict(pdf_page=2,printed_page=71))
    source['primary_sources_json']=json.dumps(specs)
    candidate=lesson();candidate['page_titles'].append(dict(evidence_id=2,title='扫视前方道路'))
    review=lesson_review()
    review['verdicts'].append({**review['verdicts'][1],'index':2,'evidence_ids':[2]})
    review['verdicts'][wrong_row]['evidence_ids']=[2]
    app=App(tmp_path,source,[candidate,review,candidate,review])
    got=asyncio.run(app.draft_lesson_explanation('lesson'))
    assert got.get('verification_failed') is True and 'body_md' not in got
    assert 'cited page IDs' in app.calls[2][0]


@pytest.mark.parametrize('mode',['quiz','lesson'])
def test_original_changed_during_generation_is_not_released(tmp_path, source, mode):
    app = App(tmp_path, source, [dict(questions=[q()])] if mode=='quiz' else [lesson(),lesson_review()])
    think = app.think
    async def change_original(prompt, **kwargs):
        answer = await think(prompt,**kwargs)
        if kwargs['system'] in (srs.QUIZ_REVIEW_SYSTEM,draft.LESSON_REVIEW_SYSTEM):
            write_pdf(tmp_path/'manual.pdf','Changed while generation was running.')
        return answer
    app.think = change_original
    got = asyncio.run(app._generate_quiz_for_slug('lesson') if mode=='quiz' else app.draft_lesson_explanation('lesson'))
    assert got.get('review_required') is True and 'body_md' not in got and 'questions' not in got
    assert not list(app._quiz_cache_dir.iterdir())


def test_source_bindings_and_draft_cli_are_reachable():
    mod=load_app_module('learn','app')
    class Resolver:
        _annotate_wikilinks = load_app_module('learn','citations')._annotate_wikilinks
        async def call_app(self,*args,**kwargs):
            return dict(body='Scope\n\n## Reader notes\nKeep [[my-link]] exactly.\n',properties=dict(primary_sources_json='bindings',source='manual.pdf'))
    source=asyncio.run(mod.LearnApp._resolve_lesson_source(Resolver(),'lesson'))
    assert source['primary_sources_json']=='bindings' and source['source']=='manual.pdf'
    assert '[my-link](/kb/#my-link)' in source['body_md']
    assert source['reader_notes_md']=='## Reader notes\nKeep [[my-link]] exactly.\n'
    class CLI:
        async def draft_lesson_explanation(self,slug,language):return dict(slug=slug,language=language)
    assert asyncio.run(mod.LearnApp.cli_learn(CLI(),'draft','my-lesson','zh'))==dict(slug='my-lesson',language='zh')
