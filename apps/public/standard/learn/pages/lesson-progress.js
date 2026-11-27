// learn — lesson progress rules. A sibling of learn.js: the two decisions the
// lesson pages make about progress, kept free of the DOM so they can be tested
// (tests/js/learn_lesson_progress.test.mjs). Everything lives under the one
// LessonProgress global so no top-level name can collide with learn.js
// (.claude/rules/multi-module-apps.md § frontend counterpart).
var LessonProgress = (function () {
  'use strict';

  // One lesson's progress as a mark plus words, for the syllabus and the lesson
  // sidebar: done, quiz taken (not yet marked done), or not started. A quiz
  // score of 0 is a score; only a missing score means no quiz was taken.
  function of(lesson) {
    var quiz = typeof lesson.quiz_score === 'number' ? 'Quiz ' + lesson.quiz_score + '%' : '';
    if (lesson.completed) return { mark: '✓', cls: 'done', note: quiz ? 'Done · ' + quiz : 'Done' };
    if (quiz) return { mark: '◐', cls: 'started', note: quiz };
    return { mark: '○', cls: '', note: '' };
  }

  // Share of the lesson text that has scrolled into view, 0..1, or null when
  // the whole text fits in the window below the nav (nothing to track).
  function readFraction(bodyTop, bodyHeight, viewportTop, viewportHeight) {
    if (!(bodyHeight > 0) || bodyHeight <= viewportHeight - viewportTop) return null;
    var seen = (viewportHeight - bodyTop) / bodyHeight;
    return Math.max(0, Math.min(1, seen));
  }

  return { of: of, readFraction: readFraction };
})();
