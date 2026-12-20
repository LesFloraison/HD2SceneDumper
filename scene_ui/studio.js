'use strict';
// Give the native app window a temporary, non-secret title for discovery.
// A browser tab instead keeps the event stream open until the page closes.
function trackWindow() {
  const title = document.title;
  const marker = location.search === '?app' ? crypto.randomUUID().slice(-12) : '';
  if (marker) document.title = `${title} [${marker}]`;
  const channel = new EventSource('api/window' + (marker ? '/' + marker : ''));
  channel.onmessage = (event) => {
    document.title = title;
    if (event.data === 'attached') channel.close();
  };
  channel.onerror = () => {
    if (channel.readyState === EventSource.CLOSED) document.title = title;
  };
}
trackWindow();

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));
const e = (value) =>
  String(value ?? '—').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const n = (v) => (v == null ? '—' : Number(v).toLocaleString('en-US'));
const json = (obj) => JSON.stringify(obj, null, 2);
const paths = {
  layers: 'M2 7l10-5 10 5-10 5z M2 12l10 5 10-5 M2 17l10 5 10-5',
  box: 'M3 7l9-5 9 5v10l-9 5-9-5z M3 7l9 5 9-5 M12 12v10 M7.5 4.5l9 5',
  queue: 'M3 5h2m4 0h12M3 12h2m4 0h12M3 19h2m4 0h12',
  settings:
    'M9 3l.8-1h4.4l.8 3 2.3 1.3 2.8-.7 2.1 3.7L20 11.4v2l2.2 2.1-2.1 3.6-2.8-.7L15 19.7l-.8 2.3H9.8L9 19.7l-2.3-1.3-2.8.7-2.1-3.6L4 13.4v-2L1.8 9.3l2.1-3.7 2.8.7L9 5z M15.4 12a3.4 3.4 0 1 1-6.8 0 3.4 3.4 0 1 1 6.8 0',
  play: 'M6 3l15 9-15 9Z',
  down: 'M6 9l6 6 6-6',
  arrow: 'M4 12h16m-6-6 6 6-6 6',
  close: 'M5 5l14 14M5 19L19 5',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6',
  filter: 'M3 7h4m4 0h10M3 17h10m4 0h4M11 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0M17 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
  refresh: 'M20 5v6h-6m6-1a8 8 0 1 0-1 7',
  folder: 'M2 6a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2zM2 10h20',
  external: 'M14 3h7v7m0-7L10 14m0-9H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5',
  expand: 'M9 4H4v5m11-5h5v5M9 20H4v-5m11 5h5v-5',
  map: 'M2 5l7-3 6 3 7-3v17l-7 3-6-3-7 3zM9 2v17m6-14v17',
  check: 'M4 12l5 5L20 6',
  ok: 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M7 12l3 3 7-7',
  info: 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 11v5m0-9v.5',
  warn: 'M10.3 4a2 2 0 0 1 3.4 0l8.2 14a2 2 0 0 1-1.7 3H3.8a2 2 0 0 1-1.7-3zM12 9v5m0 3v.2',
  clock: 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 6v6l4 2',
  bin: 'M9 5H4v14h5m6-14h5v14h-5M10 16l4-8',
  verify: 'M12 2l9 4v6c0 5-5 9-9 10-4-1-9-5-9-10V6z M8 12l3 3 5-6',
  chart: 'M4 20h16M6 15V9m6 6V4m6 11v-3',
  target:
    'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 1v5m0 12v5M1 12h5m12 0h5M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  details: 'M4 3h16v18H4zM8 8h8M8 12h8M8 16h5',
  copy: 'M9 9h12v12H9zM5 15H3V3h12v2',
  download: 'M12 3v12m-5-5 5 5 5-5M3 16v5h18v-5',
  globe: 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M2 12h20M12 2C6 8 6 16 12 22 18 16 18 8 12 2',
  eye: 'M2 12q10-16 20 0-10 16-20 0zM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  r2: 'M6 3l6 4 6-4-2 5 5 3-3 7-6 4-6-4-3-7 5-3zM8 12l4 5 4-5',
  r3: 'M12 2l3 6 7 1-5 5 1 7-6-3-6 3 1-7-5-5 7-1z',
  r4: 'M2 12l10-9 10 9-10 9zM7 12l5-5 5 5-5 5z',
};
const icon = (k) =>
  `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[k] || paths.info}" ${k === 'play' ? 'fill="currentColor" stroke="none"' : ''}/></svg>`;
$$('[data-i]').forEach((el) => (el.outerHTML = icon(el.dataset.i)));
const act = (a, title, ico = '', cls = '', id = '', disabled = false) =>
  `<button type="button" class="${cls}" data-action="${a}" data-id="${e(id)}" ${disabled ? 'disabled' : ''}>${ico ? icon(ico) : ''}${e(title)}</button>`;
const iconBtn = (a, title, ico, id = '') =>
  `<button class="icon" aria-label="${e(title)}" title="${e(title)}" data-action="${a}" data-id="${e(id)}">${icon(ico)}</button>`;
const revealBtn = (kind, key, title = '打开文件夹') =>
  `<button class="icon" title="${title}" aria-label="${title}" data-action="reveal" data-kind="${kind}" data-id="${e(key)}">${icon('folder')}</button>`;
const tag = (label, style = '', i = '') => `<span class="tag ${style}">${i ? icon(i) : ''}${e(label)}</span>`;
const title = (txt, i) => `<div class="card-title">${icon(i)}${e(txt)}</div>`;
const notice = (msg, type = '') =>
  `<div class="notice ${type}">${icon(type === 'neutral' ? 'info' : 'warn')}<span>${e(msg)}</span></div>`;
const empty = (heading, desc = '', ico = 'layers', cta = '') =>
  `<div class="empty">${icon(ico)}<h3>${e(heading)}</h3><p>${e(desc)}</p>${cta}</div>`;
const kv = (rows) =>
  `<dl class="kv">${rows.map(([label, value, mono]) => `<dt>${e(label)}</dt><dd class="${mono ? 'mono' : ''}">${e(value)}</dd>`).join('')}</dl>`;
const metric = (label, value) => `<div class="metric"><span>${e(label)}</span><b>${n(value)}</b></div>`;
const codeBlock = (label, obj, open = false) =>
  `<details class="card" ${open ? 'open' : ''}><summary>${e(label)}</summary><pre>${e(json(obj))}</pre></details>`;
const opt = (id, label, sel) =>
  `<option value="${e(id)}" ${String(id) === String(sel) ? 'selected' : ''}>${e(label)}</option>`;
const races = { 2: '终结族', 3: '机器人', 4: '光能族' };
const raceLabel = (id) => (id ? `<span class="r${id}">${icon('r' + id)} ${e(races[id])}</span>` : '');
const statusLabels = {
  pending: '待导入',
  capturing: '采集中',
  queued: '排队中',
  decoding: '解码中',
  importing: 'UE 导入中',
  matching_reference: '同机位光照校准中',
  checking: '检查中',
  verifying: '回读中',
  failed: '失败',
  running: '运行中',
  different: '有差异',
  done: '已完成',
  cancelled: '已取消',
  interrupted: '已中断',
  prepared: '作业已准备',
  raw: '原始文件',
  verified_import: 'UE 已回读',
};
const statusTag = (s) =>
  tag(
    statusLabels[s] || s,
    ['done', 'verified_import'].includes(s)
      ? 'good'
      : ['failed', 'interrupted'].includes(s)
        ? 'fail'
        : ['running', 'queued', 'different'].includes(s)
          ? 'warn'
          : '',
    s === 'verified_import' ? 'ok' : '',
  );
const running = (t) => ['queued', 'running'].includes(t.status);
const idTime = (v) => v?.slice(0, 19) || '';
const S = {
  page: 'captures',
  tab: 'overview',
  list: [],
  selected: null,
  current: null,
  filter: { race: '', status: '', tests: false },
  config: { planets: [], missions: [], operations: [] },
  jobs: [],
  watch: { mode: 'idle' },
  task: null,
  jobTab: 'jobs',
  outputs: [],
  match: null,
  seq: 0,
};
const root = $('#detail'),
  popup = $('#popup'),
  dialog = $('#dialog');
