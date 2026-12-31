// 服务商与模型配置：模板卡、API key 弹窗（密码输入）、拉取结果与候选表、已启用模型卡
import { api, errorMessage } from '../api.js';
import {
  h, btn, chip, toast, openModal, spinner, fmtShort, fmtYuan, copyText,
} from '../ui.js';
import { capabilityChips, modelPriceText, modelMaxN } from './generation-panel.js';

export const TEMPLATE_TEXT = {
  volcengine: {
    title: '火山方舟',
    templateName: '火山方舟',
    mode: '内置官方目录',
    desc: '内置官方模型目录（含 Seedream 5.5 等生图模型）+ API key 连通测试（¥0 探针）。',
  },
  minimax: {
    title: 'MiniMax',
    templateName: 'MiniMax',
    mode: '内置官方目录',
    desc: '内置官方模型目录（含 MiniMax-H3-Image，生图 + 改图）+ API key 连通测试。',
  },
  openai_compat: {
    title: 'OpenAI 兼容（自定义 base URL）',
    templateName: 'OpenAI 兼容服务商',
    mode: '自动拉取 /models',
    desc: '填 base URL 与 API key，后端带 key 调 GET {base}/models 自动列出可用模型；适用于百炼、DeepSeek、本地 vLLM/Ollama 等兼容服务。',
  },
};

export function templateKeyOf(tpl) {
  return (tpl && (tpl.template || tpl.key || tpl.id || '')) || '';
}

export function templateInfoOf(tpl) {
  const key = templateKeyOf(tpl);
  const preset = TEMPLATE_TEXT[key] || {};
  const title = (tpl && (tpl.label || tpl.title || tpl.name)) || preset.title || key;
  const mode = tpl && tpl.fetch_mode === 'auto' ? '自动拉取 /models'
    : tpl && tpl.fetch_mode === 'builtin_catalog' ? '内置官方目录'
      : (tpl && tpl.mode) || preset.mode || '';
  return {
    key,
    title,
    templateName: preset.templateName || title,
    mode,
    desc: preset.desc || (tpl && tpl.description) || '',
    defaultBaseUrl: tpl && (tpl.default_base_url || tpl.base_url) || '',
  };
}

export function providerSecretTail(provider) {
  return provider && provider.secret ? provider.secret.masked_tail : null;
}

export function providerLastTest(provider) {
  return (provider && provider.last_test) || null;
}

export function providerLastPull(provider) {
  return (provider && provider.last_pull) || null;
}

export function testStatusText(status) {
  if (status === 'ok') return '成功';
  if (status === 'failed') return '失败';
  if (status === 'unverified') return '未验证';
  return '';
}

export function testErrorMessage(test, pull) {
  if (test && test.error && test.error.message) return test.error.message;
  if (test && typeof test.error === 'string') return test.error;
  if (pull && pull.error && pull.error.message) return pull.error.message;
  if (pull && typeof pull.error === 'string') return pull.error;
  if (test && test.detail && test.detail.note) return test.detail.note;
  return '';
}

