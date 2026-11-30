import { maskProtected, replaceChecked, restoreProtected } from './portal-ime-review.mjs';
import { requestChinese, withChinese } from './portal-ime-chinese.mjs';

const byId = name => document.getElementById(name);
const pane = byId('ime-quick-actions');
const input = byId('ime-quick-input');
const status = byId('ime-quick-status');
const region = byId('ime-proofread-region');
const originalInput = byId('ime-proofread-input');
const preview = byId('ime-proofread-preview');
const finding = byId('ime-proofread-finding');
const projectList = byId('ime-quick-projects');
const operation = byId('ime-quick-operation');
const termFields = Object.fromEntries(['pinyin', 'chinese', 'english'].map(
    field => [field, byId('ime-quick-term-' + field)],
));
const MAX_TEXT = 4000;
const MAX_MARKS = 16;
const LIVE_POLL_MS = 650;

let view = '';
let draft = '';
let review = [];
let ignored = new Set();
let edits = [];
let worker;
let checkId = 0;
// The Chinese check of the draft the worker is checking now.
let pendingChinese = Promise.resolve([]);
let checkReady = false;
let navigation = 0;
const pendingWrites = new Map();
let saving = false;
let activeTerms = [];
let activeProject;
let projectRequest = 0;
let projectLoading = false;
let projectMutation = false;
let selectedTerm = '';
let rewriteId = 0;
let rewrite = '';
let reviewOrigin;
let liveReview;
let applying = false;
let windowGeneration = 0;
const entries = { project: '', capture: '' };

function announce(message = '') {
    status.textContent = message;
}

function quick() {
    return window.EOS?.quickHost?.active();
}

function setView(next, selected = '') {
    if (applying) return;
    if (!quick()) return;
    if (view === 'capture' || view === 'project') entries[view] = input.value;
    view = next;
    navigation++;
    announce();
    pane.hidden = false;
    pane.parentElement.classList.add('ime-quick-active');
    document.body.classList.add('ime-quick-visible');
    pane.querySelectorAll('[data-ime-view]').forEach(button => {
        button.setAttribute('aria-current', String(button.dataset.imeView === next));
    });
    byId('ime-quick-entry').hidden = next === 'proofread';
    byId('ime-proofread').hidden = next !== 'proofread';
    projectList.hidden = true;
    projectList.replaceChildren();
    byId('ime-quick-project-operation').hidden = next !== 'project';
    if (next === 'proofread') {
        if (selected) {
            originalInput.value = selected;
            beginReview();
        } else {
            const target = preview.hidden ? originalInput : byId('ime-proofread-copy');
            target.focus();
        }
    } else {
        input.value = entries[next];
        entryLabels();
        byId('ime-quick-submit').disabled = next === 'capture' && saving;
        (input.hidden ? termFields.pinyin : input).focus();
    }
}

function entryLabels() {
    const kind = view === 'project' ? operation.value : 'capture';
    byId('ime-quick-input-label').textContent = {
        capture: '记到收件箱', open: '查找项目', find: '要查找的关键词', task: '任务内容', decision: '决定内容', terms: '',
    }[kind];
    byId('ime-quick-submit').textContent = {
        capture: '保存', open: '查找', find: '查找依据', task: '保存任务', decision: '记录决定', terms: '加入词表',
    }[kind];
    input.hidden = kind === 'terms';
    input.required = kind !== 'terms';
    byId('ime-quick-term-fields').hidden = kind !== 'terms';
    termFields.pinyin.required = termFields.chinese.required = kind === 'terms';
}

async function refreshProject() {
    const request = ++projectRequest;
    projectLoading = true;
    syncApply();
    let project;
    try {
        project = await EOS.api('/projects/api/ime/active');
    } catch {
        project = null;
    }
    if (request !== projectRequest) return;
    projectLoading = false;
    activeProject = project?.id ? project : null;
    const words = Array.isArray(project?.words) ? project.words : [];
    const termsChanged = words.length !== activeTerms.length || words.some((word, index) => word !== activeTerms[index]);
    activeTerms = words;
    byId('ime-quick-project-context').hidden = !activeProject;
    byId('ime-quick-project-name').textContent = activeProject?.name || '';
    byId('ime-proofread-project').hidden = !activeProject || preview.hidden;
    for (const option of operation.options) option.disabled = option.value !== 'open' && !activeProject;
    if (!activeProject) operation.value = 'open';
    if (view === 'project') entryLabels();
    if (termsChanged && view === 'proofread' && !preview.hidden) check();
    else syncApply();
}