async function api(route, data, signal) {
  const r = await fetch(
    'api/' + route,
    data === undefined
      ? { signal }
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Studio': '1' },
          body: JSON.stringify(data),
        },
  );
  if (!r.ok) {
    let x;
    try {
      x = await r.json();
    } catch {}
    throw new Error(x?.error || '工作台连接异常，请重新打开窗口');
  }
  return r.json();
}
function toast(msg, error = false) {
  const t = document.createElement('div');
  t.className = 'toast' + (error ? ' error' : '');
  t.textContent = msg;
  $('#notes').append(t);
  setTimeout(() => t.remove(), error ? 8000 : 3800);
}
function modal(heading, body, cls = '') {
  S.task = null;
  dialog.className = cls;
  dialog.innerHTML = `<div class="dialog-head row between"><h2>${e(heading)}</h2>${iconBtn('close', '关闭', 'close')}</div><div class="dialog-body stack">${body}</div>`;
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
}
function hideModal() {
  S.task = null;
  dialog.close();
}
dialog.addEventListener('close', () => (S.task = null));
dialog.addEventListener('click', (ev) => {
  if (ev.target === dialog) {
    const r = dialog.getBoundingClientRect();
    if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom)
      hideModal();
  }
});
function pop(button, html) {
  popup.innerHTML = html;
  popup.hidden = false;
  const r = button.getBoundingClientRect();
  popup.style.left =
    Math.max(10, Math.min(innerWidth - popup.offsetWidth - 10, r.right - popup.offsetWidth)) + 'px';
  popup.style.top = Math.min(innerHeight - popup.offsetHeight - 10, r.bottom + 7) + 'px';
}
document.addEventListener('pointerdown', (evt) => {
  if (!popup.contains(evt.target)) popup.hidden = true;
});
document.addEventListener('keydown', (evt) => {
  if (evt.key === 'Escape') popup.hidden = true;
});
const saveJSON = (name, obj) => {
  const link = document.createElement('a'),
    url = URL.createObjectURL(new Blob([json(obj) + '\n'], { type: 'application/json' }));
  link.href = url;
  link.download = name + '.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
};
const dl = (name, label = '导出 JSON') => act('export', label, 'download', 'small', name);
const copy = async (text) => {
  await navigator.clipboard.writeText(text);
  toast('已复制到剪贴板');
};
function img(key, kind = 'capture') {
  return `<img loading="lazy" src="terrain/${kind}/${e(key)}" alt="">`;
}
document.addEventListener(
  'error',
  (evt) => {
    const im = evt.target;
    if (im.tagName === 'IMG' && im.getAttribute('src')?.startsWith('terrain/'))
      im.outerHTML = `<span class="caption">无预览</span>`;
  },
  true,
);
function mapFrame(c, full = false) {
  if (!c.terrain) return empty('暂无地形预览', '等待采集完成或检查地形数据。', 'map');
  return `<div class="map-frame">${img(c.id)}
 <span class="map-badge row">${icon('map')} 地形预览</span>
 <div class="compass">N<svg viewBox="0 0 20 24" style="stroke:none"><path d="M10 0L1 23L10 17L19 23Z" fill="#eaf2ed"/><path d="M10 0V17L19 23Z" fill="#91aba9"/></svg></div>
 <div class="scale" data-extent="${e(c.extent)}">100 m<span></span></div>
 ${full ? '' : `<button class="icon map-expand" data-action="expand" title="放大地形图" aria-label="放大地形图">${icon('expand')}</button>`}
 </div>`;
}
function scale() {
  for (const el of $$('[data-extent]')) {
    const p = el.parentElement,
      m = Number(el.dataset.extent);
    el.hidden = !m;
    if (m) el.style.width = (Math.min(p.clientWidth, p.clientHeight) * 100) / m + 'px';
  }
}
window.addEventListener('resize', scale);
function captureTitle(c) {
  return c.planet || (c.test_only ? '测试记录' : c.source_available ? '未知星球' : '未识别对局');
}
function drawList() {
  const q = $('#find').value.trim().toLowerCase(),
    f = S.filter;
  const list = S.list.filter(
    (c) =>
      (f.tests || !c.test_only) &&
      (!f.race || c.race == f.race) &&
      (!f.status ||
        (f.status === 'warn'
          ? c.issues.length || c.source_error
          : f.status === 'verified'
            ? c.verified
            : !c.verified)) &&
      [
        c.id,
        c.planet,
        c.planet_alias,
        c.mission,
        c.mission_alias,
        c.mission_id,
        c.planet_settings,
        c.mission_seed,
        c.operation_seed,
        c.biome,
        c.biome_label,
        races[c.race],
        c.timestamp,
      ]
        .join(' ')
        .toLowerCase()
        .includes(q),
  );
  $('#filter').classList.toggle('selected', Boolean(f.race || f.tests || f.status));
  $('#captureCount').textContent = list.length;
  let day = '';
  $('#captureList').innerHTML =
    list
      .map((c) => {
        const date = c.timestamp.slice(0, 10);
        let group = '';
        if (day !== date) {
          day = date;
          group = `<div class="group-label">${day.replaceAll('-', ' / ')}</div>`;
        }
        return (
          group +
          `<button class="capture ${S.selected === c.id ? 'selected' : ''}" data-action="select" data-id="${c.id}">
  <span class="thumb">${c.terrain ? img(c.id) : icon('map')}</span>
  <span class="grow"><span class="row between gap8"><h3 class="ellipsis">${e(captureTitle(c))}</h3><time>${c.timestamp.slice(11, 19)}</time></span>
  <span class="subtitle ellipsis">${e(c.mission || c.biome_label || statusLabels[c.status] || '无任务信息')}</span>
  <span class="row gap8 mini">${raceLabel(c.race)}${c.difficulty ? `<span class="diff">D${c.difficulty}</span>` : ''}
  <span class="grow"></span>${!c.verified ? e(statusLabels[c.status] || '未导入') : ''}
  <span class="dot ${c.verified && c.map_exists ? 'green' : c.status === 'failed' ? 'bad' : 'amber'}" title="${c.verified && c.map_exists ? '已回读' : '未就绪'}"></span></span>
  </span></button>`
        );
      })
      .join('') ||
    empty('没有匹配的记录', S.list.length ? '请调整筛选条件。' : '启动离线游戏，落地后按 F9。', 'search');
}
$('#find').oninput = drawList;
let libraryBusy = false;
async function refresh(force = false) {
  if (libraryBusy) return;
  libraryBusy = true;
  try {
    const list = await api('captures'),
      old = S.list.find((x) => x.id === S.selected);
    const changed = JSON.stringify(list) !== JSON.stringify(S.list);
    S.list = list;
    const chosen = list.find((c) => c.id === S.selected) || list.find((c) => !c.test_only);
    if (changed || force) drawList();
    if (!chosen) {
      S.current = null;
      S.selected = null;
      ++S.seq;
      root.innerHTML = empty('等待第一局采集', '点击右上角的启动离线游戏，进入任务并落地后按 F9。', 'map');
      return;
    }
    if (force || !S.current || JSON.stringify(chosen) !== JSON.stringify(old))
      await selectCapture(chosen.id, false);
  } finally {
    libraryBusy = false;
  }
}
async function selectCapture(id, reset = true) {
  const seq = ++S.seq;
  S.selected = id;
  drawList();
  if (reset) {
    S.tab = 'overview';
    root.scrollTop = 0;
  }
  if (S.current?.id !== id) {
    S.current = null;
    S.match = null;
    root.innerHTML = empty('正在读取本局数据…', '', 'map');
  }
  const c = await api('capture/' + id);
  if (seq !== S.seq) return;
  S.current = c;
  S.match = null;
  S.matchId = null;
  S.reportIndex = 0;
  drawDetail();
  if (S.tab === 'result') await loadMatches();
}
async function loadMatches(signal) {
  const id = S.selected;
  const match = await api('matches/' + id, undefined, signal);
  if (id !== S.selected) return;
  S.match = match;
  if (S.tab === 'result') drawDetail();
}
function tabs(choices, selected, action) {
  return `<div class="tabs">${choices.map(([key, txt, ico]) => act(action, txt, ico, key === selected ? 'selected' : '', key)).join('')}</div>`;
}
function drawDetail() {
  const c = S.current;
  if (!c) return;
  const s = c.source_report;
  root.innerHTML = `<div class="detail-wrap"><div class="page-top">
 <div><div class="row gap12 wrap"><h1>${e(captureTitle(c))}</h1>${c.verified && !c.map_exists ? tag('地图缺失', 'warn') : statusTag(c.status)}</div>
 <div class="hero-info"><span>${icon('clock')} ${idTime(c.timestamp)}</span><i class="sep"></i><span>${icon('globe')} ${e(c.biome_label || c.biome || '群系未知')}</span></div></div>
 <div class="row gap8">${revealBtn('capture', c.id, '打开本局目录')}
 ${act('open', '在 UE 中打开', 'external', '', c.id, c.test_only || (!c.map_exists && c.verified))}
 ${act('verify', '生成并验证', 'verify', 'gold', c.id, !S.config.planets.length || !s || !c.terrain || c.density_tier == null || c.test_only)}</div></div>
 ${tabs(
   [
     ['overview', '地图概览', 'map'],
     ['source', '源头数据', 'bin'],
     ['result', '验证结果', 'chart'],
   ],
   S.tab,
   'tab',
 )}
 ${S.tab === 'source' ? sourcePanel(c) : S.tab === 'result' ? resultsPanel(c) : overview(c)}</div>`;
  scale();
}
function overview(c) {
  const lighting = c.report_summary?.rendering;
  return `<div class="overview"><div class="stack">${mapFrame(c)}
 <div class="panel stats">${metric('关卡地块', c.levels)}${metric('UE 实例', c.imported_instances)}${metric('程序化植被', c.procedural)}</div>
 </div><div class="stack">
 <div class="card">${title('对局信息', 'details')}
 ${kv([
   ['任务', c.mission],
   ['敌人阵营', races[c.race]],
   ['难度', c.difficulty ? 'D' + c.difficulty : null],
   ['地图类型', c.region_label],
   ['植被密度', c.density_tier == null ? '—' : c.density_tier + ' 档'],
   ['静态树木', n(c.static_trees), 1],
 ])}
 <div class="line"></div>
 ${kv([
   ['行动种子', c.operation_seed, 1],
   ['任务种子', c.mission_seed, 1],
 ])}
 <div class="row between" style="margin-top:16px">${tag(c.source_available ? 'F3FB 已提取' : '无开局输入', c.source_available ? 'good' : 'warn', c.source_available ? 'check' : 'warn')}${act('tab', '查看源头数据', 'arrow', 'link', 'source')}</div></div>
 ${lighting ? `<div class="card">${title('F9 环境还原', 'globe')}
 ${kv([
   ['夜间权重', Math.round(lighting.night * 100) + '%'],
   ['云层图案', lighting.clouds === 'captured_weather_maps' ? '现场天气贴图' :
     lighting.clouds === 'computed_weather_maps' ? '独立生成天气贴图' : lighting.clouds ? 'UE 内置' : '未使用'],
   ['估算局部灯', lighting.point == null ? '—' : lighting.point + ' 点光 · ' + lighting.spot + ' 聚光'],
   ['调色', lighting.grade === 'time_of_day' ? '按现场时段混合' : '基础调色'],
   ['同机位校准', ({ applied: '已应用', already_close: '无需调整', no_improvement: '保留原参数',
      disabled: '已关闭', restored: '已回退', no_reference: '无参考图' })[lighting.reference] || '未应用'],
 ])}</div>` : ''}
 ${
   c.objective_names?.length
     ? `<div class="card"><div class="card-title">${icon('target')}任务目标 <span class="count">${c.objective_names.length}</span></div>
 <ol class="objectives">${c.objective_names.map((name, i) => `<li><span class="ord">${String(i + 1).padStart(2, '0')}</span><i class="diamond"></i>${e(name || c.source_report.fields.objective_ids[i])}</li>`).join('')}</ol></div>`
     : ''
 }
 ${[c.source_error, ...c.issues]
   .filter(Boolean)
   .map((x) => notice(x))
   .join('')}
 </div></div>`;
}
function seedBox(seed, which) {
  return `<div class="stack gap8"><div class="fieldbar"><h3>开局串 F3FB</h3>${act('copyseed', '复制', 'copy', 'small ghost', which)}</div><div class="code">${e(seed)}</div></div>`;
}
function sourcePanel(c) {
  const s = c.source_report;
  if (!s)
    return (
      empty(
        '没有可用的开局日志',
        c.source_error || '保留原始采集目录名称，检查会话及日志文件。',
        'bin',
        revealBtn('capture', c.id),
      ) + codeBlock('采集元数据', c.capture_header)
    );
  const f = s.fields,
    op = s.operation || {},
    src = s.source || {},
    loc = { session: 'HellForge 会话', session_archive: '会话存档', userdata_timed: '控制台日志时间匹配' };
  const changes = Object.entries(c.recipe_differences || {});
  return `<div class="stack"><div class="card stack">${seedBox(s.seed, 'capture')}
 <div class="fieldbar"><span class="caption">${e(loc[src.origin] || src.origin)} · ${c.source_cached ? '本地缓存' : '本次提取'}</span>
 <div class="row wrap gap8">${dl('source', '导出源头数据')}${act('reuse', '带入独立生成', 'arrow', 'small gold')}</div></div></div>
 ${c.issues.map((x) => notice(x)).join('')}
 ${changes.length ? `<div class="card scrollable-table"><table><thead><tr><th>差异字段</th><th>日志原值</th><th>七项配方推导</th></tr></thead><tbody>${changes.map(([k, v]) => `<tr><td>${e(k)}</td><td>${e(JSON.stringify(v.logged))}</td><td>${e(JSON.stringify(v.derived))}</td></tr>`).join('')}</tbody></table></div>` : ''}
 <div class="two"><div class="card">${title('行动参数', 'filter')}
 ${kv([
   ['行动配置 ID', op.operationSettingsId, 1],
   ['行动种子', op.seed, 1],
   ['任务序号（从 0 开始）', s.mission?.missionIndex],
   ['星球设置 ID', f.planet_settings, 1],
   ['领土分支', f.flag_c5],
   ['难度', f.difficulty],
   ['效果 ID', f.effect_ids.join(', ') || '无', 1],
 ])}
 ${s.recipe ? `<div class="line"></div><div class="fieldbar">${dl('recipe', '导出配方')}${act('editrecipe', '编辑参数', 'arrow', 'link')}</div>` : ''}</div>
 <div class="card">${title('实际任务', 'target')}${kv([
   ['任务 ID', f.mission_id, 1],
   ['任务种子', f.mission_seed, 1],
   ['任务种类', c.kind_label],
   ['阵营', races[f.race]],
   ['子阵营', f.subfaction],
   ['任务标签', f.mission_tags.join(', '), 1],
   ['地域', c.region, 1],
   ['构建版本', c.build, 1],
 ])}</div></div>
 <div class="card">${title('输入来源', 'bin')}${kv([
   ['采集目录', c.id, 1],
   ['会话', src.session, 1],
   ['创建行动', src.operation_create, 1],
   ['开始任务', src.mission_start, 1],
   ['日志', src.log && src.log + '  #' + src.line, 1],
 ])}</div>
 ${codeBlock('原始字段、目标顺序与交叉检查', s)}${codeBlock('UE 导入摘要', c.report_summary)}</div>`;
}
function comparison(result) {
  const r = result,
    t = r.terrain;
  const row = (name, item) =>
    `<tr><td>${name}</td><td class="num">${n(item.reference)}</td><td class="num">${n(item.generated)}</td><td class="num ${item.exact ? 'green' : ''}">${n(item.exact_matches)}</td></tr>`;
  return `<div class="card stack">
 <div class="fieldbar"><h3>同局对照</h3>${tag(r.exact ? '所比记录一致' : '检测到差异', r.exact ? 'good' : 'warn', r.exact ? 'check' : 'info')}</div>
 <div class="row gap8 wrap">${tag(r.ordered ? '有序关卡一致' : '有序关卡有差异', r.ordered ? 'good' : 'warn')}${tag(r.ue_exact ? 'UE 作业一致' : 'UE 作业有差异', r.ue_exact ? 'good' : 'warn')}</div>
 <div class="panel stats">${metric('高度差异像素', t.height?.different)}${metric('分区差异像素', t.zone?.different)}${metric('材质差异像素', t.material?.different)}</div>
 <div class="scrollable-table"><table><thead><tr><th>比较项</th><th class="num">F9 采集</th><th class="num">独立生成</th><th class="num">精确匹配</th></tr></thead>
 <tbody>${row('关卡地块', r.stamps)}${row('程序化植被', r.procedural)}${row('静态树木', r.static_trees)}${row('关卡物件', r.level_units)}${row('全部物件根变换', r.units)}${row('UE 实例', r.instances)}</tbody></table></div>
 <p class="caption">F9 记录的是落地后状态。地表变化、动态物件和预览光照都可能带来差异。回读验证不衡量完整画面。</p></div>`;
}
function resultsPanel(c) {
  if (!c.source_available) return empty('无法匹配同局', c.source_error, 'warn');
  if (!S.match) return empty('正在核对本地记录…', '', 'refresh');
  const matches = S.match.outputs.filter((o) => o.verified);
  const matchId =
    matches.find((o) => o.id === S.matchId)?.id ??
    matches.find((o) => o.id === S.match.reports[0]?.output_id)?.id ??
    matches[0]?.id;
  const reports = S.match.reports.filter((r) => !matchId || r.output_id === matchId);
  const report = reports[S.reportIndex] || reports[0];
  return `<div class="stack">
 ${
   matches.length
     ? `<div class="card stack"><div class="fieldbar"><h3>已有独立地图</h3>${tag('F3FB 与密度相同', 'good', 'check')}</div>
 <select id="matchOut" aria-label="选择已有地图">${matches.map((o) => opt(o.id, o.created + '  ·  ' + o.label + '  ·  ' + n(o.instances) + ' 实例', matchId)).join('')}</select>
 <div class="row wrap gap8">${act('compare', '重新对比', 'verify')}${act('viewpair', '对比并渲染同机位', 'eye')}${act('openmatched', '打开独立地图', 'external')}</div></div>`
     : ''
 }
 ${
   report
     ? `<div class="row gap8"><h3>验证报告</h3><select class="grow" id="reportSelect" aria-label="选择验证报告">${reports.map((rep, i) => opt(i, rep.created + '   ·   ' + rep.key, S.reportIndex)).join('')}</select>${iconBtn('downloadReport', '导出验证报告', 'download', report.key)}${revealBtn('report', report.key, '打开报告目录')}</div>${comparison(report.result)}${report.key.match(/^\d{8}-/) ? act('job', '查看任务与输出', 'arrow', 'link', report.key) : ''}`
     : empty(
         '尚无验证报告',
         matches.length
           ? '选择上方的独立地图，点击重新对比。'
           : '点击“生成并验证”可使用本局原始输入独立生成地图并对照。',
         'chart',
       )
 }
 </div>`;
}

