// 对话卡：消息流、草稿卡、评审请求卡、投递状态与重试、输入框与轮询
import { api, errorMessage } from '../api.js';
import {
  h, btn, chip, toast, clear, spinner, fmtShort, fmtFull, dayLabel, bjDayKey,
  makeClientToken, link,
} from '../ui.js';
import { renderDraftCard } from './draft-card.js';
import { renderReviewRequestCard } from './review-request-card.js';
import { navigate } from '../router.js';

function linkify(text) {
  const fragment = document.createDocumentFragment();
  const str = String(text || '');
  const re = /(https?:\/\/[^\s<>"']+|\/(?:p\/[^\s<>"']*|i\/\d+[^\s<>"']*|compare(?:\?[^\s<>"']*)?|search(?:\?[^\s<>"']*)?|images(?:\?[^\s<>"']*)?|review|usage|settings\/local|config(?:\/providers)?))/g;
  let lastIndex = 0;
  let match;
  while ((match = re.exec(str))) {
    let token = match[0];
    let trail = '';
    const trailMatch = /[，。；：、）)】\]}"'.,;:!?！？]+$/.exec(token);
    if (trailMatch) { trail = trailMatch[0]; token = token.slice(0, -trail.length); }
    if (match.index > lastIndex) fragment.append(document.createTextNode(str.slice(lastIndex, match.index)));
    if (token) {
      if (/^https?:\/\//i.test(token)) {
        let url = null;
        try { url = new URL(token); } catch { url = null; }
        const isLocal = url && (url.hostname === '127.0.0.1' || url.hostname === 'localhost');
        const pathOk = url && /^\/(p\/|i\/|compare|search|images|review|usage|settings\/local|config)/.test(url.pathname);
        if (isLocal && pathOk) {
          fragment.append(h('a', { href: url.pathname + url.search + url.hash, 'data-link': '' }, token));
        } else {
          fragment.append(h('a', { href: token, target: '_blank', rel: 'noopener noreferrer' }, token));
        }
      } else {
        fragment.append(h('a', { href: token, 'data-link': '' }, token));
      }
    }
    if (trail) fragment.append(document.createTextNode(trail));
    lastIndex = match.index + match[0].length;
  }
  if (lastIndex < str.length) fragment.append(document.createTextNode(str.slice(lastIndex)));
  return fragment;
}

function signatureOf(data) {
  const items = (data.items || []).map((m) => [
    m.id, m.sender_type, m.sender_name, m.kind, m.body, m.delivery_status, m.delivery_error,
    m.delivered_at, m.draft ? [m.draft.id, m.draft.status, m.draft.positive, m.draft.negative, m.draft.note, m.draft.edited_at, m.draft.finalized_version_id] : null,
    m.review_request ? [m.review_request.id, m.review_request.image_count, m.review_request.annotation_count] : null,
    m.annotation_replies || null,
  ]);
  return JSON.stringify([data.assistant_name, data.assistant_set, items]);
}

