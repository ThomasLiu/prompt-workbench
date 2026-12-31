// 生成面板：模型多选 + 每模型张数（1–4，最多 4 模型）、版本下拉、合计与预估（仅展示）
import { api, errorMessage } from '../api.js';
import {
  h, btn, chip, toast, openModal, fmtYuan, makeClientToken, link, appendChildren,
} from '../ui.js';
import { navigate } from '../router.js';
import { renderPickCard } from './image-card.js';

export function modelCapabilities(model) {
  const caps = (model && model.capabilities) || {};
  const tags = Array.isArray(model && model.capability_tags) ? model.capability_tags : [];
  const modes = Array.isArray(caps.modes) ? caps.modes : [];
  return {
    t2i: modes.includes('t2i') || tags.includes('t2i'),
    edit: modes.includes('edit') || tags.includes('edit'),
    refs: !!caps.supports_refs || tags.includes('refs') || tags.includes('ref') || tags.includes('reference'),
  };
}

export function capabilityChips(model) {
  const caps = modelCapabilities(model);
  const out = [];
  if (caps.t2i) out.push(chip('生图', 'neutral'));
  if (caps.edit) out.push(chip('改图', 'neutral'));
  if (caps.refs) out.push(chip('参考图', 'neutral'));
  return out;
}

export function modelMaxN(model) {
  if (!model) return 4;
  const candidates = [4, model.max_n_effective, model.capabilities && model.capabilities.max_n]
    .map((v) => Number(v)).filter((v) => Number.isFinite(v) && v >= 1);
  return Math.min(...candidates);
}

export function modelPriceText(model) {
  if (!model) return '无单价记录';
  if (model.unit_price_cents === null || model.unit_price_cents === undefined) return '无单价记录';
  return `${fmtYuan(model.unit_price_cents)}/张`;
}

