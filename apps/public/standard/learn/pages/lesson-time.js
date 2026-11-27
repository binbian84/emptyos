// learn — study time and the study-log figures. A sibling of learn.js, loaded
// after it. Everything lives under the one LessonTime global so no top-level
// name can collide with learn.js (.claude/rules/multi-module-apps.md §
// frontend counterpart). Backend: apps/public/standard/learn/study_log.py.
//
// While a lesson (or its quiz) is open, this counts the time the learner is
// actually there: the tab is on screen, and either they touched the page in
// the last two minutes or a lesson video is playing. It reports the seconds to
// the server every 30 s, and once more when the page is hidden or left.
//
// What can still be lost, and how much: a report that fails at the moment the
// learner leaves the lesson or closes the tab cannot be retried, so at most
// one report (30 s, or whatever had built up during an outage, up to the
// per-report limit) goes uncounted. Every other failure is given back to the
// clock and sent again.
var LessonTime = (function () {
  'use strict';

  var TICK_MS = 1000;
  var REPORT_MS = 30000;
  // The most one report may carry. Mirrors MAX_REPORT_SECONDS in study_log.py
  // (four report intervals); tests/test_unit_learn_study_log.py pins the pair.
  // A longer backlog (the daemon was away for ten minutes) goes out as several
  // reports, one per tick, rather than being cut by the server.
  var MAX_REPORT_SECONDS = 120;
  // Reading has long still stretches, so two minutes without input still
  // counts as studying; after that the clock stops until the next input.
  // A starting value chosen by judgement, not measured.
  var IDLE_MS = 120000;
  // A tick that arrives late (a sleeping laptop, a throttled timer) adds at
  // most this much, so waking the machine does not add the hours it slept.
  var MAX_GAP_MS = 5000;

  // ─── Pure rules (tests/js/learn_lesson_time.test.mjs) ───────────────

  // o: {visible, playing, now, lastInputAt}
  function isActive(o) {
    if (!o.visible) return false;
    return !!o.playing || (o.now - o.lastInputAt) < IDLE_MS;
  }

  // state: {last, pendingMs} → the state after a tick at `now`.
  function step(state, now, active) {
    var gap = now - state.last;
    if (!(gap > 0)) gap = 0;
    if (gap > MAX_GAP_MS) gap = MAX_GAP_MS;
    return { last: now, pendingMs: state.pendingMs + (active ? gap : 0) };
  }

  // Whole seconds for one report (never more than the per-report limit), and
  // what stays on the clock for the next one.
  function takeSeconds(pendingMs) {
    var seconds = Math.min(Math.floor(pendingMs / 1000), MAX_REPORT_SECONDS);
    return { seconds: seconds, restMs: pendingMs - seconds * 1000 };
  }

  // What a report's reply does to the clock: seconds the server did not count
  // go back on it. A failed report gives back everything it carried; a reply
  // that counted fewer than were sent gives back the difference.
  function afterReply(pendingMs, sent, res) {
    if (!res || res.error || res.ok !== true) return pendingMs + sent * 1000;
    var counted = typeof res.counted === 'number' && res.counted >= 0 ? Math.min(res.counted, sent) : sent;
    return pendingMs + (sent - counted) * 1000;
  }

  // Whether the address bar still names this lesson (or its quiz). The lesson
  // player starts the clock after it has fetched the lesson, and by then the
  // learner may have gone back; a clock started then would count the time
  // they spend elsewhere toward this lesson.
  function routeIsLesson(hash, courseId, idx, quiz) {
    var parts = String(hash || '').replace(/^#/, '').split('/').filter(Boolean);
    if (parts[0] !== 'course' || parts[2] !== 'lesson') return false;
    if (parts[1] !== String(courseId) || parts[3] !== String(idx)) return false;
    return quiz ? (parts.length === 5 && parts[4] === 'quiz') : parts.length === 4;
  }

  function label(seconds) {
    seconds = Math.floor(+seconds || 0);
    if (seconds < 60) return seconds > 0 ? 'under a minute' : 'no time yet';
    var h = Math.floor(seconds / 3600), m = Math.floor((seconds % 3600) / 60);
    if (!h) return m + ' min';
    return m ? h + ' h ' + m + ' min' : h + ' h';
  }

  function plural(n, one, many) { return n + ' ' + (n === 1 ? one : many); }

  // One line for a set of study-log counts ({seconds, questions, quizzes,
  // completed}); a count of zero is left out, and nothing at all gives ''.
  function countsLine(counts) {
    counts = counts || {};
    var parts = [];
    var s = Math.floor(+counts.seconds || 0);
    if (s > 0) parts.push(label(s) + ' studied');
    var done = Math.floor(+counts.completed || 0);
    if (done > 0) parts.push(plural(done, 'lesson completed', 'lessons completed'));
    var quizzes = Math.floor(+counts.quizzes || 0);
    if (quizzes > 0) parts.push(plural(quizzes, 'quiz taken', 'quizzes taken'));
    var asked = Math.floor(+counts.questions || 0);
    if (asked > 0) parts.push(plural(asked, 'question asked', 'questions asked'));
    return parts.join(' · ');
  }

  // ─── The catalog and course figures ─────────────────────────────────

  function line(cls, text) {
    var el = document.createElement('div');
    el.className = cls;
    el.textContent = text;
    return el;
  }

  function clearOwn(root) {
    root.querySelectorAll('.lt-line, .lt-sub, .lt-card').forEach(function (el) { el.remove(); });
  }

  // The report sent when a lesson was last left. The catalog and course pages
  // (and the next lesson's clock) wait for it before they read the log, so
  // the figures they show include the lesson the learner has just come from.
  // It never rejects.
  var lastReport = null;
  function settled() { return Promise.resolve(lastReport); }

  // Each page asks once per visit; a reply for a page the learner has since
  // left is dropped (the same element is reused for every course).
  var visit = 0;

  // The catalog: a strip with today and the last seven days across every
  // course, and each card's own time. Draws nothing until there is something.
  async function mountCatalog(strip, grid) {
    var mine = ++visit;
    if (strip) strip.textContent = '';
    await settled();
    var res = await EOS.apiSafe('/learn/api/study-log');
    if (mine !== visit || !res || res.error || !res.week) return;
    var week = countsLine(res.week);
    if (strip && week && document.body.contains(strip)) {
      [['Today', countsLine(res.today) || 'nothing yet'], ['Last 7 days', week]].forEach(function (row) {
        var item = document.createElement('span');
        item.className = 'lt-item';
        var name = document.createElement('span');
        name.className = 'lt-name';
        name.textContent = row[0];
        item.appendChild(name);
        item.appendChild(document.createTextNode(' ' + row[1]));
        strip.appendChild(item);
      });
    }
    if (!grid || !document.body.contains(grid)) return;
    clearOwn(grid);
    var byCourse = res.seconds_by_course || {};
    grid.querySelectorAll('.course-card').forEach(function (card) {
      var seconds = Math.floor(+byCourse[card.dataset.id] || 0);
      var bar = card.querySelector('.progress-label');
      if (seconds > 0 && bar) bar.insertAdjacentElement('afterend', line('lt-card', '⏱ ' + label(seconds) + ' studied'));
    });
  }

  // The course page: one line of totals under the progress bar, and each
  // syllabus row's own time and questions. lessons: the course's lesson list,
  // in row order.
  async function mountCourse(root, courseId, lessons) {
    var mine = ++visit;
    if (!root) return;
    await settled();
    var res = await EOS.apiSafe('/learn/api/study-log?course=' + encodeURIComponent(courseId));
    if (mine !== visit || !res || res.error || !res.course || !document.body.contains(root)) return;
    clearOwn(root);
    var total = countsLine(res.course.total);
    var bar = root.querySelector('.progress-label');
    if (total && bar) bar.insertAdjacentElement('afterend', line('lt-line', 'Your study so far: ' + total));
    var rows = root.querySelectorAll('.lesson-list .lesson-row');
    var perLesson = res.course.lessons || {};
    (lessons || []).forEach(function (lesson, i) {
      var counts = perLesson[String(lesson.index)];
      var meta = rows[i] && rows[i].querySelector('.lesson-meta');
      var text = counts ? countsLine({ seconds: counts.seconds, questions: counts.questions }) : '';
      if (meta && text) meta.appendChild(line('sub lt-sub', text));
    });
  }

  // ─── The running clock ──────────────────────────────────────────────

  // run:   bumped by every start and stop, so a reply for a lesson the
  //        learner has left can tell it is stale.
  // saved: this lesson's total on the server (null until the first reply).
  var S = { courseId: null, idx: 0, chip: null, timer: null, state: null,
            lastInputAt: 0, lastReportAt: 0, saved: null, sending: false, run: 0 };
  var bound = false;
  var ROUTE = '/learn/api/study-time';

  function bindOnce() {
    if (bound) return;
    bound = true;
    var touch = function () { S.lastInputAt = Date.now(); };
    // Input the learner made. Not `scroll`: the page scrolls itself (a new
    // answer coming into view), and that is not the learner being there.
    // Scrolling by wheel, touch, keys or the scrollbar is covered by these.
    ['keydown', 'pointerdown', 'pointermove', 'wheel', 'touchstart'].forEach(function (ev) {
      document.addEventListener(ev, touch, { passive: true, capture: true });
    });
    document.addEventListener('visibilitychange', function () {
      if (document.visibilityState === 'hidden') { tick(true); report(true); }
      // Coming back to the tab is the learner's own act, so it counts as input.
      else if (S.state) { S.state.last = Date.now(); S.lastInputAt = Date.now(); }
    });
    window.addEventListener('pagehide', function () { tick(true); report(true); });
  }

  function videoPlaying() {
    var vids = document.querySelectorAll('#lesson-view video');
    for (var i = 0; i < vids.length; i++) {
      if (!vids[i].paused && !vids[i].ended) return true;
    }
    return false;
  }

  // leaving: the caller reports straight after, so the tick must not start a
  // periodic report of its own (that one would not be the keepalive kind).
  function tick(leaving) {
    if (!S.state) return;
    var now = Date.now();
    S.state = step(S.state, now, isActive({
      visible: document.visibilityState === 'visible', playing: videoPlaying(),
      now: now, lastInputAt: S.lastInputAt,
    }));
    paint();
    if (!leaving && now - S.lastReportAt >= REPORT_MS) report(false);
  }

  function paint() {
    if (!S.chip || !S.state || !document.body.contains(S.chip)) return;
    if (S.saved === null) { S.chip.textContent = ''; return; }
    var shown = S.saved + Math.floor(S.state.pendingMs / 1000);
    S.chip.textContent = '⏱ Studied: ' + label(shown);
    S.chip.title = 'Time you have spent on this lesson, counted while it is open and you are active';
  }

  // Send what is on the clock. leaving: the page is being hidden or the lesson
  // left, so the request is the keepalive kind, which survives the page going
  // away. Either way the reply puts back whatever the server did not count,
  // as long as this lesson's clock is still the one running.
  function report(leaving) {
    if (!S.state || S.courseId === null) return;
    if (S.sending && !leaving) return;
    var take = takeSeconds(S.state.pendingMs);
    // With nothing to add, only the very first report goes out: it carries 0
    // seconds and fetches the saved total for the chip.
    if (!take.seconds && (leaving || S.saved !== null)) { S.lastReportAt = Date.now(); return; }
    S.state.pendingMs = take.restMs;
    // More than one report's worth is waiting: send the next on the next tick.
    S.lastReportAt = take.restMs >= 1000 ? 0 : Date.now();
    var run = S.run, sent = take.seconds;
    var opts = { method: 'POST', headers: { 'Content-Type': 'application/json' }, keepalive: !!leaving,
                 body: JSON.stringify({ course_id: S.courseId, lesson_index: S.idx, seconds: sent }) };
    if (!leaving) S.sending = true;
    var done = EOS.apiFetch(ROUTE, opts)
      .then(function (resp) { return resp.ok ? resp.json() : null; })
      .catch(function () { return null; })
      .then(function (res) {
        if (S.run !== run || !S.state) return;  // the learner has left this lesson
        if (!leaving) S.sending = false;
        S.state.pendingMs = afterReply(S.state.pendingMs, sent, res);
        if (res && res.ok === true && typeof res.lesson_seconds === 'number') S.saved = res.lesson_seconds;
        paint();
      });
    if (leaving) lastReport = done;
  }

  // Start counting for one lesson. chip: an element to show the total in, or
  // null. opts.quiz: this is the lesson's quiz view, which counts toward the
  // lesson. Does nothing when the address bar no longer names that view.
  function start(courseId, idx, chip, opts) {
    stop();
    if (!routeIsLesson(location.hash, courseId, idx, !!(opts && opts.quiz))) return;
    bindOnce();
    var now = Date.now();
    S.courseId = courseId; S.idx = idx; S.chip = chip || null;
    S.state = { last: now, pendingMs: 0 };
    S.lastInputAt = now; S.saved = null; S.sending = false; S.lastReportAt = now;
    var run = ++S.run;
    S.timer = setInterval(tick, TICK_MS);
    // The first report reads the saved total, so it waits for the report sent
    // on leaving the previous view (often this same lesson's quiz).
    settled().then(function () { if (S.run === run) report(false); });
  }

  // Stop counting and send what is left.
  function stop() {
    if (S.timer) { clearInterval(S.timer); S.timer = null; }
    if (S.state) { tick(true); report(true); }
    S.state = null; S.courseId = null; S.chip = null; S.run += 1;
  }

  return { start: start, stop: stop, mountCatalog: mountCatalog, mountCourse: mountCourse,
           label: label, countsLine: countsLine, isActive: isActive, step: step,
           takeSeconds: takeSeconds, afterReply: afterReply, routeIsLesson: routeIsLesson,
           IDLE_MS: IDLE_MS, MAX_GAP_MS: MAX_GAP_MS, REPORT_MS: REPORT_MS,
           MAX_REPORT_SECONDS: MAX_REPORT_SECONDS };
})();