function restartReview(clear = false) {
    checkId++;
    checkReady = false;
    cancelRewrite();
    byId('ime-rewrite-control').hidden = true;
    byId('ime-rewrite-control').open = false;
    if (clear) originalInput.value = '';
    draft = '';
    reviewOrigin = undefined;
    selectedTerm = '';
    review = [];
    edits = [];
    ignored.clear();
    originalInput.hidden = false;
    byId('ime-proofread-label').hidden = false;
    preview.hidden = true;
    preview.replaceChildren();
    finding.hidden = true;
    byId('ime-proofread-original').textContent = '';
    byId('ime-proofread-replacement').textContent = '';
    byId('ime-proofread-reason').textContent = '';
    byId('ime-proofread-undo').disabled = true;
    byId('ime-proofread-edit').hidden = true;
    byId('ime-proofread-copy').hidden = true;
    byId('ime-proofread-apply').hidden = true;
    byId('ime-proofread-marks').hidden = true;
    byId('ime-proofread-live').hidden = true;
    byId('ime-proofread-project').hidden = true;
    byId('ime-proofread-check').hidden = false;
    byId('ime-proofread-check').textContent = '检查';
}

function close() {
    if (applying) return;
    resetPanel();
    window.EOS?.quickHost?.dismiss();
}

function resetPanel() {
    restartReview(true);
    worker?.terminate();
    worker = undefined;
    projectRequest++;
    projectLoading = false;
    activeProject = null;
    activeTerms = [];
    byId('ime-quick-project-context').hidden = true;
    navigation++;
    view = '';
    entries.capture = '';
    entries.project = '';
    input.value = '';
    for (const field of Object.values(termFields)) field.value = '';
    pane.hidden = true;
    pane.parentElement.classList.remove('ime-quick-active');
    document.body.classList.remove('ime-quick-visible');
}

function renderFinding(message) {
    const current = review[0];
    const mark = document.createElement('mark');
    finding.hidden = !current;
    if (current) {
        mark.textContent = current.original;
        preview.replaceChildren(
            document.createTextNode(draft.slice(0, current.start)),
            mark,
            document.createTextNode(draft.slice(current.end)),
        );
        byId('ime-proofread-original').textContent = current.original || '（插入）';
        byId('ime-proofread-replacement').textContent = current.replacement || '（删除）';
        byId('ime-proofread-reason').textContent = current.reason;
    } else {
        preview.textContent = draft;
    }
    byId('ime-proofread-undo').disabled = edits.length === 0;
    syncApply();
    if (view === 'proofread') announce(message ?? (current ? String(review.length) + ' 条建议' : '未发现可应用的建议'));
}

function syncApply() {
    const button = byId('ime-proofread-apply');
    button.hidden = !reviewOrigin || !draft.trim() || draft.length > MAX_TEXT || draft === reviewOrigin.original
        || /[\x00-\x1f\x7f-\x9f\u2028\u2029\ufffc]/.test(draft);
    button.disabled = applying;
    const marks = byId('ime-proofread-marks');
    marks.hidden = !reviewOrigin?.canMark || sourceMarks().length === 0;
    marks.disabled = applying;
    const live = byId('ime-proofread-live');
    live.hidden = !reviewOrigin?.canLive || draft !== reviewOrigin.original;
    live.disabled = applying || projectLoading || !checkReady;
    byId('ime-proofread-copy').classList.toggle('eos-btn-primary', button.hidden);
}

function sourceMarks() {
    if (!(reviewOrigin?.canMark || reviewOrigin?.canLive) || draft !== reviewOrigin.original) return [];
    return markOffsets(review);
}

function markOffsets(findings) {
    return findings.filter(({ start, end }) => start < end).slice(0, MAX_MARKS).map(({ start, end }) => [start, end]);
}

function stopLiveReview() {
    const session = liveReview;
    if (!session) return;
    liveReview = undefined;
    clearTimeout(session.timer);
    session.worker.terminate();
    EOS.quickHost.bridge()?.stop_live_ime_review?.(session.generation)?.catch(() => {});
}