const F = { mode: 'recipe', kind: 'operation', plan: null, version: 0, timer: 0, allowed: null };
const preset = {
  planet_settings: 572242261,
  operation_seed: 1343994926,
  difficulty: 8,
  mission_index: 2,
  flag_c5: 0,
  effect_ids: [],
  operation_settings_id: 2807074392,
};
function fillOptions() {
  const planets = S.config.planets,
    sel = $('#planet'),
    old = sel.value;
  const text = $('#planetSearch').value.toLowerCase().trim(),
    biome = $('#biome').value;
  const rows = planets.filter(
    (p) =>
      (!biome || p.biome === biome) &&
      [p.name, p.alias, p.biome_label, p.biome, p.id].join(' ').toLowerCase().includes(text),
  );
  sel.innerHTML =
    rows.map((p) => opt(p.id, p.name + ' · ' + (p.biome_label || p.biome) + '  ·  ' + p.id, old)).join('') ||
    opt('', '未找到星球');
}
function setupGen() {
  const planets = S.config.planets;
  if (!planets.length) {
    $('#generate').innerHTML = empty(
      '尚未安装独立生成所需的配置',
      '请关闭工作台，运行 Setup.cmd 并选择完整安装。仅采集模式下可继续查看 F9 记录和打开 UE 地图。',
      'box',
      act('settings', '检查环境', 'settings'),
    );
    return;
  }
  const biomes = [...new Map(planets.map((p) => [p.biome, p.biome_label || p.biome])).entries()].sort(
    (a, b) => a[1].localeCompare(b[1], 'zh'),
  );
  $('#generate').innerHTML = `<div class="content">
 <div class="page-top"><div><h1>独立生成</h1><p class="muted" style="margin-top:5px">从开局输入与本机静态资源生成初始地图</p></div>
 <div class="row gap8">${act('preset', '载入示例', 'refresh')}${act('fromcurrent', '使用当前采集', 'layers')}</div></div>
 <div class="form-layout">
 <div class="stack">
 <section class="card stack">
 <div class="seg">${act('mode', '参数配置', '', 'selected', 'recipe')}${act('mode', 'F3FB / JSON', '', '', 'seed')}${act('mode', '后端请求', '', '', 'requests')}</div>
 <div id="recipeForm" class="stack">
 <div class="two"><label class="field">群系筛选<select id="biome">${opt('', '全部群系')}${biomes.map(([v, t]) => opt(v, t)).join('')}</select></label>
 <label class="field">搜索星球<input id="planetSearch" type="search" placeholder="中文名、英文名或设置 ID"></label></div>
 <label class="field">星球<select id="planet"></select></label>
 <div class="two">
 <label class="field">敌人阵营<select id="race">${Object.entries(races)
   .map(([k, v]) => opt(k, v, '3'))
   .join('')}</select></label>
 <label class="field">难度<select id="difficulty">${Array.from({ length: 11 }, (_, i) => opt(i + 1, 'D' + (i + 1) + (i === 10 ? ' · 实验' : ''), 8)).join('')}</select></label>
 <label class="field">领土分支 · flag_c5<select id="branch">${opt(0, '0 · 默认分支')}${opt(1, '1 · 另一分支')}</select></label>
 <label class="field">任务序号 · 从 0 开始<select id="missionIndex"></select></label>
 </div>
 <div class="seg">${act('kind', '按行动抽取', '', 'selected', 'operation')}${act('kind', '指定任务', '', '', 'mission')}</div>
 <label class="field"><span id="choiceTitle">行动配置</span><select id="choice"></select></label>
 <div class="two"><label class="field">行动种子<div class="row gap8"><input id="operationSeed" type="number" min="-2147483648" max="4294967295">${iconBtn('random', '随机行动种子', 'refresh')}</div></label>
 <label class="field">生效效果 ID（按顺序）<input id="effects" placeholder="多个 ID 用逗号分隔"></label></div>
 <p class="caption">群系由星球决定。候选按静态配置筛选，实际战役还可能有其他限制。</p>
 </div>
 <div id="seedForm" class="stack" hidden>
 <label class="field">粘贴 F3FB、完整源头 JSON 或七项参数<textarea id="seedText" rows="8" spellcheck="false" placeholder="f3fb…"></textarea></label>
 <label class="field">从文件读取<input type="file" id="seedFile" accept=".json,.txt"></label>
 <p class="caption">完整记录含原始开局串时会校验 fields 与开局串。需要改参数时，请使用参数配置。</p>
 </div>
 <div id="requestsForm" class="stack" hidden>
 <label class="field">创建行动 · Operation_Create.json<input type="file" id="createFile" accept=".json"></label>
 <label class="field">开始任务 · Operation_Mission_Start.json<input type="file" id="startFile" accept=".json"></label>
 <label class="field">战争快照 JSON（可选）<input type="file" id="warFile" accept=".json"></label>
 <label class="field">生效效果 ID（可选）<input id="requestEffects" placeholder="留空自动判断，无效果可填 []"></label>
 <p class="caption">使用普通单人行动的两份请求。默认读取本机离线后端的冻结战争数据。请求内容仅在本机内存中解析。</p>
 </div></section>
 <section class="card stack"><h3>生成选项</h3>
 <div class="two"><label class="field">植被密度<select id="density">${[0, 1, 2, 3].map((i) => opt(i, i + ' 档', 2)).join('')}</select></label>
 <label class="field">积分概率（%）<input id="credits" type="number" min="0" max="100" value="30"></label></div>
 <label class="row"><input id="structured" type="checkbox">启用超大城市与工厂（实验）</label>
 <label class="row"><input id="intermediates" type="checkbox">保留布局与中间高度图</label>
 <details><summary>天空和时钟上下文（可选）</summary>
 <label class="field">context.json<input id="contextFile" type="file" accept=".json"></label>
 <textarea id="contextText" rows="4" placeholder="留空时使用预览日照，可粘贴上下文 JSON"></textarea></details>
 </section></div>
 <div class="stack"><div class="card stack"><div class="fieldbar"><h3>开局预览</h3>${act('replan', '重新推导', 'refresh', 'small ghost')}</div>
 <div id="related" class="stack"></div><div id="plan" class="stack"></div>
 <label class="field">输出内容<select id="outputMode">${opt('ue', '生成场景并导入 UE、保存及回读')}${opt('raw', '仅生成原始场景文件')}${opt('prepare', '生成原始场景和 UE 导入作业')}</select></label>
 <button id="submitGen" class="wide gold" data-action="gen" disabled>${icon('box')}开始生成</button>
 <p class="caption">每次都会新建输出目录。生成完成后可在任务中心打开地图、检查输入或查看日志。</p>
 </div></div>
 </div></div>`;
  $('#generate').addEventListener('input', onFormInput);
  $('#generate').addEventListener('change', onFormFile);
  loadRecipe(preset);
}
function setMode(mode) {
  F.mode = mode;
  for (const el of $$('[data-action=mode]')) el.classList.toggle('selected', el.dataset.id === mode);
  for (const v of ['recipe', 'seed', 'requests']) $('#' + v + 'Form').hidden = v !== mode;
}
function setKind(kind) {
  F.kind = kind;
  for (const el of $$('[data-action=kind]')) el.classList.toggle('selected', el.dataset.id === kind);
  $('#choiceTitle').textContent = kind === 'operation' ? '行动配置' : '任务配置';
}
function indexes(value) {
  const count = F.kind === 'operation' ? S.config.mission_counts[Number($('#difficulty').value) - 1] || 3 : 3;
  const i = value ?? Number($('#missionIndex').value);
  $('#missionIndex').innerHTML = Array.from({ length: count }, (_, k) =>
    opt(k, k + ' · 第 ' + (k + 1) + ' 个任务', Math.min(count - 1, i)),
  ).join('');
}
function loadRecipe(r, race) {
  setMode('recipe');
  setKind(r.mission_id != null ? 'mission' : 'operation');
  $('#planetSearch').value = '';
  $('#biome').value = '';
  fillOptions();
  $('#planet').value = r.planet_settings;
  $('#difficulty').value = r.difficulty;
  $('#branch').value = r.flag_c5;
  $('#operationSeed').value = r.operation_seed;
  $('#effects').value = (r.effect_ids || []).join(', ');
  const key = r.mission_id ?? r.operation_settings_id;
  $('#race').value = race || S.config[F.kind + 's'].find((x) => x.id === key)?.race || 3;
  indexes(r.mission_index);
  schedulePlan(true, key);
}
async function onFormFile(ev) {
  const el = ev.target;
  if (el.type !== 'file') return;
  const file = el.files[0];
  if (['seedFile', 'contextFile'].includes(el.id)) {
    const target = el.id === 'seedFile' ? '#seedText' : '#contextText';
    if (file && file.size > 8 * 1024 * 1024) {
      toast('文件太大，请选择开局 JSON', true);
      el.value = '';
      return;
    }
    $(target).value = file ? (await file.text()).trim() : '';
    if (el.id === 'seedFile') seedOptions();
  }
  schedulePlan(false);
}
function seedOptions() {
  $('#related').innerHTML = '';
  let obj;
  try {
    obj = JSON.parse($('#seedText').value);
  } catch {
    return;
  }
  if (!obj?.seed) return;
  const labels = [];
  if ([0, 1, 2, 3].includes(obj.density_tier)) {
    $('#density').value = obj.density_tier;
    labels.push('植被密度 ' + obj.density_tier + ' 档');
  }
  if (Number.isInteger(obj.forge_credits_chance)) {
    $('#credits').value = obj.forge_credits_chance;
    labels.push('积分概率 ' + obj.forge_credits_chance + '%');
  }
  if (obj.context) {
    $('#contextText').value = json(obj.context);
    $('#contextFile').value = '';
    labels.push('天空和时钟上下文');
  }
  if (labels.length)
    $('#related').innerHTML = notice(
      '已从 JSON 载入' + labels.join('、') + '。可在生成选项中修改。',
      'neutral',
    );
}
function onFormInput(ev) {
  const id = ev.target.id;
  if (ev.target.type === 'file') return;
  if (id === 'seedText') {
    $('#seedFile').value = '';
    seedOptions();
  }
  if (id === 'contextText') $('#contextFile').value = '';
  if (['planetSearch', 'biome'].includes(id)) fillOptions();
  if (id === 'difficulty') indexes();
  if (['density', 'credits', 'outputMode', 'intermediates', 'structured'].includes(id)) {
    genButton();
    return;
  }
  schedulePlan(['race', 'difficulty', 'planet', 'branch', 'effects', 'biome', 'planetSearch'].includes(id));
}
function effectList(s) {
  if (!s.trim() || s.trim() === '[]') return [];
  const items = s.trim().split(/[,\s，]+/);
  if (items.some((t) => !/^(0x[a-f0-9]+|[0-9]+)$/i.test(t)))
    throw new Error('请填写有效的十进制或 0x 十六进制效果 ID');
  return items.map(Number);
}
function numeric(sel) {
  if (!$(sel).value) throw new Error('请先填好生成参数');
  const val = Number($(sel).value);
  if (!Number.isInteger(val)) throw new Error('请输入整数');
  return val;
}
async function choices(key, version) {
  const filter = {
    planet: numeric('#planet'),
    branch: numeric('#branch'),
    difficulty: numeric('#difficulty'),
    race: numeric('#race'),
    effects: effectList($('#effects').value),
  };
  const a = await api('eligible', filter);
  if (version !== F.version) return;
  const k = F.kind + 's',
    sel = $('#choice'),
    old = key ?? Number(sel.value);
  const allowed = new Set(a[k]);
  const options = S.config[k].filter((v) => allowed.has(v.id));
  sel.innerHTML =
    options
      .map((v) => opt(v.id, v.name + (v.kind_label ? ' · ' + v.kind_label : '') + '  ·  ' + v.id, old))
      .join('') || opt('', '没有可用配置');
  if (key != null && !allowed.has(key)) {
    sel.value = '';
    throw new Error('原配置未通过当前静态筛选，请选择其他配置或使用 F3FB。');
  }
  if (!options.length) throw new Error('没有符合条件的配置。请更换星球、难度或阵营。');
}
async function fileJSON(id, optional = false) {
  const file = $(id).files[0];
  if (!file) {
    if (optional) return null;
    throw new Error('请选择创建行动和开始任务的两份请求文件');
  }
  if (file.size > 8 * 1024 * 1024) throw new Error('文件太大');
  return JSON.parse(await file.text());
}
async function formValue() {
  let input;
  if (F.mode === 'recipe') {
    input = {
      operation_seed: numeric('#operationSeed'),
      difficulty: numeric('#difficulty'),
      planet_settings: numeric('#planet'),
      mission_index: numeric('#missionIndex'),
      flag_c5: numeric('#branch'),
      effect_ids: effectList($('#effects').value),
    };
    input[F.kind === 'mission' ? 'mission_id' : 'operation_settings_id'] = numeric('#choice');
  } else if (F.mode === 'seed') {
    const s = $('#seedText').value.trim();
    if (!s) throw new Error('请粘贴开局串或选择文件');
    input = /^[{"]/.test(s) ? JSON.parse(s) : s;
  } else {
    const fx = $('#requestEffects').value;
    input = {
      create: await fileJSON('#createFile'),
      start: await fileJSON('#startFile'),
      war: await fileJSON('#warFile', true),
      effects: fx.trim() ? effectList(fx) : null,
    };
  }
  const text = $('#contextText').value.trim();
  return { mode: F.mode, input, context: text ? JSON.parse(text) : null };
}
function genButton() {
  const need = F.plan?.map_type === 2 && !$('#structured').checked;
  $('#submitGen').disabled = !F.plan || need;
  $('#submitGen').innerHTML =
    icon('box') +
    (need ? '请启用城市与工厂实验模式' : $('#outputMode').value === 'ue' ? '生成并导入 UE' : '开始生成');
}
function schedulePlan(filter, key) {
  clearTimeout(F.timer);
  const ver = ++F.version;
  F.plan = null;
  F.filter = filter || F.filter;
  F.key = key;
  $('#plan').innerHTML = '<p class="muted">正在推导开局输入…</p>';
  genButton();
  F.timer = setTimeout(async () => {
    try {
      if (F.mode === 'recipe' && F.filter) {
        await choices(F.key, ver);
        if (ver !== F.version) return;
        F.filter = false;
      }
      const value = await formValue();
      const plan = await api('plan', value);
      if (ver !== F.version) return;
      F.plan = plan;
      $('#plan').innerHTML = `<div>
   <div class="row gap8 wrap"><h2>${e(plan.planet)}</h2>${tag('D' + plan.fields.difficulty)}</div>
   <p class="muted" style="margin-top:5px">${e(plan.mission)}</p></div>
   ${kv([
     ['群系', plan.biome_label],
     ['敌人阵营', plan.race_name],
     ['地图类型', plan.region_label],
     ['地域', plan.region, 1],
     ['任务种子', plan.fields.mission_seed, 1],
     ['目标数量', plan.fields.objective_ids.length],
   ])}
   ${plan.map_type === 2 ? notice('城市和工厂需要在生成选项中启用实验模式。') : ''}
   ${plan.fields.difficulty === 11 ? notice('难度 11 为实验选项，样本与补给配额暂用第 10 档。') : ''}
   ${seedBox(plan.seed, 'plan')}
   <div class="row wrap gap8">${dl('plan', '导出开局输入')}${plan.recipe ? dl('planrecipe', '导出参数') : ''}</div>`;
    } catch (ex) {
      if (ver === F.version) $('#plan').innerHTML = notice(ex.message, 'neutral');
    } finally {
      if (ver === F.version) genButton();
    }
  }, 180);
}
function reuse(c, recipe = false) {
  if (!S.config.planets.length) return page('generate');
  const s = c?.source_report;
  if (!s) {
    toast('请先在采集记录里选择有源头数据的对局', true);
    return;
  }
  $('#density').value = c.density_tier ?? 2;
  $('#structured').checked = false;
  $('#contextText').value = '';
  $('#contextFile').value = '';
  $('#related').innerHTML =
    notice(
      '来自 ' +
        captureTitle(c) +
        ' · ' +
        idTime(c.timestamp) +
        '。' +
        (recipe ? '已载入七项配方，请核对复算值。' : '使用本局实际 F3FB。'),
      'neutral',
    ) + (c.issues || []).map((x) => notice(x)).join('');
  page('generate');
  $('#generate').scrollTop = 0;
  if (recipe) {
    loadRecipe(s.recipe, c.race);
  } else {
    setMode('seed');
    $('#seedText').value = s.seed;
    $('#seedFile').value = '';
    schedulePlan(false);
  }
}
async function submitGeneration() {
  if (!F.plan) return;
  const plan = F.plan;
  const data = await formValue();
  if (F.plan !== plan) return;
  Object.assign(data, {
    action: 'generate',
    density: numeric('#density'),
    credits: numeric('#credits'),
    output: $('#outputMode').value,
    structured: $('#structured').checked,
    intermediates: $('#intermediates').checked,
    expected_seed: plan.seed,
  });
  await startJob(data);
}

async function page(key) {
  S.page = key;
  for (const el of $$('main')) el.hidden = el.id !== key;
  for (const b of $$('nav button')) b.classList.toggle('selected', b.dataset.id === key);
  if (key === 'tasks') {
    drawJobs();
    if (S.jobTab === 'outputs') await loadOutputs();
  }
  if (key === 'captures') scale();
}
async function loadOutputs(signal) {
  S.outputs = await api('outputs', undefined, signal);
  drawJobs();
}
function drawJobs() {
  const selected = S.jobTab === 'jobs',
    items = selected ? S.jobs : S.outputs;
  const pos = $('#joblist')?.scrollTop || 0;
  $('#tasks').innerHTML =
    `<div class="content"><div class="page-top"><h1>任务中心</h1><div class="row gap8">${revealBtn('runs', '', '打开任务目录')}${act('page', '独立生成', 'box', 'gold', 'generate')}</div></div>
 <div class="job-nav">${tabs(
   [
     ['jobs', '运行任务', 'queue'],
     ['outputs', '生成历史', 'layers'],
   ],
   S.jobTab,
   'jobtab',
 )}
 ${selected ? '' : `<label class="search">${icon('search')}<input type="search" id="findOutput" placeholder="搜索星球、任务或输出名称" autocomplete="off" value="${e(S.outputQuery || '')}"></label>`}</div>
 <div class="panel" id="joblist">${
   items.length
     ? items
         .map((t) =>
           selected
             ? `<button class="task-row" data-action="job" data-id="${t.id}"><span class="thumb">${icon(t.action === 'generate' ? 'box' : t.action === 'verify' ? 'verify' : 'queue')}</span>
 <span class="grow"><h4>${e(t.name)} ${t.planet ? ' · ' + e(t.planet) : ''}</h4><span class="caption ellipsis">${e(statusLabels[t.progress] || t.stage)}</span></span><span class="timestamp caption">${e(t.started)}</span>${statusTag(t.status)}${icon('arrow')}</button>`
             : `<button class="task-row" data-action="output" data-id="${t.id}"><span class="thumb">${img(t.id, 'output')}</span>
 <span class="grow"><h4 class="ellipsis">${e(t.planet || t.label)} · ${e(t.mission || t.mission_id)}</h4><span class="caption ellipsis">${e(t.label)} · D${e(t.difficulty)} · ${e(races[t.race])}</span></span><span class="num">${n(t.levels)} 地块</span>
 <span class="timestamp caption">${t.created}</span>${statusTag(t.status)}${icon('arrow')}</button>`,
         )
         .join('')
     : empty(
         selected ? '暂无任务' : '暂无独立生成结果',
         selected ? '从采集记录中发起验证，或使用参数生成新地图。' : '生成结果会保存在本机。',
         'queue',
       )
 }</div></div>`;
  if (!selected) {
    const filter = $('#findOutput');
    const applyFilter = () => {
      S.outputQuery = filter.value;
      const term = S.outputQuery.trim().toLowerCase();
      let count = 0;
      $$('#joblist .task-row').forEach((row, i) => {
        const item = items[i];
        row.hidden = ![item.planet_alias, item.mission_alias, item.label, item.seed, row.textContent]
          .join(' ')
          .toLowerCase()
          .includes(term);
        if (!row.hidden) count++;
      });
      $('#joblist .no-results')?.remove();
      if (items.length && !count)
        $('#joblist').insertAdjacentHTML(
          'beforeend',
          '<div class="no-results">' + empty('没有匹配的生成记录', '请调整搜索内容。', 'search') + '</div>',
        );
    };
    filter.oninput = applyFilter;
    applyFilter();
  }
  $('#joblist').scrollTop = pos;
}
function outputModal(id) {
  const o = S.outputs.find((x) => x.id === id);
  modal(
    '独立生成记录',
    `<div class="two"><div class="thumb" style="width:100%;height:auto;aspect-ratio:1">${img(id, 'output')}</div>
 <div class="stack"><h2>${e(o.planet)}</h2>${kv([
   ['任务', o.mission],
   ['难度', o.difficulty],
   ['敌人阵营', races[o.race]],
   ['地块', n(o.levels)],
   ['密度', o.density],
   ['积分概率', o.credits == null ? null : o.credits + '%'],
   ['UE 实例', n(o.instances)],
   ['生成时间', o.created],
   ['输出', o.label],
 ])}</div></div>
 ${seedBox(o.seed, id)}
 <div class="actions">${revealBtn('output', id)}${act('loadoutput', '复用输入', 'arrow', '', id)}${act('openout', '在 UE 中打开', 'external', 'gold', id, !o.verified)}</div>`,
    'large',
  );
}
async function showJob(key, refreshing = false, signal) {
  if (!refreshing) {
    modal('任务详情', empty('正在读取任务…'), 'large');
    S.task = key;
  }
  const t = await api('task/' + key, undefined, signal);
  if (!dialog.open || S.task !== key) return;
  const active = running(t),
    wasLog = $('#joblog')?.open;
  const scroll = dialog.scrollTop;
  const outReady = t.manifest?.seed,
    hasUE = t.import_info?.verified;
  const log = `<details id="joblog" ${wasLog || (!refreshing && (active || t.status === 'failed')) ? 'open' : ''}><summary>运行日志</summary><pre>${e((t.log || '等待输出…') + (t.import_log ? '\n' + t.import_log : ''))}</pre></details>`;
  $('.dialog-body').innerHTML =
    `<div class="fieldbar"><h2>${e(t.name)} ${e(t.planet || '')}</h2>${statusTag(t.status)}</div>
 <div class="row wrap between gap8"><span class="${t.status === 'failed' ? 'bad' : 'muted'} break">${e(statusLabels[t.progress] || t.stage)}</span><span class="caption">${e(t.started)}</span></div>
 ${active ? '<div class="strip"></div>' : ''}
 <div class="row wrap gap8">${revealBtn('task', key, '打开任务目录')}
 ${t.capture ? act('showcapture', '查看本局', 'layers', 'small', t.capture) + act('open', '打开 F9 地图', 'external', 'small', t.capture) : ''}
 ${outReady ? revealBtn('output', t.output_id, '打开生成目录') : ''}
 ${hasUE ? act('openout', '打开独立地图', 'external', '', t.output_id) : ''}
 ${t.status === 'queued' ? act('cancel', '取消排队', 'close', '', key) : ''}
 ${t.input?.seed ? dl('task', '导出输入') : ''}
 ${t.result ? act('downloadReport', '导出验证报告', 'download', 'small', key) : ''}</div>
 ${t.result ? comparison(t.result) : ''}
 ${t.preview ? `<div class="two preview-images">${['reference', 'generated'].map((v, i) => `<div><h4>${i ? '独立生成' : 'F9 采集'}</h4><a href="preview/${v}/${key}" target="_blank" rel="noopener"><img src="preview/${v}/${key}" alt="同机位预览"></a></div>`).join('')}</div>` : ''}
 ${
   outReady && !t.result && !active
     ? `<div class="card task-map"><div class="thumb">${img(t.output_id, 'output')}</div><div class="stack gap8"><h3>${e(t.input?.mission || t.planet || '独立场景')}</h3><span class="caption">D${e(t.manifest.fields?.difficulty)} · ${e(races[t.manifest.fields?.race])} · 密度 ${e(t.manifest.density_tier)} 档</span>
 <span class="caption">任务种子 <span class="mono">${e(t.manifest.fields?.mission_seed)}</span></span>
 ${act('taskoutput', '查看地图与参数', 'arrow', 'link', t.output_id)}</div></div>`
     : ''
 }
 ${
   outReady
     ? `<div class="panel stats">${metric('关卡地块', t.manifest.levels)}${metric('程序化植被', t.manifest.procedural)}${metric('静态树木', t.manifest.static_trees)}</div>
 ${t.manifest.missing_model_instances || t.manifest.missing_species_instances ? notice('部分原始模型或植被缺失，详见生成清单。') : ''}
 ${codeBlock('独立生成清单', t.manifest)}`
     : ''
 }
 ${log}`;
  dialog.scrollTop = scroll;
  const pre = $('#joblog pre');
  pre.scrollTop = pre.scrollHeight;
  S.taskData = t;
}
function watcher(state) {
  S.watch = state;
  const texts = {
    idle: '未监听',
    watch: '监听中',
    offline: '离线游戏监听中',
    draining: '正在停止',
    starting: '启动中',
    unknown: '状态未知',
  };
  $('#watch').innerHTML =
    `<span class="dot ${['watch', 'offline'].includes(state.mode) ? 'green' : 'amber'}"></span>${texts[state.mode] || '未监听'}${icon('down')}`;
}
let pollController = null;
let pollStarted = 0;
function resumePoll() {
  // A single wake-up can dispatch visibilitychange, pageshow and focus together.
  if (document.hidden || Date.now() - pollStarted < 1000) return;
  if (pollController) pollController.abort('resume');
  else poll();
}
async function poll() {
  if (pollController) return;
  pollStarted = Date.now();
  const controller = new AbortController();
  pollController = controller;
  const { signal } = controller;
  const timeout = setTimeout(() => controller.abort(), 15000);
  try {
    const state = await api('status', undefined, signal);
    watcher(state.watcher);
    const last = S.jobs;
    $('#alert').hidden = !state.error;
    $('#alert').textContent = state.error;
    const finished = state.tasks.filter(
      (task) => !running(task) && last.some((t) => t.id === task.id && running(t)),
    );
    for (const task of finished) {
      if (task.capture === S.selected) {
        S.match = null;
        S.matchId = task.output_id;
        S.reportIndex = 0;
        if (S.tab === 'result') await loadMatches(signal);
      }
    }
    if (finished.length && S.page === 'tasks' && S.jobTab === 'outputs') await loadOutputs(signal);
    if (
      S.task &&
      dialog.open &&
      (last.some((t) => t.id === S.task && running(t)) || state.tasks.some((t) => t.id === S.task && running(t)))
    )
      await showJob(S.task, true, signal);
    // An interrupted detail read must still be retried on the next poll.
    S.jobs = state.tasks;
    $('#activeCount').textContent = S.jobs.filter(running).length || '';
    if (!dialog.open) {
      for (const task of finished) toast(task.name + ' · ' + task.stage, task.status === 'failed');
    }
    if (S.page === 'tasks' && S.jobTab === 'jobs' && JSON.stringify(S.jobs) !== JSON.stringify(last))
      drawJobs();
  } catch (ex) {
    if (signal.reason === 'resume') return;
    $('#alert').hidden = false;
    $('#alert').textContent = signal.aborted ? '本地服务响应超时，正在重试…' : '本地连接暂时不可用 · ' + ex.message;
  } finally {
    clearTimeout(timeout);
    pollController = null;
    if (signal.reason === 'resume') poll();
  }
}
async function startJob(data) {
  const task = await api('jobs', data);
  hideModal();
  await poll();
  if (['generate', 'verify', 'compare', 'preview'].includes(data.action)) {
    S.jobTab = 'jobs';
    await page('tasks');
    await showJob(task.id);
  } else toast(task.name + ' · 请在任务中心查看状态');
}
async function settings() {
  const d = await api('diagnostics');
  const checkRow = (item) => {
    const failed = item.missing.length > 0;
    const optional = failed && ['static', 'gpu'].includes(item.key);
    const status = optional
      ? tag('独立生成未就绪', 'warn', 'info')
      : failed
        ? tag('待修复', 'fail', 'warn')
        : item.warning
          ? tag('待确认', 'warn', 'warn')
          : tag('就绪', 'good', 'check');
    const issues = [...item.missing, item.warning, item.hint].filter(Boolean).join(' · ');
    return `<div class="break"><div class="fieldbar"><h4>${e(item.name)}</h4>${status}</div>
      <p class="caption mono break">${e(item.path)}</p>
      ${item.detail ? `<p class="caption break">${e(item.detail)}</p>` : ''}
      ${failed || item.warning ? notice(issues, failed && !optional ? 'danger' : '') : ''}
    </div>`;
  };
  modal(
    '环境与日志',
    `<div class="fieldbar"><span class="muted">HD2 25480438 · Unreal Engine 5.6.1</span>${tag('可用 ' + d.free_gb + ' GB')}</div>
 <p class="caption break">${e(d.root)}</p>
 <p class="caption break">在项目目录运行 <code>.\\Install.ps1 -CheckOnly</code> 检查部署，运行 <code>python -B studio_bundle.py check</code> 完整校验静态文件。</p>
 ${d.error ? notice(d.error) : ''}
 ${d.checks.map(checkRow).join('')}
 <div class="fieldbar"><span>本机监听日志</span><div class="row gap8">${revealBtn('captures', '', '打开采集目录')}${revealBtn('config', '', '打开配置目录')}</div></div><pre>${e(d.log || '暂无日志')}</pre>`,
    'large',
  );
}
function verifyDialog() {
  const c = S.current,
    city = c.map_type === 2;
  modal(
    '生成并验证',
    `<div class="stack gap8"><h2>${e(c.planet)} · D${e(c.difficulty)}</h2>
 <div class="muted">${e(c.mission)} · ${idTime(c.timestamp)}</div></div>
 ${kv([
   ['使用输入', '日志原始 F3FB'],
   ['任务种子', c.mission_seed, 1],
   ['植被密度', c.density_tier + ' 档'],
   ['对照基准', '本局 F9 采集'],
 ])}
 ${c.issues.map((x) => notice(x)).join('')}
 ${city ? '<label class="row"><input type="checkbox" id="allowCity">允许城市或工厂实验模式</label>' : ''}
 <label class="field">积分概率（%）<input type="number" id="verifyCredits" min="0" max="100" value="30"></label>
 <label class="row"><input type="checkbox" id="keepMaps">保留中间高度图与布局</label>
 <p class="caption">将等待 F9 导入完成，再新建一张独立 UE 地图并对比数据。不会启动 HD2 或覆盖原地图。建议先退出游戏。</p>
 <div class="actions">${act('close', '取消')}${act('confirmVerify', '开始生成并验证', 'verify', 'gold', c.id)}</div>`,
  );
}
function exportValue(which) {
  const c = S.current;
  const dict = {
    source: c?.source_report ? { ...c.source_report, density_tier: c.density_tier } : null,
    recipe: c?.source_report?.recipe,
    plan: F.plan,
    planrecipe: F.plan?.recipe,
    task: S.taskData?.input && {
      ...S.taskData.input,
      density_tier: S.taskData.options.density ?? S.taskData.manifest?.density_tier,
      forge_credits_chance: S.taskData.options.credits ?? S.taskData.manifest?.forge_credits_chance,
    },
  };
  const obj = dict[which];
  if (obj)
    saveJSON(
      which +
        '-' +
        (which === 'source' || which === 'recipe' ? c.id : obj.fields?.mission_seed || Date.now()),
      obj,
    );
}
async function dispatch(b) {
  const a = b.dataset.action,
    id = b.dataset.id;
  if (!['watchmenu', 'filters'].includes(a)) popup.hidden = true;
  switch (a) {
    case 'page':
      return page(id);
    case 'refresh':
      await refresh(true);
      toast('已刷新采集记录');
      break;
    case 'settings':
      return settings();
    case 'select':
      return selectCapture(id);
    case 'tab':
      S.tab = id;
      S.reportIndex = 0;
      drawDetail();
      if (id === 'result') await loadMatches();
      break;
    case 'filters':
      pop(
        b,
        `<label class="field">敌人阵营<select id="raceFilter">${opt('', '全部阵营')}${Object.entries(races)
          .map(([k, v]) => opt(k, v, S.filter.race))
          .join('')}</select></label>
  <label class="field">采集状态<select id="statusFilter">${[
    ['', '全部状态'],
    ['verified', '已回读'],
    ['pending', '未回读'],
    ['warn', '有提示'],
  ]
    .map(([k, v]) => opt(k, v, S.filter.status))
    .join('')}</select></label>
  <label class="row" style="margin:14px 9px"><input type="checkbox" id="testFilter" ${S.filter.tests ? 'checked' : ''}>显示测试记录</label>${act('reset', '重置筛选', 'refresh', 'ghost')}`,
      );
      break;
    case 'reset':
      S.filter = { race: '', status: '', tests: false };
      $('#find').value = '';
      drawList();
      break;
    case 'watchmenu':
      pop(
        b,
        `<div class="caption">F9 自动导入 ${S.watch.pid ? ' · PID ' + S.watch.pid : ''}</div>
  ${act('watch', '启动独立监听', 'play', '', null, S.watch.mode !== 'idle')}
  ${act('stop', '停止独立监听', 'close', '', null, S.watch.mode !== 'watch')}
  ${act('settings', '环境与日志', 'settings')}`,
      );
      break;
    case 'watch':
    case 'stop':
    case 'latest':
      return startJob({ action: a });
    case 'play':
      modal(
        '启动离线游戏',
        `<p>将通过 HellForge 启动离线 HD2，并启动或复用本机监听器。落地后按 F9 采集，等待游戏提示保存完成。</p><div class="actions">${act('close', '取消')}${act('playconfirmed', '启动', 'play', 'gold')}</div>`,
      );
      break;
    case 'playconfirmed':
      return startJob({ action: 'play' });
    case 'open':
      return startJob({ action: 'open', capture: id });
    case 'openout':
      return startJob({ action: 'open', output_id: id });
    case 'openmatched':
      return startJob({ action: 'open', output_id: $('#matchOut').value });
    case 'verify':
      return verifyDialog();
    case 'confirmVerify':
      return startJob({
        action: 'verify',
        capture: id,
        structured: !!$('#allowCity')?.checked,
        credits: numeric('#verifyCredits'),
        intermediates: $('#keepMaps').checked,
      });
    case 'compare':
    case 'viewpair':
      return startJob({
        action: a === 'compare' ? 'compare' : 'preview',
        capture: S.selected,
        output_id: $('#matchOut').value,
      });
    case 'reveal':
      return api('reveal', { kind: b.dataset.kind, key: id, capture: S.selected });
    case 'expand':
      modal(captureTitle(S.current) + ' · 地形预览', mapFrame(S.current, true), 'full');
      scale();
      break;
    case 'close':
      hideModal();
      break;
    case 'copyseed':
      return copy(
        id === 'plan'
          ? F.plan.seed
          : id === 'capture'
            ? S.current.source_report.seed
            : S.outputs.find((o) => o.id === id).seed,
      );
    case 'export':
      return exportValue(id);
    case 'downloadReport': {
      const capture = dialog.open ? S.taskData.capture : S.selected;
      return saveJSON('verification-' + id, await api('report', { capture, key: id }));
    }
    case 'reuse':
    case 'fromcurrent':
      return reuse(S.current);
    case 'editrecipe':
      return reuse(S.current, true);
    case 'preset':
      $('#generate').scrollTop = 0;
      $('#related').innerHTML = '';
      $('#structured').checked = false;
      $('#credits').value = 30;
      $('#density').value = 2;
      $('#contextText').value = '';
      $('#contextFile').value = '';
      loadRecipe(preset);
      break;
    case 'mode':
      $('#related').innerHTML = '';
      setMode(id);
      schedulePlan(id === 'recipe');
      break;
    case 'kind':
      setKind(id);
      indexes();
      schedulePlan(true);
      break;
    case 'random':
      $('#operationSeed').value = crypto.getRandomValues(new Uint32Array(1))[0];
      schedulePlan(false);
      break;
    case 'replan':
      schedulePlan(F.mode === 'recipe');
      break;
    case 'gen':
      return submitGeneration();
    case 'jobtab':
      S.jobTab = id;
      if (id === 'outputs') await loadOutputs();
      else drawJobs();
      break;
    case 'job':
      return showJob(id);
    case 'cancel':
      await api('cancel', { id });
      await poll();
      return showJob(id);
    case 'output':
      return outputModal(id);
    case 'taskoutput': {
      S.outputs = await api('outputs');
      if (!S.outputs.some((o) => o.id === id)) throw new Error('找不到该生成结果');
      return outputModal(id);
    }
    case 'showcapture': {
      const job = S.taskData;
      hideModal();
      await page('captures');
      await selectCapture(id);
      if (job?.result) {
        S.tab = 'result';
        S.matchId = job.output_id;
        await loadMatches();
      }
      $('#captureList button.selected')?.scrollIntoView({ block: 'nearest' });
      break;
    }
    case 'loadoutput': {
      const o = S.outputs.find((t) => t.id === id);
      hideModal();
      await page('generate');
      if (!S.config.planets.length) break;
      $('#generate').scrollTop = 0;
      setMode('seed');
      $('#seedText').value = o.seed;
      $('#seedFile').value = '';
      $('#density').value = o.density ?? 2;
      $('#credits').value = o.credits ?? 30;
      $('#structured').checked = false;
      $('#contextText').value = o.context ? json(o.context) : '';
      $('#contextFile').value = '';
      $('#related').innerHTML = '';
      schedulePlan(false);
      break;
    }
  }
}
document.addEventListener('click', async (ev) => {
  const b = ev.target.closest('button[data-action]');
  if (!b || b.disabled || b.dataset.busy) return;
  b.dataset.busy = 'yes';
  try {
    await dispatch(b);
  } catch (ex) {
    if (dialog.open) {
      dialog.querySelector('.danger')?.remove();
      $('.dialog-body').prepend(
        document.createRange().createContextualFragment(notice(ex.message, 'danger')),
      );
    } else toast(ex.message, true);
  } finally {
    delete b.dataset.busy;
  }
});
document.addEventListener('change', (ev) => {
  if (popup.contains(ev.target) && $('#raceFilter')) {
    S.filter = {
      race: $('#raceFilter').value,
      status: $('#statusFilter').value,
      tests: $('#testFilter').checked,
    };
    drawList();
  }
  if (ev.target.id === 'matchOut') {
    S.matchId = ev.target.value;
    S.reportIndex = 0;
    drawDetail();
  }
  if (ev.target.id === 'reportSelect') {
    S.reportIndex = Number(ev.target.value);
    drawDetail();
  }
});
async function boot() {
  root.innerHTML = empty('正在读取本机记录…', '', 'layers');
  await poll();
  S.config = await api('config');
  setupGen();
  await refresh(true);
  document.addEventListener('visibilitychange', resumePoll);
  window.addEventListener('pageshow', resumePoll);
  window.addEventListener('focus', resumePoll);
  setInterval(poll, 3400);
  setInterval(() => {
    if (S.page === 'captures' && !dialog.open) refresh().catch((ex) => toast(ex.message, true));
  }, 7500);
}
boot().catch(
  (ex) => (root.innerHTML = empty('加载失败', ex.message, 'warn', act('refresh', '重试', 'refresh'))),
);