export function openProviderKeyDialog({ mode, template, provider, onSubmit, onDone, onModalClose }) {
  const info = templateInfoOf(template || { template: provider && provider.template });
  const key = info.key;
  const isCompat = key === 'openai_compat';
  const isChange = mode === 'change' && provider;
  const state = { providerId: provider ? provider.id : null, attempted: false, busy: false };

  const title = isChange
    ? `更换 ${provider.name || info.templateName} API key`
    : `配置 ${isCompat ? 'OpenAI 兼容服务商' : (info.title === 'OpenAI 兼容（自定义 base URL）' ? 'OpenAI 兼容服务商' : info.title)}`;

  const baseField = isCompat && !isChange ? (() => {
    const input = h('input', {
      class: 'input', type: 'text', placeholder: '例如：https://example.com/v1', autocomplete: 'off', spellcheck: 'false',
      'aria-label': 'base URL（必填）',
    });
    // DEF-01：已存在但未配置 key 的服务商，回填当前 base URL（可改后经 PUT /key 一并提交）
    if (provider && provider.base_url) input.value = provider.base_url;
    const err = h('div', { class: 'field-error', role: 'alert', hidden: true });
    return {
      input, err,
      node: h('div', { class: 'field' },
        h('label', { class: 'field-label' }, 'base URL（必填）'),
        input,
        h('div', { class: 'field-help' }, '填到 /v1 这一级；以 http:// 或 https:// 开头'),
        err,
      ),
    };
  })() : null;

  const keyInput = h('input', {
    class: 'input', type: 'password', placeholder: '粘贴 API key', autocomplete: 'off', spellcheck: 'false',
    'aria-label': 'API key（必填）',
  });
  const keyErr = h('div', { class: 'field-error', role: 'alert', hidden: true });
  const keyHelperText = isChange
    ? `保存后将替换当前的 API key（尾号 ${providerSecretTail(provider) || (provider.masked_tail || '****')}）；旧 key 立即失效。`
    : '只保存在本机，不会再显示明文；保存后会立即测试连通并拉取模型。';
  const keyBlock = h('div', { class: 'field' },
    h('label', { class: 'field-label' }, 'API key（必填）'),
    keyInput,
    h('div', { class: 'field-help' }, keyHelperText),
    keyErr,
  );

  const errorBox = h('div', { class: 'danger-block', role: 'alert', hidden: true });
  const errorText = h('div', {});
  const retryBtn = btn('重试', { kind: 'secondary', size: 'sm', onClick: () => submit() });
  errorBox.append(errorText, h('div', { style: { marginTop: '6px' } }, retryBtn));

  const submitLabel = isChange ? '更换并测试并拉取' : '保存并测试并拉取';
  const submitBtn = btn(submitLabel, { kind: 'primary', onClick: () => submit() });
  const cancelBtn = btn('取消', { kind: 'secondary', onClick: () => { if (!state.busy) modal.close(null); } });

  const content = h('div', { class: 'form-grid' },
    baseField ? baseField.node : null,
    keyBlock,
    errorBox,
    h('div', { class: 'modal-note' }, 'API key 只保存在本机，保存后不再显示明文（只显示尾号）。'),
  );

  function validate() {
    let firstBad = null;
    let ok = true;
    if (baseField) {
      const v = baseField.input.value.trim();
      let msg = '';
      if (!v) msg = '请填写 base URL';
      else if (!/^https?:\/\//i.test(v)) msg = '请输入以 http:// 或 https:// 开头的地址';
      baseField.err.hidden = !msg;
      baseField.err.textContent = msg ? `⚠ ${msg}` : '';
      baseField.input.setAttribute('aria-invalid', msg ? 'true' : 'false');
      if (msg) { ok = false; firstBad = firstBad || baseField.input; }
    }
    const keyVal = keyInput.value.trim();
    let keyMsg = '';
    if (!keyVal) keyMsg = '请填写 API key';
    keyErr.hidden = !keyMsg;
    keyErr.textContent = keyMsg ? `⚠ ${keyMsg}` : '';
    keyInput.setAttribute('aria-invalid', keyMsg ? 'true' : 'false');
    if (keyMsg) { ok = false; firstBad = firstBad || keyInput; }
    return { ok, firstBad };
  }

  function setBusy(busy) {
    state.busy = busy;
    submitBtn.disabled = busy;
    retryBtn.disabled = busy;
    cancelBtn.disabled = busy;
    keyInput.disabled = busy;
    if (baseField) baseField.input.disabled = busy;
    if (busy) {
      submitBtn.textContent = '正在测试并拉取…';
      submitBtn.setAttribute('aria-busy', 'true');
    } else {
      submitBtn.removeAttribute('aria-busy');
      submitBtn.textContent = state.attempted ? '重试' : submitLabel;
    }
  }

  async function submit() {
    if (state.busy) return;
    const { ok, firstBad } = validate();
    if (!ok) { if (firstBad) firstBad.focus(); return; }
    state.busy = true;
    state.attempted = true;
    errorBox.hidden = true;
    setBusy(true);
    const payload = {
      api_key: keyInput.value.trim(),
      base_url: baseField ? baseField.input.value.trim() : undefined,
    };
    try {
      const result = await onSubmit(payload, state);
      if (result && result.ok) {
        state.busy = false;
        modal.close(result);
        if (onDone) onDone(result);
        return;
      }
      state.busy = false;
      setBusy(false);
      errorBox.hidden = false;
      const kind = result && result.kind;
      const prefix = kind === 'api'
        ? '保存失败：'
        : kind === 'saved_test_failed'
          ? '已保存服务商与 API key，但测试失败：'
          : '测试失败：';
      errorText.textContent = `${prefix}${(result && result.error) || '未知原因'}`;
      if (kind === 'saved_test_failed') {
        errorText.textContent += '（可修改 base URL 后点「重试」；重试将配置同一服务商，不新建记录）';
      }
      // 若保存后测试失败，重试走同一 provider 的 PUT /key（不新建 provider）
      if (result && result.providerId) state.providerId = result.providerId;
    } catch (err) {
      state.busy = false;
      setBusy(false);
      errorBox.hidden = false;
      errorText.textContent = `保存失败：${errorMessage(err)}`;
    }
  }

  const modal = openModal({
    title, size: 'md', content, footer: [cancelBtn, submitBtn],
    initialFocus: baseField ? baseField.input : keyInput,
    onClose: (res) => { if (onModalClose) onModalClose(res); },
  });
  keyInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); submit(); } });
  return modal;
}

