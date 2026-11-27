const table = document.getElementById('project-ime-rows');
const panel = document.getElementById('project-ime-terms');
const status = document.getElementById('project-ime-status');
const toggle = document.getElementById('project-ime-toggle');
const sample = document.getElementById('project-ime-sample');
const reload = document.getElementById('project-ime-reload');
const fields = [
    ['pinyin', '拼音'], ['chinese', '中文'], ['english', '首选英文'], ['aliases', '别名'], ['source', '来源'],
];
const examples = [
    ['mu xian', '母线', 'busbar'],
    ['zai liu liang', '载流量', 'current rating'],
    ['jie di wang', '接地网', 'earthing grid'],
    ['ju bu fang dian', '局部放电', 'partial discharge'],
    ['dian lan', '电缆', 'cable'],
    ['hu tao', '护套', 'sheath'],
    ['jiao he', '校核', 'verification'],
    ['bian ya qi', '变压器', 'transformer'],
    ['bian dian zhan', '变电站', 'substation'],
    ['xu dian chi', '蓄电池', 'storage battery'],
    ['chu neng xi tong', '储能系统', 'energy storage system'],
    ['bing wang', '并网', 'grid connection'],
    ['duan lu qi', '断路器', 'circuit breaker'],
    ['duan lu dian liu', '短路电流', 'short-circuit current'],
    ['jue yuan dian zu', '绝缘电阻', 'insulation resistance'],
    ['chu dian dian ya', '触电电压', 'touch voltage'],
    ['kua bu dian ya', '跨步电压', 'step voltage'],
    ['lian jie xiang', '连接箱', 'link box'],
    ['dan dian jie di', '单点接地', 'single-point bonding'],
    ['jiao cha hu lian', '交叉互联', 'cross-bonding'],
    ['tu rang re zu lv', '土壤热阻率', 'soil thermal resistivity'],
    ['dian lan gou', '电缆沟', 'cable trench'],
    ['bi lei qi', '避雷器', 'surge arrester'],
    ['bian liu qi', '变流器', 'power converter'],
];
const path = '/projects/api/projects/' + location.pathname.split('/').filter(Boolean).at(-1) + '/ime-terms';
let loaded = false;
let busy = false;
let revision;

function addRow(value = {}) {
    const row = table.insertRow();
    for (const [key, label] of fields) {
        const input = document.createElement('input');
        input.type = 'text';
        input.dataset.key = key;
        input.maxLength = 160;
        input.setAttribute('aria-label', label);
        input.value = value[key] || '';
        row.insertCell().append(input);
    }
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'eos-btn eos-btn-sm';
    remove.textContent = '移除';
    remove.addEventListener('click', () => {
        row.remove();
        sample.disabled = table.rows.length !== 0;
    });
    row.insertCell().append(remove);
    sample.disabled = true;
    return row.querySelector('input');
}

async function load() {
    status.textContent = '正在读取词表';
    try {
        const result = await EOS.api(path);
        if (result.error) throw new Error(result.error);
        table.replaceChildren();
        result.terms.forEach(addRow);
        revision = result.revision;
        reload.hidden = true;
        status.textContent = result.active ? '输入法正在使用此项目词表' : '';
        sample.disabled = table.rows.length !== 0;
        loaded = true;
    } catch {
        status.textContent = '词表读取失败。请关掉此区域后重试。';
    }
}

async function save(publish) {
    if (!loaded || busy) return;
    const terms = Array.from(table.rows, row => Object.fromEntries(
        Array.from(row.querySelectorAll('input[data-key]'), input => [input.dataset.key, input.value.trim()]),
    )).filter(term => Object.values(term).some(Boolean));
    busy = true;
    status.textContent = '正在保存';
    try {
        const result = await EOS.post(path, { terms, publish, revision });
        if (result.revision) revision = result.revision;
        reload.hidden = !result.conflict;
        if (!result.ok) throw new Error(result.error || '未收到保存回执');
        status.textContent = publish ? '已启用。下次组字时加载新词表。' : '词表已保存';
    } catch (error) {
        status.textContent = error.message || '保存失败，保留了当前词表。';
    } finally {
        busy = false;
    }
}

toggle.addEventListener('click', () => {
    panel.hidden = !panel.hidden;
    toggle.setAttribute('aria-expanded', String(!panel.hidden));
    if (!panel.hidden && !loaded) load();
});
document.getElementById('project-ime-add').addEventListener('click', () => {
    if (loaded) addRow().focus();
});
sample.addEventListener('click', () => {
    if (!loaded || table.rows.length) return;
    for (const [pinyin, chinese, english] of examples) addRow({ pinyin, chinese, english, source: 'BESS 示例' });
});
document.getElementById('project-ime-save').addEventListener('click', () => save(false));
document.getElementById('project-ime-publish').addEventListener('click', () => save(true));
reload.addEventListener('click', async () => {
    if (await EOS_UI.confirm({ message: '重新加载会替换此处尚未保存的修改。', action: '重新加载' })) load();
});
if (new URLSearchParams(location.search).get('ime-terms') === '1') toggle.click();