export function createChatPanel({
  folderId, initialMessages, versions = [], currentVersion = null, annotationSeqMap = null,
  onOpenVersions, onFinalized, onVersionsChanged, onNewMessages, highlightMessageId = null,
}) {
  const initial = initialMessages || {};
  const state = {
    assistantName: initial.assistant_name || null,
    assistantSet: !!initial.assistant_set,
    messages: Array.isArray(initial.items) ? initial.items.slice() : [],
    versions: versions.slice(),
    currentVersion,
    sending: false,
    sendError: '',
    signature: signatureOf(initial),
    destroyed: false,
    pollTimer: null,
    lastRenderHadNew: false,
    annotationSeqMap: annotationSeqMap instanceof Map ? annotationSeqMap : new Map(),
    seqLoading: false,
    loadedReviewIds: new Set(),
  };

  const root = h('section', { class: 'chat-card', 'aria-label': '对话' });
  const headEl = h('div', { class: 'chat-head' });
  const bannersEl = h('div', { class: 'chat-banners' });
  const messagesWrap = h('div', { class: 'chat-messages-wrap', style: { position: 'relative' } });
  const messagesEl = h('div', {
    class: 'chat-messages', role: 'log', 'aria-live': 'polite', 'aria-label': '对话消息',
  });
  const newMsgBtn = h('button', {
    class: 'btn btn-secondary btn-sm new-msg-btn', type: 'button',
    style: { position: 'absolute', right: '14px', bottom: '10px', zIndex: '2' }, hidden: true,
  }, '有新消息 ↓');
  newMsgBtn.addEventListener('click', () => { scrollToBottom(); newMsgBtn.hidden = true; });
  messagesWrap.append(messagesEl, newMsgBtn);

  const errorEl = h('div', { class: 'composer-error', role: 'alert', hidden: true });
  const input = h('textarea', {
    class: 'textarea composer-input', rows: 2, 'aria-label': '给对话助手发消息',
  });
  const sendBtn = btn('发送', { kind: 'primary', onClick: () => sendMessage() });
  const composer = h('div', { class: 'composer' },
    errorEl,
    h('div', { class: 'composer-row' }, input, sendBtn),
    h('div', { class: 'composer-hint' }, '对话、草稿与敲定不产生生图调用与费用。'),
  );
  root.append(headEl, bannersEl, messagesWrap, composer);

  function assistantReplyAfter(msg) {
    return state.messages.some((m) => m.id > msg.id && m.sender_type === 'assistant');
  }

  function latestFailedOwner() {
    for (let i = state.messages.length - 1; i >= 0; i -= 1) {
      const m = state.messages[i];
      if (m.sender_type === 'owner' && m.delivery_status === 'failed') return m;
    }
    return null;
  }

  function renderHead() {
    clear(headEl);
    const right = h('div', { class: 'chat-head-right' });
    if (state.currentVersion) {
      right.append(h('button', {
        class: 'chip chip-accent', type: 'button', style: { border: 0, cursor: 'pointer' },
        title: '查看历史版本',
        onclick: () => { if (onOpenVersions) onOpenVersions(); },
      }, `当前敲定 ${state.currentVersion.label || `v${state.currentVersion.version_no}`}`));
    }
    headEl.append(
      h('span', { class: 'chat-head-label' }, '对话'),
      state.assistantSet
        ? h('span', { class: 'chat-assistant' }, `对话助手：${state.assistantName || ''}`)
        : h('span', { class: 'chat-assistant' }, '对话助手：未设置'),
      state.assistantSet ? chip('工作台固定 · 所有文件夹共用', 'neutral') : link('/settings/local', '去本机设置', { class: 'small' }),
      right,
    );
  }

  function renderBanners() {
    clear(bannersEl);
    if (!state.assistantSet) {
      bannersEl.append(h('div', { style: { marginBottom: '8px' } },
        h('div', { class: 'banner banner-warn' },
          h('div', { class: 'banner-body' }, '尚未设置对话助手。请到 本机设置 → 对话助手 设定一个 Orca bot 名称，所有文件夹都会发给它。'),
          h('div', { class: 'banner-actions' },
            btn('去本机设置', { kind: 'secondary', size: 'sm', onClick: () => navigate('/settings/local') }),
          ),
        ),
      ));
      return;
    }
    const failed = latestFailedOwner();
    if (failed) {
      bannersEl.append(h('div', { style: { marginBottom: '8px' } },
        h('div', { class: 'banner banner-danger' },
          h('div', { class: 'banner-body' },
            `对话助手「${state.assistantName || ''}」不可达：${failed.delivery_error || '投递失败'}。消息已保留，可稍后重试；也可到本机设置检查名称。`,
          ),
          h('div', { class: 'banner-actions' },
            btn('重试', { kind: 'secondary', size: 'sm', onClick: () => retryMessage(failed) }),
            btn('去本机设置', { kind: 'secondary', size: 'sm', onClick: () => navigate('/settings/local') }),
          ),
        ),
      ));
    }
  }

  function renderDraftFor(message) {
    const draft = message.draft;
    const maxVersionNo = Math.max(0, ...state.versions.map((v) => Number(v.version_no) || 0));
    return renderDraftCard({
      draft,
      folderId,
      versions: state.versions,
      nextVersionNo: maxVersionNo + 1,
      annotationSeqMap: state.annotationSeqMap,
      onDraftChange: (updated) => { message.draft = updated; },
      onFinalized: async (version, updatedDraft) => {
        message.draft = updatedDraft || message.draft;
        if (version) {
          if (!state.versions.some((v) => v.id === version.id)) state.versions = [version, ...state.versions];
          state.currentVersion = version;
          renderHead();
        }
        if (onFinalized) await onFinalized(version, updatedDraft);
        refreshMessages(true);
      },
      onViewVersion: () => { if (onOpenVersions) onOpenVersions(); },
    });
  }

  async function ensureAnnotationSeqMap() {
    if (state.seqLoading) return;
    const missing = new Set();
    for (const m of state.messages) {
      if (Array.isArray(m.annotation_replies)) {
        for (const rep of m.annotation_replies) {
          if (rep && rep.annotation_id !== undefined && !state.annotationSeqMap.has(rep.annotation_id)) missing.add(rep.annotation_id);
        }
      }
    }
    if (!missing.size) return;
    state.seqLoading = true;
    try {
      for (const m of state.messages) {
        if (m.kind === 'review_request' && m.review_request && m.review_request.id && !state.loadedReviewIds.has(m.review_request.id)) {
          try {
            const res = await api.get(`/api/wb/review-requests/${m.review_request.id}`);
            const images = (res && res.review_request && res.review_request.images) || [];
            for (const im of images) {
              for (const ann of (im.annotations || [])) {
                if (ann && ann.id !== undefined) state.annotationSeqMap.set(ann.id, ann.seq);
              }
            }
            state.loadedReviewIds.add(m.review_request.id);
          } catch { /* 忽略 */ }
        }
      }
      for (const id of Array.from(missing)) {
        if (state.annotationSeqMap.has(id)) missing.delete(id);
      }
      if (missing.size) {
        try {
          const list = await api.get('/api/wb/images', { query: { folder: folderId, limit: 200 } });
          const items = (list && list.items) || [];
          for (const img of items) {
            if (state.destroyed) return;
            try {
              const ar = await api.get(`/api/wb/images/${img.id}/annotations`);
              for (const ann of (ar && ar.items) || []) {
                if (ann && ann.id !== undefined) state.annotationSeqMap.set(ann.id, ann.seq);
              }
            } catch { /* 忽略 */ }
          }
        } catch { /* 忽略 */ }
      }
      if (state.destroyed) return;
      renderMessages({ scroll: false });
    } finally {
      state.seqLoading = false;
    }
  }

  function renderOneMessage(message) {
    const kind = message.sender_type === 'owner' ? 'owner'
      : message.sender_type === 'assistant' ? 'assistant' : 'system';
    const wrap = h('div', { class: `msg msg-${kind}`, dataset: { messageId: String(message.id) } });
    const senderName = message.sender_name || (kind === 'owner' ? '主人' : kind === 'system' ? '系统' : '对话助手');
    if (kind !== 'system') {
      wrap.append(h('div', { class: 'msg-meta', title: fmtFull(message.created_at) },
        `${senderName} · ${fmtShort(message.created_at)}`));
    }
    const bubbleText = message.body || '';
    const isReviewRequest = message.kind === 'review_request' && message.review_request;
    if (bubbleText && !isReviewRequest) {
      const bubble = h('div', { class: 'msg-bubble' });
      bubble.append(linkify(bubbleText));
      wrap.append(bubble);
    } else if (bubbleText && isReviewRequest) {
      // 评审请求的正文在卡片摘要中体现，避免重复
    }
    if (message.draft) {
      wrap.append(h('div', { class: 'msg-card' }, renderDraftFor(message)));
    }
    if (isReviewRequest) {
      const ageSeconds = Math.max(0, (Date.now() - new Date(message.created_at).getTime()) / 1000);
      wrap.append(h('div', { class: 'msg-card' }, renderReviewRequestCard({
        message,
        hasAssistantReply: assistantReplyAfter(message),
        ageSeconds,
        onRetry: retryMessage,
      })));
    }
    if (Array.isArray(message.annotation_replies) && message.annotation_replies.length) {
      const box = h('div', { class: 'msg-bubble', style: { background: 'var(--surface-2)' } });
      for (const rep of message.annotation_replies) {
        const seq = state.annotationSeqMap.get(rep.annotation_id);
        box.append(h('div', { class: 'rr-annot' },
          h('span', { class: 'seq-badge sm' }, String(seq || '#')),
          h('span', { class: 'rr-annot-text' }, rep.reply || ''),
        ));
      }
      wrap.append(box);
    }
    if (kind === 'owner') {
      if (message.delivery_status === 'pending') {
        wrap.append(h('div', { class: 'msg-status' }, spinner(), '发送中…'));
      } else if (message.delivery_status === 'failed') {
        wrap.append(h('div', { class: 'msg-status failed' },
          h('span', {}, `发送失败：${message.delivery_error || '未知原因'}`),
          btn('重试', { kind: 'ghost', size: 'sm', onClick: () => retryMessage(message) }),
        ));
      } else if (message.delivery_status === 'not_applicable') {
        // F09：not_applicable 也允许重试（同一消息、C3；设置对话助手后重试即投递）
        wrap.append(h('div', { class: 'msg-status' },
          message.delivery_error || '尚未设置对话助手，消息未发送。',
          btn('重试', { kind: 'ghost', size: 'sm', onClick: () => retryMessage(message) }),
        ));
      }
    }
    return wrap;
  }

  function renderMessages({ scroll = false } = {}) {
    let nearBottom = true;
    if (!scroll) {
      const gap = messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight;
      nearBottom = gap < 80;
    }
    clear(messagesEl);
    if (!state.messages.length) {
      messagesEl.append(h('div', { class: 'chat-empty' },
        '还没有对话。向对话助手描述你想要的画面或用途，让它起草一版提示词。'));
      return;
    }
    let lastDay = '';
    for (const message of state.messages) {
      const day = bjDayKey(message.created_at);
      if (day && day !== lastDay) {
        messagesEl.append(h('div', { class: 'day-sep' }, dayLabel(day)));
        lastDay = day;
      }
      messagesEl.append(renderOneMessage(message));
    }
    // 等待助手回复提示（非评审请求消息由评审卡自身展示）
    const lastOwner = [...state.messages].reverse().find((m) => m.sender_type === 'owner');
    if (lastOwner && lastOwner.delivery_status === 'delivered' && !assistantReplyAfter(lastOwner)
      && !(lastOwner.kind === 'review_request' && lastOwner.review_request)) {
      const age = (Date.now() - new Date(lastOwner.created_at).getTime()) / 1000;
      messagesEl.append(h('div', { class: 'waiting-reply' },
        spinner(),
        h('span', {}, age > 60 ? '助手暂未回复。你可以继续等待。' : '已送达对话助手，等待回复…'),
      ));
    }
    if (scroll) {
      scrollToBottom();
    } else if (nearBottom) {
      scrollToBottom();
    } else {
      newMsgBtn.hidden = false;
    }
  }

  function scrollToBottom() {
    try { messagesEl.scrollTop = messagesEl.scrollHeight; } catch { /* ignore */ }
    newMsgBtn.hidden = true;
  }

  function updateComposer() {
    const disabled = !state.assistantSet;
    input.disabled = disabled;
    input.placeholder = disabled
      ? '请先在本机设置中设定对话助手'
      : `给 ${state.assistantName || '对话助手'} 发消息…（Enter 发送，Shift+Enter 换行）`;
    if (!state.sending) {
      sendBtn.textContent = '发送';
      sendBtn.disabled = disabled || input.value.trim() === '';
      sendBtn.removeAttribute('aria-busy');
    } else {
      sendBtn.textContent = '发送中…';
      sendBtn.disabled = true;
      sendBtn.setAttribute('aria-busy', 'true');
    }
    errorEl.hidden = !state.sendError;
    errorEl.textContent = state.sendError ? `⚠ ${state.sendError}` : '';
  }

  function autoGrow() {
    input.style.height = 'auto';
    input.style.height = `${Math.min(input.scrollHeight || 40, 160)}px`;
  }

  // F12：发送未决（网络/超时/5xx）后重发复用同一 client_token，直到明确成功或 4xx，避免重复落库
  let pendingSend = null;
  async function sendMessage() {
    const text = input.value.trim();
    if (!text || state.sending || !state.assistantSet) return;
    state.sending = true;
    state.sendError = '';
    updateComposer();
    const reuse = pendingSend && pendingSend.text === text;
    const token = reuse ? pendingSend.token : makeClientToken('chat');
    pendingSend = { text, token };
    const optimistic = {
      id: `tmp-${Date.now()}`, sender_type: 'owner', sender_name: '主人', kind: 'text',
      body: text, delivery_status: 'pending', created_at: new Date().toISOString(), client_token: token,
    };
    state.messages.push(optimistic);
    renderMessages({ scroll: true });
    updateComposer();
    try {
      const res = await api.post(`/api/wb/folders/${folderId}/messages`, { body: text, client_token: token });
      const idx = state.messages.indexOf(optimistic);
      if (idx >= 0) state.messages.splice(idx, 1, res.message); else state.messages.push(res.message);
      pendingSend = null; // 明确成功（含 200 duplicate 返回既有消息）→ 不再复用该 token
      input.value = '';
      autoGrow();
      state.sending = false;
      state.signature = ''; // 下一次刷新以服务端为准
      renderMessages({ scroll: true });
      renderBanners();
      updateComposer();
      schedulePoll();
    } catch (err) {
      const idx = state.messages.indexOf(optimistic);
      if (idx >= 0) state.messages.splice(idx, 1);
      // 仅明确 4xx（服务端拒绝、未落库）丢弃 token；网络/超时/5xx 保留 pendingSend，重发复用同一 client_token
      const status = Number(err && err.status) || 0;
      if (status >= 400 && status < 500) pendingSend = null;
      state.sending = false;
      state.sendError = `发送失败：${errorMessage(err)}`;
      input.value = text;
      renderMessages({ scroll: false });
      updateComposer();
    }
  }

  async function retryMessage(message) {
    if (!message || message._retrying) return;
    message._retrying = true;
    try {
      await api.post(`/api/wb/folders/${folderId}/messages/${message.id}/retry`, {});
      await refreshMessages(true);
    } catch (err) {
      message._retrying = false;
      toast(`重试失败：${errorMessage(err)}`, { kind: 'danger' });
    }
  }

  async function refreshMessages(force = false) {
    if (state.destroyed) return;
    try {
      const data = await api.get(`/api/wb/folders/${folderId}/messages`, { query: { limit: 100 } });
      if (state.destroyed) return;
      const sig = signatureOf(data);
      if (!force && sig === state.signature) return;
      if (!force && messagesEl.contains(document.activeElement) && document.activeElement.tagName === 'TEXTAREA') {
        return;
      }
      const appended = data.items && state.messages.length
        ? data.items.length > state.messages.length : false;
      state.signature = sig;
      state.assistantName = data.assistant_name || null;
      state.assistantSet = !!data.assistant_set;
      state.messages = Array.isArray(data.items) ? data.items : [];
      renderHead();
      renderBanners();
      updateComposer();
      renderMessages({ scroll: false });
      if (state.messages.some((m) => Array.isArray(m.annotation_replies) && m.annotation_replies.some((rep) => rep && !state.annotationSeqMap.has(rep.annotation_id)))) {
        ensureAnnotationSeqMap();
      }
      if (appended && onNewMessages) onNewMessages();
    } catch {
      // 轮询失败时静默，下一次重试
    }
  }

  function needsPolling() {
    if (state.messages.some((m) => m.delivery_status === 'pending')) return true;
    const lastOwner = [...state.messages].reverse().find((m) => m.sender_type === 'owner');
    if (!lastOwner) return false;
    if (lastOwner.delivery_status === 'failed' || lastOwner.delivery_status === 'not_applicable') return false;
    return !assistantReplyAfter(lastOwner);
  }

  function pollDelay() {
    if (state.messages.some((m) => m.delivery_status === 'pending')) return 2000;
    const lastOwner = [...state.messages].reverse().find((m) => m.sender_type === 'owner');
    if (lastOwner) {
      const age = (Date.now() - new Date(lastOwner.created_at).getTime()) / 1000;
      if (age > 120) return 10000;
    }
    return 2000;
  }

  function schedulePoll() {
    if (state.destroyed) return;
    if (state.pollTimer) { clearTimeout(state.pollTimer); state.pollTimer = null; }
    if (!needsPolling()) return;
    state.pollTimer = setTimeout(async () => {
      if (state.destroyed) return;
      if (!document.hidden) await refreshMessages(false);
      schedulePoll();
    }, pollDelay());
  }

  input.addEventListener('input', () => { autoGrow(); updateComposer(); });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault();
      sendMessage();
    }
  });

  function highlightMessage(id) {
    if (!id) return;
    const target = messagesEl.querySelector(`[data-message-id="${id}"]`);
    if (!target) return;
    target.scrollIntoView({ block: 'center', behavior: 'smooth' });
    target.classList.add('msg-highlight');
    setTimeout(() => target.classList.remove('msg-highlight'), 2600);
  }

  renderHead();
  renderBanners();
  renderMessages({ scroll: true });
  updateComposer();
  if (needsPolling()) schedulePoll();
  ensureAnnotationSeqMap();

  if (highlightMessageId) {
    setTimeout(async () => {
      let target = messagesEl.querySelector(`[data-message-id="${highlightMessageId}"]`);
      if (!target) { await refreshMessages(true); target = messagesEl.querySelector(`[data-message-id="${highlightMessageId}"]`); }
      if (target) highlightMessage(highlightMessageId);
    }, 120);
  }

  return {
    el: root,
    refreshMessages,
    highlightMessage,
    setVersions(next) { state.versions = (next || []).slice(); },
    setCurrentVersion(v) { state.currentVersion = v || null; renderHead(); },
    setAnnotationSeqMap(map) { if (map instanceof Map) { state.annotationSeqMap = map; renderMessages({ scroll: false }); } },
    destroy() {
      state.destroyed = true;
      if (state.pollTimer) clearTimeout(state.pollTimer);
    },
  };
}