export function renderProviderTemplateCard({
  template, providers = [], busyAction = null,
  onConfigure, onChangeKey, onTestPull, onClearKey,
}) {
  const info = templateInfoOf(template);
  const matches = providers.filter((p) => (p.template || p.template_key) === info.key || (p.fetch_mode && info.key && p.template === info.key));
  const list = matches.length ? matches : [null];
  const card = h('article', { class: 'template-card', dataset: { template: info.key } },
    h('div', { class: 'template-head' },
      h('span', { class: 'template-name' }, info.title),
      chip(info.mode, 'neutral'),
    ),
    h('div', { class: 'template-desc' }, info.desc),
  );
  for (const provider of list) {
    const statusBox = h('div', { class: 'provider-status' });
    if (!provider) {
      statusBox.append(
        h('div', { class: 'provider-status-line' }, chip('未配置', 'neutral')),
        h('div', { class: 'provider-actions' },
          btn('配置 API key', { kind: 'primary', size: 'sm', onClick: () => onConfigure(template, null) }),
        ),
      );
      card.append(statusBox);
      continue;
    }
    const configured = !!(provider.secret && provider.secret.configured);
    const tail = providerSecretTail(provider);
    const lastTest = providerLastTest(provider);
    const lastPull = providerLastPull(provider);
    const busy = busyAction === provider.id;
    if (!configured) {
      statusBox.append(
        h('div', { class: 'provider-status-line' }, chip('未配置', 'neutral')),
        h('div', { class: 'provider-actions' },
          btn('配置 API key', { kind: 'primary', size: 'sm', onClick: () => onConfigure(template, provider) }),
        ),
      );
    } else {
      statusBox.append(h('div', { class: 'provider-status-line' },
        h('span', {}, `API key：已配置（尾号 ${tail || '****'}）`),
      ));
      if (lastTest) {
        const st = testStatusText(lastTest.status || (lastTest.ok ? 'ok' : 'failed'));
        const pullCount = lastPull && typeof lastPull.count === 'number' ? lastPull.count : null;
        const okPart = lastTest.ok || lastTest.status === 'ok'
          ? (pullCount !== null ? ` · 拉取到 ${pullCount} 个模型` : '')
          : '';
        statusBox.append(h('div', { class: 'provider-status-line' },
          `最近测试：${fmtShort(lastTest.at || lastTest.tested_at)} ${st}${okPart}`,
        ));
        if ((lastTest.status === 'failed' || lastTest.ok === false) && testErrorMessage(lastTest, lastPull)) {
          statusBox.append(h('div', { class: 'provider-error' }, testErrorMessage(lastTest, lastPull)));
        }
      }
      statusBox.append(h('div', { class: 'provider-actions' },
        btn('测试并拉取', { kind: 'secondary', size: 'sm', busy, disabled: busy, onClick: () => onTestPull(provider) }),
        btn('更换 API key', { kind: 'ghost', size: 'sm', disabled: busy, onClick: () => onChangeKey(provider) }),
        btn('清除 API key', { kind: 'danger', size: 'sm', disabled: busy, onClick: () => onClearKey(provider) }),
      ));
    }
    card.append(statusBox);
  }
  return card;
}

