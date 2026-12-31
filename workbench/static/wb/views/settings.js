// 本机设置 `/settings/local`：对话助手 + 定稿授权（none/list/all） + 授权历史
import { api, errorMessage } from '../api.js';
import {
  h, btn, chip, toast, clear, setPageTitle, errorState, loadingBlock, confirmDialog,
  fmtShort, fmtFull, charLen,
} from '../ui.js';

const HISTORY_ACTION_TEXT = {
  grant_bot: '授权',
  revoke_bot: '撤销',
  grant_all: '开启全部 bot',
  revoke_all: '关闭全部 bot',
  set_mode_none: '关闭全部 bot',
  set_assistant: '设置对话助手',
};

export async function render(ctx) {
  const { container } = ctx;
  let alive = true;
  ctx.onCleanup(() => { alive = false; });

  setPageTitle('本机设置');
  clear(container);
  container.append(loadingBlock('正在加载本机设置…'));

  let settings = null;
  const state = {
    assistantInput: '',
    assistantError: '',
    savingAssistant: false,
    addDraft: '',
    addError: '',
    addBusy: false,
    grantBusy: false,
    error: '',
  };

  async function fetchSettings() {
    const data = await api.get('/api/wb/settings');
    settings = data || {};
    if (!settings.chat_assistant) settings.chat_assistant = { name: null };
    if (!settings.finalize_grants) settings.finalize_grants = { mode: 'none', bots: [], effective_bots: [] };
    if (!Array.isArray(settings.finalize_grants.bots)) settings.finalize_grants.bots = [];
    if (!Array.isArray(settings.history)) settings.history = [];
    if (!Array.isArray(settings.bot_suggestions)) settings.bot_suggestions = [];
  }

  try {
    await fetchSettings();
  } catch (err) {
    if (!alive) return null;
    clear(container);
    container.append(errorState({
      title: '本机设置加载失败', message: errorMessage(err),
      onRetry: () => ctx.reload(),
    }));
    return null;
  }
  if (!alive) return null;
  state.assistantInput = settings.chat_assistant.name || '';

  const page = h('div', { class: 'page settings-page' });
  const headEl = h('div', { class: 'page-head' });
  const stackEl = h('div', { class: 'settings-stack' });
  page.append(headEl, stackEl);
  clear(container);
  container.append(page);

  function renderHeader() {
    clear(headEl);
    headEl.append(h('div', { class: 'page-head-main' },
      h('h1', { class: 'page-title lg' }, '本机设置'),
      h('div', { class: 'banner banner-info', style: { marginTop: '8px' } },
        h('div', { class: 'banner-body' }, '本机设置只在本机浏览器可修改；Orca bot 无法读取或修改这里的设置。')),
    ));
  }

  async function reloadSettings() {
    try {
      await fetchSettings();
      if (alive) renderAll();
    } catch (err) {
      toast(`刷新设置失败：${errorMessage(err)}`, { kind: 'danger' });
    }
  }

  // ---------- 卡片 A：对话助手 ----------
  function renderAssistantCard() {
    const ca = settings.chat_assistant;
    const current = ca && ca.name;
    const card = h('section', { class: 'settings-card', 'aria-label': '对话助手' });
    card.append(
      h('div', { class: 'settings-card-head' }, h('h2', { class: 'settings-card-title' }, '对话助手')),
      h('div', { class: 'settings-desc' },
        '整个工作台固定一个对话助手，所有项目与文件夹共用（各文件夹有各自的对话记录）。'),
      h('div', { class: 'settings-current' },
        '当前对话助手：',
        current ? h('strong', {}, current) : h('span', {}, '未设置'),
        !current ? chip('未设置', 'warn') : null,
      ),
    );
    const input = h('input', {
      class: 'input', type: 'text', value: state.assistantInput, placeholder: '例如：管家',
      'aria-label': '对话助手名称（必填）', autocomplete: 'off',
    });
    const errorEl = h('div', { class: 'field-error', role: 'alert', hidden: !state.assistantError });
    if (state.assistantError) errorEl.textContent = `⚠ ${state.assistantError}`;
    const saveBtn = btn('保存对话助手', { kind: 'primary', busy: state.savingAssistant, disabled: state.savingAssistant, onClick: () => saveAssistant() });

    function validate() {
      const trimmed = input.value.trim();
      const len = charLen(trimmed);
      let msg = '';
      if (!trimmed) msg = '请输入对话助手名称';
      else if (len > 50) msg = '名称不能超过 50 个字符';
      return msg;
    }
    input.addEventListener('input', () => {
      state.assistantInput = input.value;
      if (state.assistantError && !state.savingAssistant) {
        state.assistantError = '';
        errorEl.hidden = true;
      }
    });
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); saveAssistant(); } });

    async function saveAssistant() {
      if (state.savingAssistant) return;
      const msg = validate();
      if (msg) {
        state.assistantError = msg;
        errorEl.hidden = false;
        errorEl.textContent = `⚠ ${msg}`;
        input.setAttribute('aria-invalid', 'true');
        input.focus();
        return;
      }
      const name = input.value.trim();
      const prev = settings.chat_assistant && settings.chat_assistant.name;
      state.savingAssistant = true;
      state.assistantError = '';
      renderAssistantCardRefresh();
      try {
        const res = await api.put('/api/wb/settings/chat-assistant', { name });
        if (!alive) return;
        state.savingAssistant = false;
        state.assistantInput = name;
        if (res && res.chat_assistant) settings.chat_assistant = res.chat_assistant;
        else settings.chat_assistant = { ...(settings.chat_assistant || {}), name };
        const toastText = prev
          ? `已保存。所有文件夹的对话对象已切换为「${name}」`
          : `已保存。所有文件夹的对话对象为「${name}」`;
        toast(toastText, { kind: 'ok' });
        await reloadSettings();
      } catch (err) {
        if (!alive) return;
        state.savingAssistant = false;
        state.assistantError = err && err.status === 422
          ? (err.message || '名称不能为空或超过 50 个字符')
          : `保存失败：${errorMessage(err)}`;
        renderAll();
      }
    }

    function renderAssistantCardRefresh() {
      renderAll();
    }

    card.append(
      h('div', { class: 'field' },
        h('label', { class: 'field-label' }, '对话助手名称（必填）'),
        input,
        h('div', { class: 'field-help' }, '填写一个 Orca bot 的名称，1–50 个字符。'),
        errorEl,
      ),
      h('div', { class: 'form-row' }, saveBtn),
      h('div', { class: 'rail-foot-note' },
        '修改后，所有文件夹的新消息都会发给新的对话助手；历史消息的发出者名不变。未设置时，所有文件夹的对话区都无法发送消息。'),
    );
    return card;
  }

  // ---------- 卡片 B：定稿授权 ----------
  function latestGrantMeta(botName) {
    const hist = settings.history || [];
    for (const item of hist) {
      if (item && item.action === 'grant_bot' && item.subject === botName) {
        return { at: item.created_at, actor: item.actor || '主人' };
      }
    }
    const g = settings.finalize_grants || {};
    return { at: g.updated_at, actor: g.updated_by || '主人' };
  }

  async function setGrants(payload) {
    return api.put('/api/wb/settings/finalize-grants', payload);
  }

  function renderGrantsCard() {
    const g = settings.finalize_grants || { mode: 'none', bots: [] };
    const isAll = g.mode === 'all';
    const bots = g.bots || [];
    const card = h('section', { class: 'settings-card', 'aria-label': '定稿授权' });
    card.append(
      h('div', { class: 'settings-card-head' }, h('h2', { class: 'settings-card-title' }, '定稿授权')),
      h('div', { class: 'settings-desc' },
        '默认只有主人可以定稿和取消定稿。被授权的 Orca bot 也可以定稿/取消定稿，定稿记录会写明定稿人。授权不包括敲定提示词、批注、导出定稿集、服务商配置或本机设置。'),
    );

    const sw = h('button', {
      type: 'button', role: 'switch', class: 'switch', 'aria-checked': isAll ? 'true' : 'false',
      'aria-label': '全部 bot 可定稿', disabled: state.grantBusy,
      onclick: async () => {
        if (state.grantBusy) return;
        if (!isAll) {
          const ok = await confirmDialog({
            title: '开启「全部 bot」定稿授权？',
            body: '开启后，任意 Orca bot 都可以定稿和取消定稿（记录定稿人）。可随时关闭。',
            confirmText: '开启授权', cancelText: '取消',
          });
          if (!ok) return;
          state.grantBusy = true;
          try {
            await setGrants({ mode: 'all' });
            toast('已开启「全部 bot」定稿授权', { kind: 'ok' });
            state.grantBusy = false;
            await reloadSettings();
          } catch (err) {
            state.grantBusy = false;
            toast(`操作失败：${errorMessage(err)}`, { kind: 'danger' });
            renderAll();
          }
        } else {
          const ok = await confirmDialog({
            title: '关闭「全部 bot」定稿授权？',
            body: '关闭后，只有下方名单里单独授权的 bot 可以定稿/取消定稿；已由 bot 定稿的图片保持定稿。',
            confirmText: '关闭授权', cancelText: '取消',
          });
          if (!ok) return;
          state.grantBusy = true;
          try {
            await setGrants({ mode: bots.length ? 'list' : 'none' });
            toast('已关闭「全部 bot」定稿授权', { kind: 'ok' });
            state.grantBusy = false;
            await reloadSettings();
          } catch (err) {
            state.grantBusy = false;
            toast(`操作失败：${errorMessage(err)}`, { kind: 'danger' });
            renderAll();
          }
        }
      },
    }, h('span', { class: 'switch-track' }, h('span', { class: 'switch-knob' })), h('span', { class: 'switch-row-title' }, '全部 bot 可定稿'));
    card.append(h('div', { class: 'switch-row' },
      sw,
      h('div', { class: 'switch-row-text' },
        h('span', { class: 'switch-row-note' },
          isAll ? '已开启：任意 Orca bot 都可以定稿/取消定稿' : '未开启：只有下方名单里的 bot 可以定稿/取消定稿'),
      ),
    ));

    // 按 bot 授权
    const sub = h('div', { class: `grant-sub${isAll ? ' disabled' : ''}` });
    sub.append(h('div', { class: 'field-label' }, '按 bot 授权'));
    if (isAll) {
      sub.append(h('div', { class: 'gen-note' }, '已开启「全部 bot」，下面的单独名单暂停生效；关闭后可继续按 bot 管理。'));
    }
    const addInput = h('input', {
      class: 'input', type: 'text', list: 'wt-bot-suggestions', placeholder: '输入 Orca bot 名称',
      value: state.addDraft, 'aria-label': '添加 bot 名称', autocomplete: 'off',
      disabled: isAll || state.addBusy,
    });
    const datalist = h('datalist', { id: 'wt-bot-suggestions' });
    const suggestions = new Set(settings.bot_suggestions || []);
    if (settings.chat_assistant && settings.chat_assistant.name) suggestions.add(settings.chat_assistant.name);
    for (const s of suggestions) datalist.append(h('option', { value: String(s) }));
    const addErrorEl = h('div', { class: 'field-error', role: 'alert', hidden: !state.addError });
    if (state.addError) addErrorEl.textContent = `⚠ ${state.addError}`;
    const addBtn = btn('授权', {
      kind: 'secondary', size: 'sm', busy: state.addBusy, disabled: isAll || state.addBusy,
      onClick: () => addBot(),
    });
    addInput.addEventListener('input', () => {
      state.addDraft = addInput.value;
      if (state.addError) { state.addError = ''; addErrorEl.hidden = true; }
    });
    addInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); addBot(); } });

    async function addBot() {
      if (isAll || state.addBusy) return;
      const name = addInput.value.trim();
      const len = charLen(name);
      let msg = '';
      if (!name) msg = '请输入 bot 名称';
      else if (len > 50) msg = '名称不能超过 50 个字符';
      else if (bots.includes(name)) msg = '该 bot 已在授权名单中';
      if (msg) {
        state.addError = msg;
        addErrorEl.hidden = false;
        addErrorEl.textContent = `⚠ ${msg}`;
        addInput.setAttribute('aria-invalid', 'true');
        addInput.focus();
        return;
      }
      state.addBusy = true;
      state.addError = '';
      renderAll();
      try {
        await setGrants({ mode: 'list', bots: [...bots, name] });
        state.addBusy = false;
        state.addDraft = '';
        toast(`已授权「${name}」定稿`, { kind: 'ok' });
        await reloadSettings();
      } catch (err) {
        if (!alive) return;
        state.addBusy = false;
        state.addError = err && err.status === 422
          ? (err.message || 'bot 名称非法')
          : `授权失败：${errorMessage(err)}`;
        renderAll();
      }
    }

    sub.append(
      datalist,
      h('div', { class: 'grant-add-row' },
        h('div', { class: 'field' },
          h('label', { class: 'field-label' }, '添加 bot 名称'),
          addInput,
          addErrorEl,
        ),
        addBtn,
      ),
      h('div', { class: 'field-help' }, '按名称匹配，与生成记录里的发起方一致；1–50 个字符。'),
    );

    const list = h('div', { class: 'grant-list' });
    if (!bots.length) {
      list.append(
        h('div', { class: 'grant-empty' }, '尚未单独授权任何 bot'),
        h('div', { class: 'field-help' }, '默认未授权：只有主人能定稿/取消定稿，Orca bot 只能标「请主人看」。'),
      );
    }
    for (const name of bots) {
      const meta = latestGrantMeta(name);
      const revokeBtn = btn('撤销', {
        kind: 'danger', size: 'sm', disabled: isAll || state.grantBusy,
        onClick: async () => {
          if (isAll || state.grantBusy) return;
          const rest = bots.filter((b) => b !== name);
          state.grantBusy = true;
          try {
            await setGrants({ mode: rest.length ? 'list' : 'none', bots: rest });
            toast(`已撤销「${name}」的定稿授权。已由其定稿的图片保持定稿。`, { kind: 'ok' });
            state.grantBusy = false;
            await reloadSettings();
          } catch (err) {
            state.grantBusy = false;
            toast(`撤销失败：${errorMessage(err)}`, { kind: 'danger' });
            renderAll();
          }
        },
      });
      list.append(h('div', { class: 'grant-row' },
        h('span', { class: 'grant-row-name' }, name),
        h('span', { class: 'grant-row-meta', title: meta.at ? fmtFull(meta.at) : '' },
          `已授权 · ${meta.at ? fmtShort(meta.at) : '时间未记录'} · ${meta.actor || '主人'}`),
        revokeBtn,
      ));
    }
    sub.append(list);
    card.append(sub);
    return card;
  }

  // ---------- 卡片 C：授权历史 ----------
  function renderHistoryCard() {
    const allowed = new Set(['grant_bot', 'revoke_bot', 'grant_all', 'revoke_all', 'set_mode_none']);
    const raw = settings.history || [];
    const seenKeys = new Set();
    const hist = [];
    for (const item of raw) {
      if (!item || !allowed.has(item.action)) continue;
      const action = HISTORY_ACTION_TEXT[item.action] || item.action || '—';
      const subject = item.subject || (item.action === 'grant_all' || item.action === 'revoke_all' ? '全部 bot' : '—');
      const dedupeKey = `${item.created_at || ''}|${action}|${subject}`;
      if (seenKeys.has(dedupeKey)) continue;
      seenKeys.add(dedupeKey);
      hist.push({ item, action, subject });
    }
    const card = h('section', { class: 'settings-card', 'aria-label': '授权历史' });
    card.append(h('div', { class: 'settings-card-head' }, h('h2', { class: 'settings-card-title' }, '授权历史')));
    if (!hist.length) {
      card.append(h('div', { class: 'grant-empty' }, '暂无授权记录'));
      return card;
    }
    const wrap = h('div', { class: 'history-scroll' });
    const table = h('table', { class: 'data-table' });
    table.append(h('thead', {}, h('tr', {},
      h('th', {}, '时间'), h('th', {}, '操作'), h('th', {}, '对象'), h('th', {}, '操作人'),
    )));
    const tbody = h('tbody', {});
    for (const { item, action, subject } of hist) {
      tbody.append(h('tr', {},
        h('td', { title: fmtFull(item.created_at || '') }, fmtShort(item.created_at)),
        h('td', {}, action),
        h('td', {}, subject),
        h('td', {}, item.actor || '主人'),
      ));
    }
    table.append(tbody);
    wrap.append(table);
    card.append(wrap);
    return card;
  }

  function renderAll() {
    renderHeader();
    clear(stackEl);
    stackEl.append(renderAssistantCard(), renderGrantsCard(), renderHistoryCard());
  }

  renderAll();
  return null;
}
