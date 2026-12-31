// 搜索/全部图片与使用历史共用的筛选条（项目/文件夹/模型/标记/时间/发起方/状态）
import { api } from '../api.js';
import { h, btn, chip } from '../ui.js';

export const TAG_OPTIONS = [
  ['good', '不错'],
  ['finalized', '定稿'],
  ['pending_owner', '待主人看'],
  ['seen', '已看'],
  ['returned', '已退回'],
  ['unclassified', '未归类'],
];

export const STATUS_OPTIONS = [
  ['', '全部状态'],
  ['succeeded', '成功'],
  ['failed', '失败'],
  ['uncertain', '不确定'],
  ['running', '生成中'],
];

export function parseTagList(value) {
  return String(value || '').split(',').map((s) => s.trim()).filter((s) => TAG_OPTIONS.some(([k]) => k === s));
}

export function toggleTag(currentTags, tag) {
  const set = new Set(currentTags);
  if (set.has(tag)) set.delete(tag); else set.add(tag);
  return TAG_OPTIONS.map(([k]) => k).filter((k) => set.has(k));
}

export async function loadFilterMeta() {
  const meta = { projects: [], models: [], initiators: ['主人'] };
  const results = await Promise.allSettled([
    api.get('/api/wb/projects'),
    api.get('/api/wb/models'),
    api.get('/api/wb/usage/summary'),
    api.get('/api/wb/settings'),
  ]);
  const projects = (results[0].status === 'fulfilled' && results[0].value && results[0].value.items) || [];
  const modelList = (results[1].status === 'fulfilled' && results[1].value && results[1].value.models) || [];
  const summary = (results[2].status === 'fulfilled' && results[2].value) || {};
  const settings = (results[3].status === 'fulfilled' && results[3].value) || {};

  const detailed = await Promise.all(projects.map(async (p) => {
    try {
      const d = await api.get(`/api/wb/projects/${p.id}`);
      return { id: p.id, name: p.name, folders: (d && d.folders) || [] };
    } catch {
      return { id: p.id, name: p.name, folders: [] };
    }
  }));
  meta.projects = detailed;

  const modelMap = new Map();
  for (const m of modelList) modelMap.set(m.key, m.display_name || m.key);
  for (const row of (summary.by_model || [])) {
    if (row && row.key && !modelMap.has(row.key)) modelMap.set(row.key, row.label || row.key);
  }
  const seenModelLabels = new Set();
  const dedupModels = [];
  for (const [key, label] of modelMap.entries()) {
    if (seenModelLabels.has(label)) continue;
    seenModelLabels.add(label);
    dedupModels.push({ key, label });
  }
  meta.models = dedupModels;

  const initSet = new Set(['主人']);
  for (const s of (settings.bot_suggestions || [])) if (s) initSet.add(s);
  for (const row of (summary.by_initiator || [])) if (row && row.label) initSet.add(row.label);
  meta.initiators = Array.from(initSet);
  return meta;
}

function selectField({ label, value, options, onChange, id, vertical = false }) {
  const sel = h('select', { class: 'select', id, 'aria-label': label, onchange: (e) => onChange(e.target.value) });
  for (const opt of options) {
    if (opt.group) {
      const og = h('optgroup', { label: opt.group });
      for (const sub of opt.items) {
        const o = h('option', { value: sub.value }, sub.label);
        if (String(value || '') === String(sub.value)) o.selected = true;
        og.append(o);
      }
      sel.append(og);
    } else {
      const o = h('option', { value: opt.value }, opt.label);
      if (String(value || '') === String(opt.value)) o.selected = true;
      sel.append(o);
    }
  }
  return h('div', { class: 'filter-field' },
    h('label', { class: 'filter-label', for: id }, label), sel);
}

function folderOptions(meta, projectId) {
  const opts = [{ value: '', label: '全部文件夹' }];
  if (projectId) {
    const proj = meta.projects.find((p) => String(p.id) === String(projectId));
    for (const f of (proj ? proj.folders : [])) opts.push({ value: String(f.id), label: f.name });
  } else {
    for (const p of meta.projects) {
      if (p.folders.length) {
        opts.push({ group: p.name, items: p.folders.map((f) => ({ value: String(f.id), label: f.name })) });
      }
    }
  }
  return opts;
}

function dateRangeFields({ query, onChange, idPrefix, vertical }) {
  const errorEl = h('div', { class: 'filter-error', role: 'alert', hidden: true });
  const fromInput = h('input', {
    class: 'input', type: 'date', value: query.from || '', 'aria-label': '开始日期', id: `${idPrefix}-from`,
  });
  const toInput = h('input', {
    class: 'input', type: 'date', value: query.to || '', 'aria-label': '结束日期', id: `${idPrefix}-to`,
  });
  function apply() {
    const from = fromInput.value || '';
    const to = toInput.value || '';
    if (from && to && from > to) {
      errorEl.hidden = false;
      errorEl.textContent = '开始日期不能晚于结束日期';
      return;
    }
    errorEl.hidden = true;
    errorEl.textContent = '';
    onChange({ from, to });
  }
  fromInput.addEventListener('change', apply);
  toInput.addEventListener('change', apply);
  const row = h('div', { class: 'filter-field' },
    h('span', { class: 'filter-label' }, '时间范围'),
    h('div', { class: 'filter-date-row' }, fromInput, h('span', { class: 'muted' }, '至'), toInput),
    errorEl,
  );
  return row;
}