function capsOfCandidate(c) {
  const raw = c && c.capabilities_suggested ? c.capabilities_suggested : {};
  const modes = Array.isArray(raw.modes) && raw.modes.length ? [...raw.modes] : ['t2i'];
  const supportsRefs = !!raw.supports_refs;
  const maxRefs = supportsRefs ? Math.max(1, Number(raw.max_refs) || 1) : 0;
  return { ...raw, modes, supports_refs: supportsRefs, max_refs: maxRefs };
}

function candidateTypeChips(c) {
  if (c.kind && c.kind !== 'image') return [chip('其他', 'neutral')];
  const caps = c.capabilities_suggested || {};
  const modes = Array.isArray(caps.modes) ? caps.modes : ['t2i'];
  const out = [];
  if (modes.includes('t2i')) out.push(chip('生图', 'neutral'));
  if (modes.includes('edit')) out.push(chip('改图', 'neutral'));
  if (!out.length) out.push(chip('其他', 'neutral'));
  return out;
}

export function createCandidatePanel({
  provider, data, models = [], onImported, onRefresh, onOpenKeyDialog,
}) {
  const candidates = (data && data.candidates) || [];
  const imageCands = candidates.filter((c) => c.kind === 'image');
  const otherCands = candidates.filter((c) => c.kind !== 'image');
  // F-04：以服务端 `already_imported` 为唯一口径（同一服务商下按 remote_id 判定；跨服务商可各自入库）
  const isAlready = (c) => !!c.already_imported;
  const root = h('div', { class: 'candidate-panel', dataset: { providerId: String(provider.id) } });
  let showAll = false;
  const edits = new Map(); // remote_id -> { display_name, capabilities }
  const selected = new Set(); // 已勾选的 remote_id
  let importing = false;
  let importError = '';

  const head = h('div', { class: 'candidate-panel-head' },
    h('span', { class: 'candidate-panel-title' }, `拉取结果 · ${provider.name || templateInfoOf({ template: provider.template }).templateName}`),
  );
  root.append(head);

  const tableBox = h('div', {});
  const foldRow = h('div', {});
  const errorBox = h('div', { class: 'danger-block', role: 'alert', hidden: true });
  const foot = h('div', { class: 'candidate-foot' });
  const countEl = h('span', { class: 'count' });
  const importBtn = btn('添加并启用', { kind: 'primary', onClick: () => doImport() });

  function entryFor(c) {
    if (!edits.has(c.remote_id)) {
      edits.set(c.remote_id, {
        display_name: c.display_name_suggested || c.remote_id,
        capabilities: capsOfCandidate(c),
      });
    }
    return edits.get(c.remote_id);
  }

  function validateSelections() {
    for (const rid of selected) {
      const entry = edits.get(rid);
      if (!entry) continue;
      const len = Array.from(String(entry.display_name || '').trim()).length;
      if (len < 1 || len > 50) return `显示名需为 1–50 个字符（${rid}）`;
      const modes = entry.capabilities && entry.capabilities.modes;
      if (!Array.isArray(modes) || modes.length === 0) return `请为「${rid}」至少选择「生图」或「改图」之一`;
    }
    return '';
  }

  function refreshFoot() {
    countEl.textContent = `已勾选 ${selected.size} 个`;
    const err = validateSelections();
    importBtn.textContent = importing ? '添加中…' : `添加并启用（${selected.size}）`;
    importBtn.disabled = importing || selected.size === 0 || !!err;
    if (importing) importBtn.setAttribute('aria-busy', 'true'); else importBtn.removeAttribute('aria-busy');
    if (err && selected.size > 0) {
      errorBox.hidden = false;
      errorBox.textContent = err;
    } else if (!importError) {
      errorBox.hidden = true;
    }
  }

  function renderRow(c) {
    const already = isAlready(c);
    const isChecked = selected.has(c.remote_id);
    const edit = edits.get(c.remote_id);
    const checkbox = h('input', {
      class: 'checkbox', type: 'checkbox', checked: isChecked, disabled: already,
      'aria-label': `选择候选模型：${c.remote_id}`,
      onchange: (e) => {
        if (already) return;
        if (e.target.checked) { entryFor(c); selected.add(c.remote_id); } else selected.delete(c.remote_id);
        renderTable();
        refreshFoot();
      },
    });
    const caps = edit ? edit.capabilities : capsOfCandidate(c);
    const nameInput = h('input', {
      class: 'input candidate-name-input',
      value: edit ? edit.display_name : (c.display_name_suggested || c.remote_id),
      disabled: already,
      'aria-label': `显示名：${c.remote_id}`,
      placeholder: '显示名（1–50 字符）',
      oninput: (e) => {
        entryFor(c).display_name = e.target.value;
        refreshFoot();
      },
    });
    const modes = caps.modes || [];
    const capBtn = (capKey, label) => {
      const on = capKey === 'refs' ? !!caps.supports_refs : modes.includes(capKey);
      return h('button', {
        type: 'button', class: 'cap-toggle', 'aria-pressed': on ? 'true' : 'false',
        disabled: already,
        onclick: () => {
          const target = entryFor(c).capabilities;
          if (capKey === 'refs') {
            target.supports_refs = !target.supports_refs;
            target.max_refs = target.supports_refs ? Math.max(1, Number(target.max_refs) || 1) : 0;
          } else {
            const set = new Set(target.modes || []);
            if (set.has(capKey)) {
              if (set.size <= 1) {
                toast('请至少保留「生图」或「改图」之一', { kind: 'warn' });
                return;
              }
              set.delete(capKey);
            } else set.add(capKey);
            target.modes = Array.from(set);
          }
          renderTable();
          refreshFoot();
        },
      }, label);
    };
    const price = c.unit_price_cents_suggested === null || c.unit_price_cents_suggested === undefined
      ? '无单价记录' : `${fmtYuan(c.unit_price_cents_suggested)}/张`;
    const row = h('div', { class: 'candidate-row', dataset: { remoteId: c.remote_id } },
      h('div', {}, checkbox),
      h('div', { class: 'candidate-id' },
        h('span', { class: 'candidate-id-text' }, c.remote_id),
        h('span', { style: { display: 'flex', gap: '4px', alignItems: 'center', flexWrap: 'wrap' } },
          ...candidateTypeChips(c),
          already ? chip('已入库', 'ok') : null,
        ),
      ),
      h('div', {}, nameInput),
      h('div', { class: 'candidate-price' }, price),
      h('div', { class: 'candidate-caps' },
        capBtn('t2i', '生图'), capBtn('edit', '改图'), capBtn('refs', '参考图'),
      ),
    );
    return row;
  }

  function renderTable() {
    while (tableBox.firstChild) tableBox.removeChild(tableBox.firstChild);
    while (foldRow.firstChild) foldRow.removeChild(foldRow.firstChild);
    const shown = showAll ? candidates : imageCands;
    const toolbar = h('div', { class: 'candidate-toolbar' },
      h('span', { class: 'candidate-panel-title' }, `候选模型（${candidates.length}）`),
      h('label', { class: 'checkbox-row' },
        h('input', {
          type: 'checkbox', checked: showAll,
          onchange: (e) => { showAll = e.target.checked; renderTable(); },
        }),
        '显示全部类型',
      ),
    );
    tableBox.append(toolbar);
    if (!shown.length) {
      tableBox.append(h('div', { class: 'candidate-empty' },
        h('div', {}, showAll ? '没有候选模型' : '没有可生图/改图的候选模型'),
        !showAll ? h('div', { class: 'small' }, '可勾选「显示全部类型」查看全部返回的模型。') : null,
      ));
    } else {
      const table = h('div', { class: 'candidate-table' });
      for (const c of shown) table.append(renderRow(c));
      tableBox.append(table);
    }
    if (!showAll && otherCands.length > 0) {
      foldRow.append(h('div', { class: 'candidate-fold-row' },
        `还有 ${otherCands.length} 个其他类型（文本、语音等）·`,
        h('button', {
          type: 'button', class: 'link-btn',
          onclick: () => { showAll = true; renderTable(); },
        }, '显示全部类型'),
      ));
    }
  }

  async function doImport() {
    if (importing) return;
    if (!selected.size) return;
    const err = validateSelections();
    if (err) {
      importError = err;
      refreshFoot();
      return;
    }
    importing = true;
    importError = '';
    errorBox.hidden = true;
    refreshFoot();
    try {
      const payloadSelections = Array.from(selected).map((remote_id) => {
        const c = candidates.find((x) => x.remote_id === remote_id);
        const entry = (edits.get(remote_id)) || (c ? entryFor(c) : null);
        if (!entry) return null;
        return {
          remote_id,
          display_name: String(entry.display_name || '').trim(),
          capabilities: {
            ...entry.capabilities,
            modes: Array.from(new Set(entry.capabilities.modes || ['t2i'])),
            supports_refs: !!entry.capabilities.supports_refs,
            max_refs: entry.capabilities.supports_refs ? Math.max(1, Number(entry.capabilities.max_refs) || 1) : 0,
          },
        };
      }).filter(Boolean);
      const res = await api.post(`/api/wb/providers/${provider.id}/models`, {
        selections: payloadSelections, enable: true,
      });
      const createdCount = (res && Array.isArray(res.created)) ? res.created.length : 0;
      const updatedCount = (res && Array.isArray(res.updated)) ? res.updated.length : 0;
      const total = createdCount + updatedCount || payloadSelections.length;
      toast(`已添加并启用 ${total} 个模型`, { kind: 'ok' });
      importing = false;
      selected.clear();
      if (onImported) await onImported(res);
    } catch (e) {
      importing = false;
      const msg = errorMessage(e);
      importError = `添加失败：${msg}`;
      errorBox.hidden = false;
      errorBox.textContent = importError;
      refreshFoot();
      toast(`添加失败：${msg}`, { kind: 'danger' });
    }
  }

  // 顶部结果条
  const testInfo = data && data.test;
  const pullError = data && data.error;
  const loading = !!(data && data.loading);
  if (loading) {
    root.append(h('div', { class: 'empty-desc', 'aria-busy': 'true' }, '正在测试连通并拉取模型…'));
    root.append(h('div', { class: 'skeleton skeleton-line' }));
    root.append(h('div', { class: 'skeleton skeleton-line' }));
    return root;
  }
  if (pullError || (testInfo && (testInfo.status === 'failed' || testInfo.ok === false))) {
    const msg = (pullError && (pullError.message || pullError)) || testErrorMessage(testInfo, null) || '未知原因';
    root.append(h('div', { class: 'banner banner-danger' },
      h('div', { class: 'banner-body' }, `测试失败：${msg}`),
      h('div', { class: 'banner-actions' },
        btn('重试', { kind: 'secondary', size: 'sm', onClick: () => onRefresh && onRefresh(provider) }),
        btn('更换 API key', { kind: 'secondary', size: 'sm', onClick: () => onOpenKeyDialog && onOpenKeyDialog(provider) }),
      ),
    ));
    return root;
  }
  const total = candidates.length;
  const imageCount = imageCands.length;
  const otherCount = otherCands.length;
  const isCompat = (provider.template || '') === 'openai_compat' || (provider.fetch_mode === 'auto');
  let okText;
  if (testInfo && testInfo.status === 'unverified') {
    okText = `未提供可用的 ¥0 列模型探针（保留内置官方目录）；拉取到 ${total} 个模型：生图/改图类 ${imageCount} 个，其他类型 ${otherCount} 个。`;
  } else if (isCompat) {
    okText = `连通测试通过 · GET /models 返回 ${total} 个模型：生图/改图类 ${imageCount} 个，其他类型 ${otherCount} 个。`;
  } else {
    okText = `连通测试通过（¥0 探针）· 拉取到 ${total} 个模型：生图/改图类 ${imageCount} 个，其他类型 ${otherCount} 个。`;
  }
  root.append(h('div', { class: 'banner banner-ok' }, h('div', { class: 'banner-body' }, okText)));

  renderTable();
  refreshFoot();
  root.append(tableBox, foldRow, errorBox, foot);
  foot.append(countEl, importBtn);
  return root;
}