function runLiveReview(generation, options) {
    const bridge = EOS.quickHost.bridge();
    if (generation !== windowGeneration || !bridge?.next_live_ime_check || !bridge?.answer_live_ime_check) return;
    stopLiveReview();
    const linter = new Worker(new URL('./portal-ime-proofread-worker.mjs', import.meta.url), { type: 'module' });
    const session = { generation, worker: linter, timer: undefined, revision: 0 };
    liveReview = session;
    const current = () => liveReview === session && generation === windowGeneration;
    const poll = async () => {
        if (!current()) return;
        try {
            const packet = await bridge.next_live_ime_check(generation);
            if (!current()) return;
            if (packet?.status === 'idle') {
                session.timer = setTimeout(poll, LIVE_POLL_MS);
                return;
            }
            if (packet?.status !== 'check' || typeof packet.text !== 'string' || packet.text.length > MAX_TEXT
                || !Number.isSafeInteger(packet.revision) || packet.revision <= session.revision) {
                stopLiveReview();
                return;
            }
            session.revision = packet.revision;
            // Match the engine's four-second work lease.
            session.timer = setTimeout(stopLiveReview, 4000);
            // Inside the lease above, with time left to answer it.
            session.chinese = requestChinese(bridge, packet.text, { terms: options.terms, waitMs: 2500 });
            linter.postMessage({ ...options, id: packet.revision, text: packet.text });
        } catch {
            if (current()) stopLiveReview();
        }
    };
    linter.onmessage = async ({ data }) => {
        if (!current() || data.id !== session.revision) return;
        clearTimeout(session.timer);
        if (data.error) return stopLiveReview();
        try {
            const findings = await withChinese(data.findings, session.chinese,
                () => current() && data.id === session.revision);
            if (!findings) return;
            // A newer revision may already be pending in the engine.
            await bridge.answer_live_ime_check(generation, data.id, markOffsets(findings));
            if (current()) session.timer = setTimeout(poll, LIVE_POLL_MS);
        } catch {
            if (current()) stopLiveReview();
        }
    };
    linter.onerror = () => { if (current()) stopLiveReview(); };
    poll();
}

async function applyResult(action = 'replace') {
    const target = reviewOrigin;
    if (!target || applying) return;
    const spans = action !== 'replace' ? sourceMarks() : [];
    const unchanged = draft === target.original;
    if (action === 'replace' ? unchanged : !unchanged) return;
    if (action === 'mark' && (!target.canMark || !spans.length)) return;
    if (action === 'live' && (!target.canLive || projectLoading || !checkReady)) return;
    const liveOptions = { region: region.value, terms: activeTerms.slice() };
    applying = true;
    reviewOrigin = undefined;
    checkId++;
    cancelRewrite();
    syncApply();
    const controls = Array.from(pane.querySelectorAll('button, input, textarea, select'), control => [control, control.disabled]);
    for (const [control] of controls) control.disabled = true;
    announce('正在核对原文选区');
    let status;
    try {
        const bridge = EOS.quickHost.bridge();
        let reply;
        if (action === 'live') reply = await bridge?.start_live_ime_review?.(target.generation, spans);
        else if (action === 'mark') reply = await bridge?.mark_ime_selection?.(target.generation, spans);
        else reply = await bridge?.apply_ime_selection?.(target.generation, draft);
        status = reply?.status;
    } catch {
        status = 'unknown';
    } finally {
        applying = false;
        for (const [control, disabled] of controls) control.disabled = disabled;
        syncApply();
    }
    if (action === 'live' && status === 'applied') {
        try { runLiveReview(target.generation, liveOptions); }
        catch { EOS.quickHost.bridge()?.stop_live_ime_review?.(target.generation)?.catch(() => {}); }
    }
    if (target.generation !== windowGeneration || view !== 'proofread') return;
    if (action === 'live') {
        announce(status === 'applied' ? '已开启原文持续校对' : '无法开启持续校对。可以在这里查看建议。');
        if (status !== 'applied') byId('ime-proofread-copy').focus();
    } else if (action === 'mark') {
        announce(status === 'applied' ? '已在原文中标出建议' : '无法在原文中标出。可以在这里查看建议。');
        if (status !== 'applied') byId('ime-proofread-copy').focus();
    } else if (status === 'applied') announce('已应用到原文');
    else if (status === 'refused') announce('无法应用到原选区。可以复制结果。');
    else announce('未收到写回回执。请先检查原文。');
}

function signature(item) {
    return JSON.stringify([item.start, item.end, item.kind, item.original, item.replacement]);
}