export function createModelPicker({ models = [], initialSelection, maxModels = 4, onChange, disabled = false }) {
  const sel = new Map();
  const modelByKey = new Map();
  for (const m of models) modelByKey.set(m.key, m);
  if (initialSelection instanceof Map) {
    for (const [key, value] of initialSelection) {
      if (modelByKey.has(key)) sel.set(key, { value: String(value), lastValid: Number(value) || 1 });
    }
  } else if (Array.isArray(initialSelection)) {
    for (const item of initialSelection) {
      if (item && modelByKey.has(item.model_key)) {
        sel.set(item.model_key, { value: String(item.n ?? 1), lastValid: Number(item.n) || 1 });
      }
    }
  }
  const el = h('div', { class: 'model-list' });

  function parseN(key) {
    const model = modelByKey.get(key);
    const maxN = modelMaxN(model);
    const entry = sel.get(key);
    if (!entry) return { valid: true, n: 0, maxN };
    const raw = String(entry.value).trim();
    const n = Number(raw);
    const valid = /^\d+$/.test(raw) && Number.isInteger(n) && n >= 1 && n <= maxN;
    return { valid, n: valid ? n : entry.lastValid, maxN };
  }

  function setValue(key, value) {
    const entry = sel.get(key);
    if (!entry) return;
    entry.value = String(value);
  }

  function normalizeOnBlur(key) {
    const entry = sel.get(key);
    if (!entry) return;
    const res = parseN(key);
    if (res.valid) {
      entry.lastValid = res.n;
      entry.value = String(res.n);
    } else {
      entry.value = String(entry.lastValid);
    }
    renderRows();
    notify();
  }

  function notify() {
    if (onChange) onChange();
  }

  function toggle(key) {
    if (disabled) return;
    if (sel.has(key)) {
      sel.delete(key);
    } else {
      if (sel.size >= maxModels) return;
      sel.set(key, { value: '1', lastValid: 1 });
    }
    renderRows();
    notify();
  }

  function step(key, delta) {
    const res = parseN(key);
    const next = Math.max(1, Math.min(res.maxN, res.n + delta));
    setValue(key, next);
    const entry = sel.get(key);
    entry.lastValid = next;
    renderRows();
    notify();
  }

  function rowErrorText(key) {
    const res = parseN(key);
    return res.valid ? '' : '每个模型 1–4 张';
  }

  function renderRows() {
    while (el.firstChild) el.removeChild(el.firstChild);
    for (const model of models) {
      const selected = sel.has(model.key);
      const atLimit = !selected && sel.size >= maxModels;
      const rowDisabled = disabled || atLimit;
      const name = model.display_name || model.key;
      const maxN = modelMaxN(model);
      const entry = sel.get(model.key);
      const res = parseN(model.key);
      const row = h('div', {
        class: `model-row${selected ? ' selected' : ''}${rowDisabled ? ' disabled' : ''}`,
        dataset: { modelKey: model.key },
        onclick: (e) => {
          if (e.target.closest('.stepper') || e.target.closest('input') || e.target.closest('button')) return;
          if (rowDisabled) return;
          toggle(model.key);
        },
      });
      const checkbox = h('input', {
        class: 'checkbox', type: 'checkbox', checked: selected, disabled: rowDisabled,
        'aria-label': `选择模型：${name}`,
        onchange: () => toggle(model.key),
        onclick: (e) => e.stopPropagation(),
      });
      row.append(checkbox, h('div', { class: 'model-row-main' },
        h('span', { class: 'model-name' }, name),
        ...capabilityChips(model),
        h('span', { class: 'model-price' }, modelPriceText(model)),
      ));
      if (selected) {
        const input = h('input', {
          class: 'stepper-input', type: 'text', inputmode: 'numeric', value: entry ? entry.value : '1',
          'aria-label': `张数：${name}`, 'aria-invalid': res.valid ? 'false' : 'true',
          onclick: (e) => e.stopPropagation(),
          oninput: (e) => {
            setValue(model.key, e.target.value);
            const r = parseN(model.key);
            e.target.setAttribute('aria-invalid', r.valid ? 'false' : 'true');
            const errEl = row.querySelector('.model-row-error');
            if (errEl) {
              errEl.textContent = rowErrorText(model.key);
              errEl.hidden = r.valid;
            }
            notify();
          },
          onblur: () => { setTimeout(() => normalizeOnBlur(model.key), 0); },
          onkeydown: (e) => { if (e.key === 'Enter') e.target.blur(); },
        });
        row.append(h('div', { class: 'stepper' },
          btn('', {
            kind: 'secondary', iconName: 'minus', size: 'sm', className: 'stepper-btn',
            title: '减少张数', ariaLabel: `减少张数：${name}`,
            onClick: (e) => { e.stopPropagation(); step(model.key, -1); },
          }),
          input,
          btn('', {
            kind: 'secondary', iconName: 'plus', size: 'sm', className: 'stepper-btn',
            title: '增加张数', ariaLabel: `增加张数：${name}`,
            onClick: (e) => { e.stopPropagation(); step(model.key, 1); },
          }),
        ));
      }
      const err = h('div', { class: 'model-row-error', role: 'alert', hidden: res.valid });
      if (!res.valid) err.textContent = '每个模型 1–4 张';
      row.append(err);
      el.appendChild(row);
    }
    if (sel.size >= maxModels) {
      el.appendChild(h('div', { class: 'gen-limit-hint' }, `已选 ${maxModels} 个模型（单次最多 ${maxModels} 个）`));
    }
  }

  function summary() {
    const items = [];
    const errors = new Map();
    let invalid = false;
    let totalCount = 0;
    let pricedCents = 0;
    const unpricedModels = [];
    for (const [key, entry] of sel) {
      const r = parseN(key);
      const model = modelByKey.get(key);
      if (!r.valid) {
        invalid = true;
        errors.set(key, '每个模型 1–4 张');
        continue;
      }
      items.push({ model_key: key, n: r.n });
      totalCount += r.n;
      if (model && model.unit_price_cents !== null && model.unit_price_cents !== undefined) {
        pricedCents += model.unit_price_cents * r.n;
      } else {
        unpricedModels.push(model ? (model.display_name || key) : key);
      }
    }
    return {
      items, invalid, errors, totalCount, pricedCents, unpricedModels,
      allUnpriced: items.length > 0 && unpricedModels.length === items.length,
      count: items.length + (invalid ? errors.size : 0),
      selectedCount: sel.size,
    };
  }

  renderRows();
  return {
    el,
    summary,
    validate() {
      const s = summary();
      return s.invalid ? '每个模型 1–4 张' : '';
    },
    getSelectionKeys() { return Array.from(sel.keys()); },
    destroy() { el.remove(); },
  };
}