export function renderModelCard({
  model, provider, suspectedOffline = false,
  onToggleEnable, onRetest, onRepull,
}) {
  const enabled = model.enabled !== false;
  const modelName = model.display_name || model.model_name || model.key;
  const caps = model.capabilities || {};
  const hasProvider = !!(provider || model.provider_config_id || (model.key && model.key.startsWith('p')));
  const secretMissing = enabled && provider && provider.secret && provider.secret.configured === false;
  const providerName = (provider && provider.name) || model.provider_name || model.provider || (provider ? templateInfoOf({ template: provider.template }).templateName : '');
  const lastTestAt = (model.last_test && (model.last_test.tested_at || model.last_test.at))
    || (provider && provider.last_test && (provider.last_test.at || provider.last_test.tested_at))
    || model.updated_at || null;
  const card = h('article', {
    class: `model-card${enabled ? '' : ' disabled'}`, dataset: { modelKey: model.key },
  });
  const providerNameChip = providerName ? chip(String(providerName), 'neutral') : null;
  const priceTextVal = model.unit_price_cents !== undefined
    ? modelPriceText(model)
    : (model.price_display && model.price_display !== '无单价记录' ? model.price_display : '无单价记录');
  const capabilityChipsNodes = capabilityChips(model);
  if (!capabilityChipsNodes.length && (model.capability_tags || []).length) {
    for (const t of model.capability_tags) {
      const label = t === 't2i' ? '生图' : t === 'edit' ? '改图' : t === 'refs' || t === 'ref' ? '参考图' : t;
      capabilityChipsNodes.push(chip(label, 'neutral'));
    }
  }

  const toggleBtn = btn(enabled ? '停用' : '启用', {
    kind: enabled ? 'secondary' : 'primary', size: 'sm',
    onClick: async () => {
      toggleBtn.disabled = true;
      try {
        await onToggleEnable(model, !enabled);
      } catch (err) {
        toggleBtn.disabled = false;
        toast(`操作失败：${errorMessage(err)}`, { kind: 'danger' });
      }
    },
  });
  const retestBtn = btn('重新测试', {
    kind: 'secondary', size: 'sm',
    onClick: async () => {
      const old = retestBtn.textContent;
      retestBtn.disabled = true;
      retestBtn.setAttribute('aria-busy', 'true');
      retestBtn.textContent = '测试中…';
      try {
        const res = await onRetest(model);
        if (res && (res.ok || res.status === 'ok' || res.status === 'unverified')) toast('测试通过', { kind: 'ok' });
        else toast(`测试失败：${testErrorMessage(res) || '未知原因'}`, { kind: 'danger' });
      } catch (err) {
        toast(`测试失败：${errorMessage(err)}`, { kind: 'danger' });
      } finally {
        retestBtn.disabled = false;
        retestBtn.removeAttribute('aria-busy');
        retestBtn.textContent = old;
      }
    },
  });
  const repullBtn = btn('重新拉取', {
    kind: 'ghost', size: 'sm',
    disabled: !hasProvider,
    title: hasProvider ? '' : '该模型不属于服务商，无法重新拉取',
    onClick: async () => {
      repullBtn.disabled = true;
      repullBtn.setAttribute('aria-busy', 'true');
      repullBtn.textContent = '拉取中…';
      try {
        await onRepull(model, provider);
      } catch (err) {
        toast(`重新拉取失败：${errorMessage(err)}`, { kind: 'danger' });
      } finally {
        repullBtn.disabled = false;
        repullBtn.removeAttribute('aria-busy');
        repullBtn.textContent = '重新拉取';
      }
    },
  });

  card.append(
    h('div', { class: 'model-card-main' },
      h('span', { class: 'model-card-name' }, modelName),
      providerNameChip,
      ...capabilityChipsNodes,
      chip(priceTextVal, priceTextVal === '无单价记录' ? 'warn' : 'neutral'),
      suspectedOffline ? chip('疑似下线', 'warn') : null,
      !enabled ? chip('已停用', 'neutral') : null,
      secretMissing ? chip('服务商未配置 API key', 'warn') : null,
    ),
    h('div', { class: 'model-card-sub' },
      `模型 ID：${model.model_name || model.key} · 最近测试/拉取：${lastTestAt ? fmtShort(lastTestAt) : '未记录'}`),
    h('div', { class: 'model-card-actions' }, toggleBtn, retestBtn, repullBtn),
  );
  return card;
}