function unavailable() {
    byId('ime-proofread-check').hidden = false;
    byId('ime-proofread-check').textContent = '重试';
    renderFinding('校对暂不可用。原文已保留。');
}

function check() {
    if (applying) return;
    const id = ++checkId;
    checkReady = false;
    cancelRewrite();
    review = [];
    renderFinding('正在检查');
    byId('ime-proofread-check').hidden = true;
    if (!worker) {
        worker = new Worker(new URL('./portal-ime-proofread-worker.mjs', import.meta.url), { type: 'module' });
        worker.onmessage = async ({ data }) => {
            if (data.id !== checkId) return;
            if (data.error) return unavailable();
            const findings = await withChinese(data.findings, pendingChinese, () => data.id === checkId);
            if (!findings) return;
            review = findings.filter(item => !ignored.has(signature(item)));
            checkReady = true;
            renderFinding();
        };
        worker.onerror = () => {
            worker.terminate();
            worker = undefined;
            checkReady = false;
            if (draft) unavailable();
        };
    }
    pendingChinese = requestChinese(EOS.quickHost.bridge(), draft, { terms: activeTerms });
    worker.postMessage({ id, text: draft, region: region.value, terms: activeTerms });
}

function beginReview() {
    if (!preview.hidden) return check();
    if (!originalInput.value.trim()) return originalInput.focus();
    draft = originalInput.value.slice(0, MAX_TEXT);
    originalInput.hidden = true;
    byId('ime-proofread-label').hidden = true;
    preview.hidden = false;
    byId('ime-proofread-edit').hidden = false;
    byId('ime-proofread-copy').hidden = false;
    byId('ime-proofread-project').hidden = !activeProject;
    byId('ime-rewrite-control').hidden = false;
    check();
    byId('ime-proofread-copy').focus();
}

async function copyResult() {
    try {
        await navigator.clipboard.writeText(draft);
        if (view === 'proofread') announce('已复制');
    } catch {
        if (view !== 'proofread') return;
        preview.textContent = draft;
        const range = document.createRange();
        range.selectNodeContents(preview);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        announce('已选中结果，请手动复制');
    }
}

function cancelRewrite() {
    rewriteId++;
    rewrite = '';
    byId('ime-rewrite-preview').hidden = true;
    byId('ime-rewrite-text').textContent = '';
    byId('ime-rewrite-model').textContent = '';
    byId('ime-rewrite-run').disabled = false;
}

async function requestRewrite() {
    const masked = maskProtected(draft, activeTerms);
    if (!masked) return announce('原文包含保留标记，无法生成预览。');
    cancelRewrite();
    const id = rewriteId;
    byId('ime-rewrite-run').disabled = true;
    announce('本机模型正在生成预览');
    try {
        const result = await EOS.post('/portal/api/ime/rewrite', {
            text: masked.text, operation: byId('ime-rewrite-operation').value,
        });
        if (id !== rewriteId || view !== 'proofread') return;
        if (!result.preview) throw new Error(result.error || '未收到写作预览');
        const restored = restoreProtected(result.preview, masked.tokens);
        if (!restored || restored.length > MAX_TEXT * 2) throw new Error('预览超限或改变了受保护的内容。原文已保留。');
        rewrite = restored;
        byId('ime-rewrite-text').textContent = rewrite;
        byId('ime-rewrite-model').textContent = result.model || 'Ollama';
        byId('ime-rewrite-preview').hidden = false;
        announce();
    } catch (error) {
        if (id === rewriteId && view === 'proofread') announce(error.message || '暂时无法生成预览');
    } finally {
        if (id === rewriteId) byId('ime-rewrite-run').disabled = false;
    }
}

async function openProject(project) {
    const path = '/projects/workspace/' + encodeURIComponent(project.id);
    await EOS.quickHost.openMain(path);
}

async function writeOnce(path, content, accepted) {
    const body = JSON.stringify(content);
    // Keep a retry identifier without retaining the submitted text in the map.
    const bytes = new TextEncoder().encode(path + body);
    const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)).join(',');
    let key = pendingWrites.get(hash);
    if (!key) {
        key = crypto.randomUUID();
        pendingWrites.set(hash, key);
    }
    const response = await EOS.apiFetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': key },
        body,
    });
    const result = await response.json();
    if (!response.ok || !accepted(result)) throw new Error(result.error || '未收到保存回执');
    pendingWrites.delete(hash);
    return result;
}

