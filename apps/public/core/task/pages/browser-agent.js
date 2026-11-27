// Register the existing Task agenda as an opt-in tool for this browser tab.
(() => {
  const context = document.modelContext;
  const actions = document.querySelector('.eos-ph-actions');
  if (typeof context?.registerTool !== 'function' || !actions) return;

  const periods = ['overdue', 'today', 'tomorrow', 'this_week', 'later'];
  const limit = 25;
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'eos-btn eos-btn-sm eos-btn-ghost task-browser-agent';
  button.textContent = 'Share due tasks with browser agent';
  button.title = 'Share open task titles and due dates in this tab. Click again to stop sharing.';
  button.setAttribute('aria-pressed', 'false');
  actions.append(button);

  let registration = null;

  function stopSharing() {
    registration?.abort();
    registration = null;
    button.disabled = false;
    button.setAttribute('aria-pressed', 'false');
  }

  button.addEventListener('click', async event => {
    if (registration) {
      stopSharing();
      return;
    }
    if (!event.isTrusted) return;

    const controller = new AbortController();
    registration = controller;
    button.disabled = true;
    try {
      await context.registerTool({
        name: 'emptyos_list_due_tasks',
        title: 'List due tasks',
        description: 'List up to 25 open EmptyOS tasks in one due-date period, in agenda order.',
        inputSchema: {
          type: 'object',
          properties: {when: {type: 'string', enum: periods}},
          required: ['when'],
          additionalProperties: false,
        },
        annotations: {readOnlyHint: true, untrustedContentHint: true},
        async execute(input, options) {
          const when = input?.when;
          if (!periods.includes(when)) throw new Error('Choose a supported due-date period.');
          const signal = options?.signal
            ? AbortSignal.any([controller.signal, options.signal]) : controller.signal;
          signal.throwIfAborted();
          const result = await EOS.api('/task/api/agenda?when=' + when, {signal});
          signal.throwIfAborted();
          if (!Array.isArray(result.tasks)) throw new Error('The task agenda is unavailable.');
          return {
            when,
            total: result.count,
            tasks: result.tasks.slice(0, limit).map(task => ({title: task.text, due: task.due})),
          };
        },
      }, {signal: controller.signal});
      if (registration === controller) button.setAttribute('aria-pressed', 'true');
    } catch (error) {
      if (registration === controller) {
        stopSharing();
        EOS_UI.toast('Could not share due tasks with the browser agent.', false);
      }
    } finally {
      if (registration === controller) button.disabled = false;
    }
  });

  window.addEventListener('pagehide', stopSharing);
})();
