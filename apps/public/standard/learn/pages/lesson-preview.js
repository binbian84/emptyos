window.LessonPreview = (() => {
  const dialog = document.getElementById('lesson-preview-dialog');
  if (typeof dialog?.showModal !== 'function') return null;

  const selector = document.getElementById('lesson-preview-select');
  const status = dialog.querySelector('[data-preview-status]');
  const body = dialog.querySelector('[data-preview-body]');
  const heading = dialog.querySelector('[data-preview-heading]');
  const meta = dialog.querySelector('[data-preview-meta]');
  const excerpt = dialog.querySelector('[data-preview-excerpt]');
  const topics = dialog.querySelector('[data-preview-topics]');
  const openLesson = dialog.querySelector('[data-preview-open]');
  let course = '';
  let pending = null;

  async function showSelected() {
    pending?.abort();
    const request = new AbortController();
    pending = request;
    status.textContent = 'Loading lesson preview…';
    body.hidden = true;
    const id = encodeURIComponent(course);
    const index = selector.value;
    openLesson.href = '#course/' + id + '/lesson/' + index;
    openLesson.hidden = false;

    try {
      const lesson = await EOS.api('/learn/api/courses/' + id + '/lessons/' + index + '/preview', {
        signal: request.signal,
      });
      if (pending !== request || !dialog.open) return;
      if (lesson.error) throw new Error(lesson.error);
      const isQuiz = lesson.kind === 'quiz';
      const duration = lesson.duration_min > 0 ? ' · ' + lesson.duration_min + ' min' : '';
      meta.textContent = (isQuiz ? 'Quiz' : 'Reading') + duration;
      heading.textContent = lesson.title;
      excerpt.textContent = isQuiz ? 'Open the lesson to start the knowledge check.' : lesson.excerpt;
      excerpt.hidden = !excerpt.textContent;
      topics.replaceChildren(...lesson.topics.map(label => {
        const item = document.createElement('li');
        item.textContent = label;
        return item;
      }));
      topics.hidden = lesson.topics.length === 0;
      status.textContent = excerpt.hidden && topics.hidden ? 'Preview text is unavailable.' : '';
      body.hidden = false;
    } catch (error) {
      if (pending === request && dialog.open) status.textContent = 'Could not load this lesson preview.';
    }
  }

  selector.addEventListener('change', showSelected);
  openLesson.addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    pending?.abort();
    pending = null;
  });
  window.addEventListener('hashchange', () => {
    if (dialog.open) dialog.close();
  });

  function mount(view, courseId, lessons) {
    if (!lessons.length) return;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'eos-btn';
    button.textContent = 'Preview lessons';
    button.title = 'View lesson topics before starting the course';
    button.addEventListener('click', () => {
      course = courseId;
      selector.replaceChildren(...lessons.map(lesson => new Option(lesson.title, lesson.index)));
      dialog.showModal();
      showSelected();
    });
    view.querySelector('.course-actions').append(button);
  }

  return {mount};
})();