async function projectAction(text) {
    const project = activeProject;
    if (!project) return announce('请先从项目页启用词表。');
    const action = operation.value;
    const term = action === 'terms' ? Object.fromEntries(Object.entries(termFields).map(
        ([key, field]) => [key, field.value.trim()],
    )) : undefined;
    if ((!text && !term) || projectMutation) return;
    const version = ++navigation;
    projectMutation = true;
    announce(action === 'find' ? '正在查找' : '正在保存到 ' + project.name);
    try {
        const path = '/projects/api/ime/project-action';
        const content = { project: project.id, version: project.version, action, text, term };
        const result = action === 'find' ? await EOS.post(path, content) :
            await writeOnce(path, content, result => result.ok === true);
        if (result.error) throw new Error(result.error);
        if (action === 'find') {
            if (version !== navigation) return;
            projectList.replaceChildren(...result.matches.map(match => {
                const button = document.createElement('button');
                const excerpt = document.createElement('span');
                button.type = 'button';
                button.className = 'eos-btn';
                button.textContent = match.name;
                excerpt.className = 'ime-quick-snippet';
                excerpt.textContent = match.snippet;
                button.append(excerpt);
                button.addEventListener('click', () => {
                    const target = '/projects/workspace/' + encodeURIComponent(project.id) + '?doc=' + encodeURIComponent(match.doc);
                    EOS.quickHost.openMain(target);
                });
                return button;
            }));
            projectList.hidden = !result.matches.length;
            announce(result.matches.length ? '' : '当前项目没有找到匹配的摘录');
        } else {
            if (!result.ok) throw new Error('未收到保存回执');
            if (entries.project.trim() === text) entries.project = '';
            if (view === 'project' && operation.value === action && input.value.trim() === text) input.value = '';
            if (term) {
                for (const [key, field] of Object.entries(termFields)) {
                    if (field.value.trim() === term[key]) field.value = '';
                }
                await refreshProject();
            }
            if (version === navigation) announce('已保存到 ' + project.name);
        }
    } catch (error) {
        if (version === navigation) announce(error.message || '项目操作失败');
    } finally {
        projectMutation = false;
    }
}

async function submit(event) {
    event.preventDefault();
    if (event.isComposing || composing) return;
    const text = input.value.trim();
    if (view === 'project' && operation.value !== 'open') return projectAction(text);
    if (!text) return;
    const version = navigation;
    if (view === 'capture') {
        if (saving) return;
        saving = true;
        byId('ime-quick-submit').disabled = true;
        announce('正在保存');
        try {
            await writeOnce('/quick-action/api/add', { text, tag: 'note' }, result => Boolean(result.timestamp));
            if (entries.capture.trim() === text) entries.capture = '';
            if (view === 'capture' && input.value.trim() === text) input.value = '';
            if (version === navigation) {
                announce('已保存到收件箱');
                input.focus();
            }
        } catch {
            if (version === navigation) announce('暂未收到保存回执。保留原文，可重试。');
        } finally {
            saving = false;
            if (view === 'capture') byId('ime-quick-submit').disabled = false;
        }
    } else if (view === 'project') {
        const request = ++navigation;
        announce('正在查找');
        projectList.hidden = true;
        try {
            const rows = await EOS.api('/projects/api/projects');
            if (request !== navigation) return;
            const needle = text.toLocaleLowerCase();
            const matches = rows.filter(row => typeof row.id === 'string' && typeof row.name === 'string' &&
                (row.id.toLocaleLowerCase().includes(needle) || row.name.toLocaleLowerCase().includes(needle)));
            projectList.replaceChildren(...matches.map(project => {
                const button = document.createElement('button');
                button.type = 'button';
                button.className = 'eos-btn';
                button.textContent = project.name + ' (' + project.id + ')';
                button.addEventListener('click', () => openProject(project));
                return button;
            }));
            projectList.hidden = !matches.length;
            announce(matches.length ? '' : '未找到匹配的项目');
            projectList.firstElementChild?.focus();
        } catch {
            if (request === navigation) announce('项目暂不可用。请重试。');
        }
    }
}