export function renderGenerationPanel({
  folderId, data, versions = [], currentVersion = null, defaultSelection = null,
  hasPriorGroups = false, successfulImagesCount = 0, onSubmitted, onOpenBasedOnPicker, ctx,
}) {
  const models = Array.isArray(data && data.models) ? data.models : [];
  const limits = (data && data.limits) || { max_models: 4, max_n_per_model: 4 };
  const maxModels = Number(limits.max_models) || 4;
  const curVersion = currentVersion || (data && data.current_version) || null;
  const versionList = (versions && versions.length) ? versions : ((data && Array.isArray(data.versions)) ? data.versions : []);
  const defaults = defaultSelection || (data && data.default_selection) || { items: [], source: 'none' };

  const root = h('section', { class: 'rail-card gen-panel', 'aria-label': '生成面板' });
  let collapsed = window.innerWidth < 1180;
  root.classList.toggle('collapsed', collapsed);

  const headTitle = `生成${curVersion ? ` · 当前 ${curVersion.label || `v${curVersion.version_no}`}` : ''}`;
  const head = h('div', { class: 'gen-head' });
  const collapseBtn = btn(collapsed ? '展开' : '收起', {
    kind: 'ghost', size: 'sm', className: 'gen-collapse-btn',
    onClick: () => { collapsed = !collapsed; root.classList.toggle('collapsed', collapsed); collapseBtn.textContent = collapsed ? '展开' : '收起'; },
  });
  appendChildren(head, [
    h('span', { class: 'gen-title' }, '生成'),
    curVersion ? h('span', { class: 'gen-head-note' }, '使用敲定版本提示词') : null,
    collapseBtn,
  ]);
  const body = h('div', { class: 'gen-body' });
  root.append(head, body);

  function updateHeadSummary() {
    head.querySelector('.gen-title').textContent = '生成';
    const existing = head.querySelector('.gen-head-note');
    const text = curVersion ? `使用敲定版本提示词` : '尚未敲定提示词';
    if (existing) existing.textContent = text;
    else head.insertBefore(h('span', { class: 'gen-head-note' }, text), collapseBtn);
  }

  // 无敲定版本
  if (!curVersion) {
    const reason = '请先和 bot 对话并敲定提示词';
    body.append(
      h('div', { class: 'gen-section-label' }, '提示词版本：尚未敲定'),
      h('div', { class: 'banner banner-warn' },
        h('div', { class: 'banner-body' },
          h('div', { style: { fontWeight: '600' } }, reason),
          h('div', { class: 'small' }, '有草稿后，在对话里点「敲定」即可开始生成。'),
        ),
      ),
      h('div', { class: 'gen-actions' },
        btn('生成', { kind: 'primary', block: true, disabled: true }),
        h('div', { class: 'gen-reason' }, reason),
      ),
      h('div', { class: 'gen-note' }, '每个模型 1–4 张；单次最多选 4 个模型。每次生成记为文件夹的「第 N 轮」并记入使用历史。'),
    );
    return root;
  }

  if (!models.length) {
    body.append(h('div', { class: 'gen-empty' },
      h('div', {}, '还没有已启用的模型'),
      link('/config/providers', '到 系统配置 → 服务商与模型 添加并启用模型'),
    ));
    return root;
  }

  // 版本选择
  let selectedVersionId = curVersion.id;
  const versionOptions = [...versionList];
  if (!versionOptions.some((v) => v.id === curVersion.id)) versionOptions.unshift(curVersion);
  versionOptions.sort((a, b) => (Number(b.version_no) || 0) - (Number(a.version_no) || 0));
  const versionSelect = h('select', { class: 'select', 'aria-label': '提示词版本' });
  for (const v of versionOptions) {
    const isCurrent = v.id === curVersion.id;
    const opt = h('option', { value: String(v.id) }, `${v.label || `v${v.version_no}`}${isCurrent ? '（当前）' : ''}`);
    if (isCurrent) opt.selected = true;
    versionSelect.append(opt);
  }
  const versionHint = h('div', { class: 'gen-version-hint', hidden: true });
  function updateVersionHint() {
    const v = versionOptions.find((x) => x.id === Number(selectedVersionId));
    const isCurrent = Number(selectedVersionId) === curVersion.id;
    versionHint.hidden = isCurrent;
    versionHint.textContent = !isCurrent && v
      ? `本次将使用 ${v.label || `v${v.version_no}`} 生成（当前敲定是 ${curVersion.label || `v${curVersion.version_no}`}）`
      : '';
  }
  versionSelect.addEventListener('change', () => {
    selectedVersionId = Number(versionSelect.value);
    updateVersionHint();
  });

  body.append(
    h('div', { class: 'version-select-row' },
      h('label', { for: 'gen-version-select' }, '提示词版本'),
      versionSelect,
    ),
    versionHint,
  );
  versionSelect.id = 'gen-version-select';
  updateVersionHint();

  // 首次默认沿用选择（仅保留仍存在的模型与合法张数）
  const initial = (defaults.items || [])
    .filter((it) => it && models.some((m) => m.key === it.model_key))
    .slice(0, maxModels)
    .map((it) => ({ model_key: it.model_key, n: Math.max(1, Math.min(modelMaxN(models.find((m) => m.key === it.model_key)), Number(it.n) || 1)) }));

  let picker = null;
  const hintText = defaults.source === 'folder'
    ? '已沿用上次选择（可修改）'
    : defaults.source === 'workbench'
      ? '已沿用工作台最近一次选择（可修改）'
      : '首次生成：请勾选模型并选择张数';
  const hintEl = h('div', { class: 'gen-note' }, hintText);
  const totalBox = h('div', { class: 'gen-total' });
  const errorBanner = h('div', { class: 'banner banner-danger', role: 'alert', hidden: true });
  const reasonEl = h('div', { class: 'gen-reason', hidden: true });
  const generateBtn = btn('生成', { kind: 'primary', block: true, onClick: () => submit() });
  const basedOnBtn = btn('基于某图再生成…', {
    kind: 'secondary', block: true,
    disabled: successfulImagesCount <= 0,
    title: successfulImagesCount <= 0 ? '本文件夹还没有成功的图片' : '',
    onClick: () => { if (onOpenBasedOnPicker) onOpenBasedOnPicker(); },
  });
  let submitting = false;

  function renderTotals() {
    const s = picker.summary();
    while (totalBox.firstChild) totalBox.removeChild(totalBox.firstChild);
    totalBox.append(
      h('div', { class: 'gen-total-line' }, '张数合计 ', h('strong', {}, `${s.totalCount}`), ' 张'),
    );
    let costText;
    if (s.selectedCount === 0 || s.items.length === 0) {
      costText = '¥0.00';
    } else if (s.allUnpriced) {
      costText = '未知（所选模型无单价记录，仅计张数）';
    } else {
      costText = fmtYuan(s.pricedCents);
    }
    totalBox.append(h('div', { class: 'gen-total-line' }, '预估花费 ', h('strong', {}, costText),
      !s.allUnpriced && s.items.length > 0
        ? h('span', { class: 'gen-total-note' }, '（各模型单价 × 张数之和，仅供参考）') : null));
    if (s.unpricedModels.length > 0 && !s.allUnpriced) {
      totalBox.append(h('div', { class: 'gen-total-unpriced' },
        `无单价记录：${s.unpricedModels.join('、')}（预计金额未知，仅计张数）`));
    }
  }

  function renderActions() {
    const s = picker.summary();
    let reason = '';
    if (s.invalid) reason = '每个模型 1–4 张';
    else if (s.items.length === 0) reason = '请至少勾选 1 个模型';
    const disabled = !!reason || submitting;
    generateBtn.disabled = disabled;
    if (submitting) {
      generateBtn.textContent = '提交中…';
      generateBtn.setAttribute('aria-busy', 'true');
    } else {
      generateBtn.textContent = '生成';
      generateBtn.removeAttribute('aria-busy');
    }
    reasonEl.hidden = !reason;
    reasonEl.textContent = reason;
  }

  function refreshAll() {
    renderTotals();
    renderActions();
  }

  picker = createModelPicker({
    models, initialSelection: initial, maxModels,
    onChange: refreshAll,
  });
  body.append(
    h('div', { class: 'gen-section-label' }, '模型与张数'),
    picker.el,
    hintEl,
    totalBox,
    errorBanner,
    h('div', { class: 'gen-actions' }, generateBtn, reasonEl, basedOnBtn),
    h('div', { class: 'gen-note' }, '每个模型 1–4 张；单次最多选 4 个模型。每次生成记为文件夹的「第 N 轮」并记入使用历史。'),
  );
  refreshAll();

  async function submit() {
    if (submitting) return;
    const s = picker.summary();
    if (s.invalid) { refreshAll(); return; }
    if (s.items.length === 0) { refreshAll(); return; }
    submitting = true;
    errorBanner.hidden = true;
    refreshAll();
    const token = makeClientToken('gen');
    try {
      const res = await api.post(`/api/wb/folders/${folderId}/generations`, {
        items: s.items,
        prompt_source: 'finalized',
        version_id: selectedVersionId,
        origin_type: hasPriorGroups ? 'regenerate' : 'first',
        client_token: token,
      });
      const group = res && res.group;
      const seq = group && group.seq_in_folder ? group.seq_in_folder : '?';
      toast(`已提交：${s.items.length} 个模型共 ${s.totalCount} 张，正在生成（第 ${seq} 轮）`, { kind: 'ok' });
      submitting = false;
      refreshAll();
      if (onSubmitted) await onSubmitted(group, res);
    } catch (err) {
      submitting = false;
      refreshAll();
      errorBanner.hidden = false;
      errorBanner.textContent = `提交失败：${errorMessage(err)}`;
    }
  }

  return root;
}

