"""Lesson quizzes scale with distinct lesson material, not duplicate source pages."""

import asyncio
import hashlib
import json

from helpers import load_app_module


srs = load_app_module("learn", "srs")


def test_quiz_count_uses_lesson_sections_without_counting_transcript_twice():
    concise = "# Lesson\n\n## Safe gaps\n" + "Keep a safe gap. " * 20
    expanded = concise + "\n## Turning\n" + "Check both directions. " * 20
    transcript = expanded + "\n## 手册英文原文（可复制）\n" + ("Original page text. " * 1500)

    assert srs._quiz_question_count(concise) < srs._quiz_question_count(expanded)
    assert srs._quiz_question_count(expanded) == srs._quiz_question_count(transcript)
    assert srs._quiz_question_count(expanded) == srs._quiz_question_count(
        expanded + "\n![[30_Resources/Library/attachments/" + ("long-folder/" * 100) + "p1.png|Original page]]"
    )
    assert srs._quiz_question_count("A short fact.") == 1


def test_quiz_generation_uses_count_and_replaces_old_three_question_cache(tmp_path):
    body = "# Lesson\n\n" + ("A distinct driving decision. " * 150)
    calls = []

    class App:
        _generate_quiz_for_slug = srs._generate_quiz_for_slug
        _quiz_cache_dir = tmp_path

        async def _resolve_lesson_source(self, slug):
            return {"title": "Lesson", "body_md": body}

        async def think(self, prompt, **kwargs):
            calls.append((prompt, kwargs["system"]))
            count = srs._quiz_question_count(body)
            if kwargs['system'] == srs.QUIZ_SOLVE_SYSTEM:
                return json.dumps({'answers': [dict(index=i, correct_option='A', evidence_ids=[2],
                                                    source_answer='A distinct driving decision.') for i in range(count)]})
            if kwargs['system'] == srs.QUIZ_REVIEW_SYSTEM:
                return json.dumps({'verdicts': [dict(index=i, correct_option='A', supported=True, single_answer=True,
                                                    explanation_supported=True) for i in range(count)]})
            return '{"questions": [' + ",".join(
                json.dumps(dict(q=f'Q{i}?', options=dict(A='a', B='b', C='c', D='d'), answer='A',
                                explanation='Source explanation.', evidence_ids=[2]))
                for i in range(count)
            ) + "]}"

    app = App()
    old_key = hashlib.sha256(f"lesson:{body}".encode()).hexdigest()[:16]
    (tmp_path / f"{old_key}.json").write_text(
        json.dumps({"title": "Lesson", "questions": [{"q": "old"}] * 3}), encoding="utf-8"
    )
    first = asyncio.run(app._generate_quiz_for_slug("lesson"))
    second = asyncio.run(app._generate_quiz_for_slug("lesson"))
    assert len(first["questions"]) == srs._quiz_question_count(body) > 3
    assert str(len(first["questions"])) in calls[0][0]
    assert str(len(first["questions"])) in calls[0][1]
    assert first["cached"] is False and second["cached"] is True
    assert len(calls) == 3  # generation + source-only solve + explanation review, then cache hit