let composing = false;
const entryForm = byId('ime-quick-entry');
entryForm.addEventListener('compositionstart', () => { composing = true; });
entryForm.addEventListener('compositionend', () => { composing = false; });
entryForm.addEventListener('keydown', event => {
    if (event.key === 'Enter' && (event.isComposing || event.keyCode === 229)) event.preventDefault();
});
entryForm.addEventListener('submit', submit);
byId('ime-quick-close').addEventListener('click', close);
byId('ime-quick-deactivate').addEventListener('click', async () => {
    try {
        const result = await EOS.post('/projects/api/ime/deactivate', {});
        if (result.error) throw new Error(result.error);
        await refreshProject();
        if (view === 'proofread' && !preview.hidden) check();
        else announce('已停用项目词表');
    } catch {
        announce('暂时无法停用项目词表');
    }
});
operation.addEventListener('change', () => {
    navigation++;
    projectList.hidden = true;
    entryLabels();
    if (operation.value === 'terms' && selectedTerm.length <= 160) {
        if (/^\p{Script=Han}+$/u.test(selectedTerm)) termFields.chinese.value ||= selectedTerm;
        else if (/[A-Za-z]/.test(selectedTerm) && !/\p{Script=Han}/u.test(selectedTerm)) termFields.english.value ||= selectedTerm;
    }
    announce();
});
byId('ime-proofread-check').addEventListener('click', beginReview);
byId('ime-rewrite-run').addEventListener('click', requestRewrite);
byId('ime-rewrite-cancel').addEventListener('click', cancelRewrite);
byId('ime-rewrite-accept').addEventListener('click', () => {
    if (!rewrite) return;
    edits.push(draft);
    draft = rewrite;
    ignored.clear();
    check();
});
byId('ime-proofread-copy').addEventListener('click', copyResult);
byId('ime-proofread-apply').addEventListener('click', () => applyResult());
byId('ime-proofread-marks').addEventListener('click', () => applyResult('mark'));
byId('ime-proofread-live').addEventListener('click', () => applyResult('live'));
byId('ime-proofread-project').addEventListener('click', () => {
    selectedTerm = window.getSelection()?.toString().trim() || '';
    setView('project');
    operation.value = 'find';
    entryLabels();
    input.value = (selectedTerm || draft).replace(/\s+/g, ' ').slice(0, input.maxLength);
    input.focus();
});
byId('ime-proofread-edit').addEventListener('click', () => { restartReview(); announce(); originalInput.focus(); });
byId('ime-proofread-undo').addEventListener('click', () => {
    draft = edits.pop() ?? draft;
    ignored.clear();
    check();
});
byId('ime-proofread-accept').addEventListener('click', () => {
    const updated = review[0] && replaceChecked(draft, review[0]);
    if (updated == null) return;
    edits.push(draft);
    draft = updated;
    ignored.clear();
    check();
});
byId('ime-proofread-ignore').addEventListener('click', () => {
    const item = review.shift();
    if (item) ignored.add(signature(item));
    renderFinding();
});
region.addEventListener('change', () => { if (!preview.hidden) check(); });
pane.querySelectorAll('[data-ime-view]').forEach(button => {
    button.addEventListener('click', () => setView(button.dataset.imeView));
});
document.querySelectorAll('[data-ime-open]').forEach(button => {
    button.addEventListener('click', () => {
        setView(button.dataset.imeOpen);
        refreshProject();
    });
});
window.addEventListener('eos:ime-open', event => {
    const { action: mode, generation } = event.detail || {};
    if (applying || generation !== windowGeneration) return;
    restartReview(true);
    const action = mode === 'proofread' ? 'proofread' : 'capture';
    setView(action);
    refreshProject();
    if (action === 'proofread') {
        const request = navigation;
        const bridge = EOS.quickHost.bridge();
        bridge?.take_ime_selection?.(generation).then(result => {
            if (request !== navigation || !result?.text || originalInput.value || !preview.hidden) return;
            if (result.can_apply && typeof bridge.apply_ime_selection === 'function') {
                reviewOrigin = { generation, original: result.text,
                    canMark: result.can_mark === true && typeof bridge.mark_ime_selection === 'function',
                    canLive: result.can_live === true && typeof bridge.start_live_ime_review === 'function'
                        && typeof bridge.next_live_ime_check === 'function' && typeof bridge.answer_live_ime_check === 'function' };
            }
            originalInput.value = result.text;
            beginReview();
        }).catch(() => {});
    }
});
window.addEventListener('eos:quick-hidden', event => {
    if (event.detail === windowGeneration) resetPanel();
});
window.addEventListener('eos:quick-shown', event => {
    stopLiveReview();
    windowGeneration = event.detail;
    resetPanel();
}, { capture: true });
window.addEventListener('pagehide', stopLiveReview);
