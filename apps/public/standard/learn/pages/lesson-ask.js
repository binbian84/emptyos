// learn — "Ask about this lesson" panel. A sibling of learn.js, loaded after
// it. Everything lives under the one LessonAsk global so no top-level name can
// collide with learn.js (.claude/rules/multi-module-apps.md § frontend
// counterpart). Backend: apps/public/standard/learn/ask.py.
//
// The thread is kept in this page only, per lesson: nothing is saved, and a
// reload starts a fresh conversation. Each question carries the last few turns
// so a follow-up ("why?", "and for copper?") has something to refer to.
//
// The answer arrives whole, not streamed; streaming it is recorded in
// docs/DEFERRED-WORK.md ("Learn lesson Q&A: streamed answers").
var LessonAsk = (function () {
  'use strict';

  // Both mirror ask.py (MAX_HISTORY_TURNS, MAX_QUESTION_CHARS); the server
  // applies its own either way. tests/test_unit_learn_ask.py pins the pairs.
  var HISTORY_TURNS = 4;
  var MAX_QUESTION_CHARS = 2000;
  var VAULT_FILE = '/api/vault/file?';

  // ─── Pure rules (tests/js/learn_lesson_ask.test.mjs) ────────────────

  // One record per lesson, kept for the life of the page:
  //   turns:   [{q, a, provenance, lessonCut}] answered questions
  //   pending: the question being answered now, or null
  //   error:   why the last ask did not go through, or ''
  //   draft:   what is in the question box (typed and unsent, or a question
  //            that failed), so leaving the lesson does not lose it
  function newRecord() { return { turns: [], pending: null, error: '', draft: '' }; }

  // An answer may show media from the vault, never load anything from another
  // site: a URL written by the model is a request to wherever it names, and
  // whatever the model put in that URL goes with it.
  function keepsMedia(src) {
    return typeof src === 'string' && src.indexOf(VAULT_FILE) === 0;
  }

  // Start an ask from what is in the box. Returns {ok: true, question,
  // history} and marks the record pending, or {ok: false, reason} having
  // changed nothing but, for an over-long question, the error line.
  function begin(rec, text) {
    if (rec.pending !== null) return { ok: false, reason: 'busy' };
    var question = String(text == null ? '' : text).trim();
    if (!question) return { ok: false, reason: 'blank' };
    if (question.length > MAX_QUESTION_CHARS) {
      // Refused whole, never cut: a shortened question gets a confident
      // answer to something the learner did not ask.
      rec.error = 'Your question is ' + question.length + ' characters long; the limit is ' +
        MAX_QUESTION_CHARS + '. Shorten it and ask again.';
      return { ok: false, reason: 'long' };
    }
    var history = rec.turns.slice(-HISTORY_TURNS).map(function (t) { return { q: t.q, a: t.a }; });
    rec.pending = question; rec.error = ''; rec.draft = '';
    return { ok: true, question: question, history: history };
  }

  // Record how an ask ended. Returns the new turn, or null when it failed (the
  // question then goes back to the box unless the learner has typed since).
  function settle(rec, question, res) {
    rec.pending = null;
    if (!res || res.error || typeof res.answer !== 'string' || !res.answer) {
      rec.error = (res && res.error) || 'No answer came back. Try asking again.';
      if (!rec.draft) rec.draft = question;
      return null;
    }
    var turn = { q: question, a: res.answer, provenance: res.provenance || null,
                 lessonCut: res.lesson_cut === true };
    rec.turns.push(turn);
    return turn;
  }

  // ─── The panel ──────────────────────────────────────────────────────

  var THREADS = {};  // "course/idx" → record
  var S = { slot: null, key: '', courseId: '', idx: 0, notePath: '' };

  function record(key) {
    if (!THREADS[key]) THREADS[key] = newRecord();
    return THREADS[key];
  }

  // notePath: the lesson note's vault path, so a relative image in an answer
  // resolves against the lesson rather than whichever note was viewed last.
  function mountLesson(slot, courseId, idx, notePath) {
    S.slot = slot; S.courseId = courseId; S.idx = idx; S.notePath = notePath || '';
    S.key = courseId + '/' + idx;
    if (!slot) return;
    // The error sits outside the live thread: it announces itself (role=alert),
    // and the thread only ever has turns appended, so a screen reader hears
    // each new answer once instead of the whole conversation again.
    slot.innerHTML =
      '<section class="la-panel" aria-label="Ask about this lesson">' +
        '<div class="la-head"><strong>✨ Ask about this lesson</strong>' +
          '<span class="la-pill"></span></div>' +
        '<div class="la-thread" aria-live="polite"></div>' +
        '<div class="la-error" role="alert" hidden></div>' +
        '<form class="la-form">' +
          '<textarea class="la-input" rows="2" aria-label="Your question" ' +
            'placeholder="Ask anything about this lesson. Enter sends, Shift+Enter adds a line."></textarea>' +
          '<button type="submit" class="eos-btn eos-btn-primary la-send">Ask</button>' +
        '</form>' +
      '</section>';
    EOS_UI.modelPill({ app: 'learn', mount: slot.querySelector('.la-pill'), domain: 'text' });
    var rec = record(S.key);
    var form = slot.querySelector('.la-form');
    var input = slot.querySelector('.la-input');
    form.addEventListener('submit', function (e) { e.preventDefault(); ask(); });
    input.addEventListener('keydown', function (e) {
      // isComposing: Enter that confirms an IME candidate is not a send.
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); ask(); }
    });
    input.addEventListener('input', function () { rec.draft = input.value; });
    // Draw what this lesson already holds: its answers, a question still
    // being answered, and whatever was left in the box.
    var box = slot.querySelector('.la-thread');
    rec.turns.forEach(function (turn) { box.appendChild(turnEl(turn.q, turn)); });
    if (rec.pending !== null) box.appendChild(turnEl(rec.pending, null));
    input.value = rec.draft;
    syncControls();
  }

  // The panel on screen, if it is showing the lesson `key`.
  function liveSlot(key) {
    return (S.slot && S.key === key && document.body.contains(S.slot)) ? S.slot : null;
  }

  // Busy state and the error line, from the record. Never touches the thread.
  function syncControls() {
    var slot = liveSlot(S.key);
    if (!slot) return;
    var rec = record(S.key);
    var busy = rec.pending !== null;
    slot.querySelector('.la-send').disabled = busy;
    slot.querySelector('.la-input').disabled = busy;
    var err = slot.querySelector('.la-error');
    err.textContent = rec.error;
    err.hidden = !rec.error;
  }

  // One question and its answer. turn === null draws the waiting state.
  function turnEl(q, turn) {
    var el = document.createElement('div');
    el.className = 'la-turn';
    el.innerHTML =
      '<div class="la-q"><span class="la-who">You</span><div class="la-q-text"></div></div>' +
      '<div class="la-a"><div class="la-a-head"><span class="la-who">AI answer</span>' +
        '<span class="la-prov"></span></div>' +
        '<div class="la-a-body"></div><div class="la-note"></div></div>';
    el.querySelector('.la-q-text').textContent = q;
    if (turn === null) {
      el.classList.add('la-waiting');
      el.querySelector('.la-a-body').innerHTML = '<span class="la-muted">Thinking…</span>';
    } else {
      fillAnswer(el, turn);
    }
    return el;
  }

  function fillAnswer(el, turn) {
    el.classList.remove('la-waiting');
    var body = el.querySelector('.la-a-body');
    // Parsed in a <template>, which loads nothing, so outside media is gone
    // before the answer is ever attached to the page.
    var tpl = document.createElement('template');
    tpl.innerHTML = EOS_UI.renderMarkdown(turn.a, { notePath: S.notePath });
    dropOutsideMedia(tpl.content);
    body.replaceChildren(tpl.content);
    if (EOS_UI.typesetMath) EOS_UI.typesetMath(body);
    if (turn.lessonCut) {
      el.querySelector('.la-note').textContent =
        'This lesson is long, so the AI read only its first part. A question about the later part may get "the lesson does not cover this".';
    }
    el.querySelector('.la-prov').innerHTML = EOS_UI.provenanceLine(turn.provenance, { wrap: false });
  }

  // Outside media is replaced by its alt text, so the learner still sees that
  // something was there.
  function dropOutsideMedia(root) {
    root.querySelectorAll('img, audio, video, source, iframe').forEach(function (node) {
      if (keepsMedia(node.getAttribute('src'))) return;
      var note = document.createElement('span');
      note.className = 'la-muted';
      note.textContent = '[' + (node.getAttribute('alt') || 'media') + ': not loaded from outside the vault]';
      node.replaceWith(note);
    });
  }

  function inView(el) {
    var r = el.getBoundingClientRect();
    return r.bottom > 0 && r.top < (window.innerHeight || document.documentElement.clientHeight);
  }

  async function ask() {
    var slot = liveSlot(S.key);
    if (!slot) return;
    var key = S.key;
    var rec = record(key);
    var input = slot.querySelector('.la-input');
    var started = begin(rec, input.value);
    if (!started.ok) {
      syncControls();
      if (started.reason !== 'busy') input.focus();
      return;
    }
    var question = started.question;
    input.value = '';
    var waiting = turnEl(question, null);
    slot.querySelector('.la-thread').appendChild(waiting);
    syncControls();
    waiting.scrollIntoView({ block: 'nearest' });

    var res = await EOS.apiSafe(
      '/learn/api/courses/' + encodeURIComponent(S.courseId) + '/lessons/' + S.idx + '/ask',
      { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: question, history: started.history }) });

    // The outcome is written to the lesson it belongs to, whichever lesson is
    // on screen by now; the panel is touched only if it is showing that one.
    var turn = settle(rec, question, res);
    var now = liveSlot(key);
    if (!now) return;
    var box = now.querySelector('.la-thread');
    var row = box.querySelector('.la-waiting');
    var field = now.querySelector('.la-input');
    if (!turn) {
      if (row) row.remove();
      field.value = rec.draft;
    } else if (row) {
      fillAnswer(row, turn);
    } else {
      box.appendChild(turnEl(question, turn));
    }
    syncControls();
    // The caret goes back to the box only while the box is on screen and the
    // learner has not put it somewhere else: someone who scrolled up to
    // re-read the lesson keeps their keys for the page.
    var active = document.activeElement;
    var free = !active || active === document.body || now.contains(active);
    if (free && inView(field)) field.focus({ preventScroll: true });
  }

  return { mountLesson: mountLesson,
           newRecord: newRecord, keepsMedia: keepsMedia, begin: begin, settle: settle,
           HISTORY_TURNS: HISTORY_TURNS, MAX_QUESTION_CHARS: MAX_QUESTION_CHARS };
})();