export function renderSearchFilterControls({
  meta, query, onChange, includeSort = true, idPrefix = 'flt', vertical = false,
}) {
  const q = {
    project: query.project || '',
    folder: query.folder || '',
    model: query.model || '',
    by: query.by || '',
    from: query.from || '',
    to: query.to || '',
    sort: query.sort || '',
  };
  const tags = parseTagList(query.tag);
  const wrap = h('div', { class: vertical ? 'filter-sheet-fields' : 'filter-bar' });

  wrap.append(selectField({
    label: '项目', value: q.project, id: `${idPrefix}-project`,
    options: [{ value: '', label: '全部项目' }, ...meta.projects.map((p) => ({ value: String(p.id), label: p.name }))],
    onChange: (val) => {
      const patch = { project: val };
      if (val && q.folder) {
        const proj = meta.projects.find((p) => String(p.id) === String(val));
        if (!proj || !proj.folders.some((f) => String(f.id) === String(q.folder))) patch.folder = '';
      }
      onChange(patch);
    },
  }));
  wrap.append(selectField({
    label: '文件夹', value: q.folder, id: `${idPrefix}-folder`,
    options: folderOptions(meta, q.project),
    onChange: (val) => onChange({ folder: val }),
  }));
  wrap.append(selectField({
    label: '模型', value: q.model, id: `${idPrefix}-model`,
    options: [{ value: '', label: '全部模型' }, ...meta.models.map((m) => ({ value: m.key, label: m.label }))],
    onChange: (val) => onChange({ model: val }),
  }));
  wrap.append(selectField({
    label: '发起方', value: q.by, id: `${idPrefix}-by`,
    options: [{ value: '', label: '全部发起方' }, ...meta.initiators.map((n) => ({ value: n, label: n }))],
    onChange: (val) => onChange({ by: val }),
  }));

  const tagBox = h('div', { class: 'filter-field' },
    h('span', { class: 'filter-label' }, '标记（同时满足）'),
    h('div', { class: 'filter-chips', role: 'group', 'aria-label': '标记筛选' },
      TAG_OPTIONS.map(([key, label]) => h('button', {
        type: 'button', class: 'tag-toggle', 'aria-pressed': tags.includes(key) ? 'true' : 'false',
        onclick: () => onChange({ tag: toggleTag(tags, key).join(',') }),
      }, label))),
  );
  wrap.append(tagBox);

  wrap.append(dateRangeFields({ query: q, onChange: (patch) => onChange(patch), idPrefix, vertical }));

  if (includeSort) {
    wrap.append(selectField({
      label: '排序', value: q.sort || '', id: `${idPrefix}-sort`,
      options: [
        { value: '', label: query.q ? '相关度（默认）' : '最新生成（默认）' },
        { value: 'relevance', label: '相关度' },
        { value: 'created_desc', label: '最新生成' },
      ],
      onChange: (val) => onChange({ sort: val }),
    }));
  }

  const hasFilters = !!(query.q || q.project || q.folder || q.model || q.by || q.from || q.to || tags.length || q.sort);
  wrap.append(h('div', { class: 'filter-field', style: { justifyContent: 'flex-end' } },
    h('button', {
      type: 'button', class: 'link-btn', disabled: !hasFilters,
      style: { minHeight: '32px' },
      onclick: () => onChange({ q: '', project: '', folder: '', model: '', by: '', from: '', to: '', tag: '', sort: '' }),
    }, '清空筛选'),
  ));
  return wrap;
}

export function renderUsageFilterControls({ meta, query, onChange, idPrefix = 'uf' }) {
  const q = {
    project: query.project || '',
    folder: query.folder || '',
    model: query.model || '',
    by: query.by || '',
    from: query.from || '',
    to: query.to || '',
    status: query.status || '',
  };
  const wrap = h('div', { class: 'filter-bar' });
  wrap.append(selectField({
    label: '项目', value: q.project, id: `${idPrefix}-project`,
    options: [{ value: '', label: '全部项目' }, ...meta.projects.map((p) => ({ value: String(p.id), label: p.name }))],
    onChange: (val) => {
      const patch = { project: val };
      if (val && q.folder) {
        const proj = meta.projects.find((p) => String(p.id) === String(val));
        if (!proj || !proj.folders.some((f) => String(f.id) === String(q.folder))) patch.folder = '';
      }
      onChange(patch);
    },
  }));
  wrap.append(selectField({
    label: '文件夹', value: q.folder, id: `${idPrefix}-folder`,
    options: folderOptions(meta, q.project),
    onChange: (val) => onChange({ folder: val }),
  }));
  wrap.append(selectField({
    label: '模型', value: q.model, id: `${idPrefix}-model`,
    options: [{ value: '', label: '全部模型' }, ...meta.models.map((m) => ({ value: m.key, label: m.label }))],
    onChange: (val) => onChange({ model: val }),
  }));
  wrap.append(selectField({
    label: '发起方', value: q.by, id: `${idPrefix}-by`,
    options: [{ value: '', label: '全部发起方' }, ...meta.initiators.map((n) => ({ value: n, label: n }))],
    onChange: (val) => onChange({ by: val }),
  }));
  wrap.append(selectField({
    label: '状态', value: q.status, id: `${idPrefix}-status`,
    options: STATUS_OPTIONS.map(([value, label]) => ({ value, label })),
    onChange: (val) => onChange({ status: val }),
  }));
  wrap.append(dateRangeFields({ query: q, onChange: (patch) => onChange(patch), idPrefix, vertical: false }));
  const hasFilters = !!(q.project || q.folder || q.model || q.by || q.from || q.to || q.status);
  wrap.append(h('div', { class: 'filter-field', style: { justifyContent: 'flex-end' } },
    h('button', {
      type: 'button', class: 'link-btn', disabled: !hasFilters,
      style: { minHeight: '32px' },
      onclick: () => onChange({ project: '', folder: '', model: '', by: '', from: '', to: '', status: '' }),
    }, '清空筛选'),
  ));
  return wrap;
}