export function openImagePickerDialog({ folderId, onPick, title = '选择一张已成功的图片' }) {
  const content = h('div', {});
  let cancelled = false;
  const modal = openModal({
    title, size: 'lg', content,
    footer: [btn('取消', { kind: 'secondary', onClick: () => modal.close(null) })],
    onClose: () => { cancelled = true; },
  });
  content.append(h('div', { class: 'empty-desc' }, '正在加载成功图片…'));
  api.get(`/api/wb/folders/${folderId}/generation-groups`, { query: { limit: 200 } }).then(async (data) => {
    const groups = (data && data.items) || [];
    const all = [];
    const details = await Promise.all(groups.map((g) => api.get(`/api/wb/generation-groups/${g.id}`).catch(() => null)));
    for (const d of details) {
      if (!d || !Array.isArray(d.batches)) continue;
      for (const b of d.batches) {
        for (const item of (b.items || [])) {
          if (item.status === 'succeeded') all.push(item);
        }
      }
    }
    if (cancelled) return;
    while (content.firstChild) content.removeChild(content.firstChild);
    if (!all.length) {
      content.append(h('div', { class: 'empty-state' },
        h('div', { class: 'empty-title' }, '本文件夹还没有成功的图片'),
        h('div', { class: 'empty-desc' }, '先生成一张成功的图片，再基于它继续生成。')));
      return;
    }
    const grid = h('div', { class: 'based-on-picker-grid' });
    for (const img of all) {
      const card = renderPickCard(img, {
        selected: false,
        onToggle: () => { modal.close(img); if (onPick) onPick(img); },
      });
      grid.append(card);
    }
    content.append(grid);
  }).catch((err) => {
    if (cancelled) return;
    while (content.firstChild) content.removeChild(content.firstChild);
    content.append(h('div', { class: 'danger-block' }, `加载失败：${errorMessage(err)}`));
  });
  return modal;
}
