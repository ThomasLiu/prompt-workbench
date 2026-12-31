// 文件夹页 `/p/{projectId}/f/{folderId}`：对话 + 当前敲定提示词 + 生成面板 + 结果/定稿/待主人看
import { api, errorMessage } from '../api.js';
import {
  h, btn, chip, toast, clear, setPageTitle, errorState, emptyState, loadingBlock,
  openModal, fmtShort, copyText, icon, appendChildren,
} from '../ui.js';
import { navigate } from '../router.js';
import {
  refreshReviewCount, refreshNav, setRecentFolder, refreshNav as notifyNav,
} from '../store.js';
import { renderNotFoundInto } from './not-found.js';
import { createChatPanel } from '../components/chat-panel.js';
import {
  renderGenerationPanel, openImagePickerDialog,
} from '../components/generation-panel.js';
import { openBasedOnPanel } from '../components/based-on-panel.js';
import {
  renderRoundGroup, renderFinalizedTabContent, renderPendingTabContent,
} from '../components/group-card.js';
import { renderSelectionBar } from '../components/selection-bar.js';
import { openNameDialog, deleteFolderFlow } from '../components/entity-dialogs.js';

function flattenPending(res) {
  const out = [];
  const seen = new Set();
  for (const group of (res && res.groups) || []) {
    for (const f of (group.folders) || []) {
      for (const img of (f.images) || []) {
        if (seen.has(img.id)) continue;
        seen.add(img.id);
        out.push(img);
      }
    }
  }
  return out;
}

function statusesSignature(detail) {
  if (!detail || !Array.isArray(detail.batches)) return '';
  return JSON.stringify(detail.batches.map((b) => [
    b.generation && b.generation.id,
    b.generation && b.generation.status,
    (b.items || []).map((it) => [it.id, it.status]),
  ]));
}

function progressSignature(progress) {
  if (!progress || !Array.isArray(progress.batches)) return '';
  return JSON.stringify(progress.batches.map((b) => [
    b.id, b.status, (b.items || []).map((it) => [it.id, it.status]),
  ]));
}

export async function render(ctx) {
  const { container, params } = ctx;
  const folderId = params.folderId;
  let alive = true;
  let pollTimer = null;
  let resultsDisposers = [];
  let state = null;
  let chatPanel = null;
  let chatSlot = null;
  let railSlot = null;
  let resultsRoot = null;
  let headerEl = null;
  let headerCountEl = null;

  ctx.onCleanup(() => {
    alive = false;
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    for (const d of resultsDisposers) { try { d(); } catch { /* ignore */ } }
    resultsDisposers = [];
    if (chatPanel) chatPanel.destroy();
  });

  setPageTitle('文件夹');
  clear(container);
  container.append(loadingBlock('正在加载文件夹…'));

  let folderRes; let messagesRes; let versionsRes; let panelRes; let groupsRes; let finalizedRes; let pendingRes;
  try {
    const results = await Promise.all([
      api.get(`/api/wb/folders/${folderId}`),
      api.get(`/api/wb/folders/${folderId}/messages`, { query: { limit: 100 } }),
      api.get(`/api/wb/folders/${folderId}/versions`),
      api.get(`/api/wb/folders/${folderId}/generation-panel`),
      api.get(`/api/wb/folders/${folderId}/generation-groups`, { query: { limit: 100 } }),
      api.get(`/api/wb/folders/${folderId}/finalized`, { query: { limit: 200 } }),
      api.get('/api/wb/review/pending', { query: { folder_id: folderId } }).catch(() => ({ total: 0, groups: [] })),
    ]);
    [folderRes, messagesRes, versionsRes, panelRes, groupsRes, finalizedRes, pendingRes] = results;
  } catch (err) {
    if (!alive) return null;
    if (err && (err.status === 404 || err.status === 422 || err.code === 'folder_not_found')) {
      renderNotFoundInto(container, 'folder');
      return null;
    }
    clear(container);
    container.append(errorState({
      title: '文件夹加载失败', message: errorMessage(err),
      onRetry: () => ctx.reload(),
    }));
    return null;
  }
  if (!alive) return null;

  const folder = folderRes.folder || folderRes;
  const versions = (versionsRes && versionsRes.items) || [];
  const currentVersion = (panelRes && panelRes.current_version) || folder.current_version || versions[0] || null;
  const groups = (groupsRes && groupsRes.items) || [];
  const groupDetails = new Map();
  const finalizedItems = (finalizedRes && finalizedRes.items) || [];
  const pendingImages = flattenPending(pendingRes);

  state = {
    folder,
    versions,
    currentVersion,
    panel: panelRes || {},
    groups,
    groupDetails,
    finalized: finalizedItems,
    finalizedTotal: (finalizedRes && typeof finalizedRes.total === 'number') ? finalizedRes.total : finalizedItems.length,
    pendingImages,
    onlyGood: false,
    activeTab: 'results',
    announcement: '',
  };
  setRecentFolder(folder.project_id || params.projectId, folder.id || folderId, folder.name || '');

  // 加载各组详情
  await Promise.all(groups.map(async (g) => {
    try {
      const detail = await api.get(`/api/wb/generation-groups/${g.id}`);
      if (!alive) return;
      groupDetails.set(g.id, detail || {});
      if (detail && detail.group) {
        const idx = state.groups.findIndex((x) => x.id === g.id);
        if (idx >= 0) state.groups[idx] = { ...state.groups[idx], ...detail.group };
      }
    } catch (err) {
      groupDetails.set(g.id, { batches: [], error: errorMessage(err) });
    }
  }));
  if (!alive) return null;

  // ---------- 页面骨架 ----------
  clear(container);
  const page = h('div', { class: 'page folder-page' });
  headerEl = h('div', { class: 'folder-head' });
  const folderMain = h('div', { class: 'folder-main' });
  chatSlot = h('div', { class: 'folder-chat-slot' });
  railSlot = h('div', { class: 'folder-rail' });
  const resultsSlot = h('div', { class: 'folder-results-slot' });
  resultsRoot = h('div', {});
  const selectionRoot = h('div', {});
  resultsSlot.append(resultsRoot, selectionRoot);
  folderMain.append(chatSlot, railSlot, resultsSlot);
  page.append(headerEl, folderMain);
  container.append(page);

  function flattenAllItems() {
    const items = [];
    for (const g of state.groups) {
      const detail = state.groupDetails.get(g.id);
      if (!detail || !Array.isArray(detail.batches)) continue;
      for (const b of detail.batches) {
        for (const it of (b.items || [])) items.push(it);
      }
    }
    return items;
  }

  function successfulImages() {
    return flattenAllItems().filter((it) => it.status === 'succeeded');
  }

  function renderHeader() {
    clear(headerEl);
    const projectId = state.folder.project_id || params.projectId;
    const projectName = (state.folder.project && state.folder.project.name) || '';
    const count = (state.folder.counts && state.folder.counts.images);
    headerCountEl = h('span', { class: 'page-sub' }, `${typeof count === 'number' ? count : ''} 张图片`.trim());
    const headLeft = h('div', { class: 'folder-head-left' },
      h('a', {
        class: 'btn btn-ghost btn-sm folder-back-inline', href: `/p/${projectId}`, 'data-link': '', 'aria-label': '返回项目页',
      }, '← 返回'),
      h('div', { class: 'page-head-main' },
        h('div', { class: 'breadcrumb' },
          projectName ? h('a', { href: `/p/${projectId}`, 'data-link': '' }, projectName) : null,
          projectName ? h('span', {}, '›') : null,
          h('h1', { class: 'page-title', style: { fontSize: 'var(--fs-xl)' } }, state.folder.name || '文件夹'),
        ),
        headerCountEl,
      ),
    );
    const renameBtn = btn('重命名', {
      kind: 'secondary', size: 'sm',
      onClick: () => openNameDialog({
        kind: 'folder', mode: 'rename', initial: state.folder.name, projectId: folderId,
        onDone: (updated) => {
          if (updated) state.folder = { ...state.folder, ...updated };
          setPageTitle(state.folder.name || '文件夹');
          renderHeader();
          refreshNav();
        },
      }),
    });
    const deleteBtn = btn('删除', {
      kind: 'danger', size: 'sm',
      onClick: () => deleteFolderFlow(state.folder, {
        onDone: () => navigate(`/p/${projectId}`),
      }),
    });
    headerEl.append(headLeft, h('div', { class: 'page-actions' }, renameBtn, deleteBtn));
    setPageTitle(state.folder.name || '文件夹');
  }

  async function refreshFolderMeta() {
    try {
      const res = await api.get(`/api/wb/folders/${folderId}`);
      if (res && res.folder) {
        state.folder = res.folder;
        renderHeader();
      }
    } catch { /* 忽略元信息刷新失败 */ }
  }

  // ---------- 版本弹层 ----------
  function openVersionsModal() {
    const list = h('div', { class: 'version-list' });
    const vs = state.versions || [];
    if (!vs.length) {
      list.append(h('div', { class: 'muted small' }, '还没有敲定版本'));
    }
    for (const v of vs) {
      const isCurrent = state.currentVersion && state.currentVersion.id === v.id;
      const textEl = h('div', { class: 'version-text collapsed' }, v.positive || '');
      let expanded = false;
      const longText = Array.from(v.positive || '').length > 80;
      const expandBtn = longText ? h('button', {
        class: 'link-btn small', type: 'button',
        onclick: () => {
          expanded = !expanded;
          textEl.classList.toggle('collapsed', !expanded);
          expandBtn.textContent = expanded ? '收起' : '展开全文';
        },
      }, '展开全文') : null;
      const copyBtn = btn('复制', {
        kind: 'secondary', size: 'sm',
        onClick: async () => {
          const text = (v.positive || '') + (v.negative ? `\n\n负向词：${v.negative}` : '');
          const ok = await copyText(text);
          if (ok) toast('已复制提示词', { kind: 'ok' });
          else toast('复制失败，请手动选择文本复制', { kind: 'danger' });
        },
      });
      list.append(h('div', { class: `version-item${isCurrent ? ' current' : ''}` },
        h('div', { class: 'version-item-head' },
          chip(v.label || `v${v.version_no}`, 'accent'),
          isCurrent ? chip('当前', 'accent') : null,
          h('span', { class: 'muted', title: v.finalized_at || '' },
            `${fmtShort(v.finalized_at)} · ${v.finalized_by || '主人'}`),
        ),
        textEl,
        expandBtn ? h('div', {}, expandBtn) : null,
        h('div', { class: 'version-actions' }, copyBtn),
      ));
    }
    openModal({ title: `历史版本（${vs.length}）`, size: 'md', content: list });
  }

  // ---------- 当前敲定提示词卡 ----------
  function renderCurrentPrompt() {
    const card = h('section', { class: 'rail-card current-prompt', 'aria-label': '当前敲定提示词' });
    const cv = state.currentVersion;
    const head = h('div', { class: 'rail-card-head' },
      h('span', { class: 'rail-card-title' }, '当前敲定提示词'),
      cv ? chip(cv.label || `v${cv.version_no}`, 'accent') : null,
    );
    card.append(head);
    const body = h('div', { class: 'rail-card-body' });
    if (!cv) {
      body.append(
        h('div', { class: 'cp-empty' }, '尚未敲定提示词'),
        h('div', { class: 'gen-note' }, '先和对话助手对话，拿到草稿后点「敲定」。'),
      );
    } else {
      body.append(h('div', { class: 'cp-meta' },
        `敲定于 ${fmtShort(cv.finalized_at)} · ${cv.finalized_by || '主人'}`));
      let expanded = false;
      const textEl = h('div', { class: `cp-body${Array.from(cv.positive || '').length > 90 ? ' clamped' : ''}` }, cv.positive || '');
      const actions = h('div', { class: 'cp-actions' });
      if (Array.from(cv.positive || '').length > 90) {
        actions.append(h('button', {
          class: 'link-btn small', type: 'button',
          onclick: (e) => {
            expanded = !expanded;
            textEl.classList.toggle('clamped', !expanded);
            e.target.textContent = expanded ? '收起' : '展开';
          },
        }, '展开'));
      }
      actions.append(btn('复制', {
        kind: 'secondary', size: 'sm',
        onClick: async () => {
          const text = (cv.positive || '') + (cv.negative ? `\n\n负向词：${cv.negative}` : '');
          const ok = await copyText(text);
          if (ok) toast('已复制提示词', { kind: 'ok' });
          else toast('复制失败，请手动选择文本复制', { kind: 'danger' });
        },
      }));
      if (cv.negative) {
        body.append(h('div', { class: 'draft-block' },
          h('div', { class: 'draft-block-label' }, '负向词'),
          h('div', { class: 'draft-text' }, cv.negative)));
      }
      body.append(textEl, actions,
        h('div', { class: 'cp-actions' },
          h('button', { class: 'link-btn small', type: 'button', onclick: () => openVersionsModal() },
            `历史版本（${state.versions.length}）▾`),
        ),
        h('div', { class: 'rail-foot-note' }, '敲定版本不可修改；草稿不影响生成。'),
      );
    }
    card.append(body);
    return card;
  }

  function renderRail() {
    clear(railSlot);
    railSlot.append(renderCurrentPrompt());
    const panelEl = renderGenerationPanel({
      folderId,
      data: state.panel,
      versions: state.versions,
      currentVersion: state.currentVersion,
      defaultSelection: state.panel.default_selection,
      hasPriorGroups: state.groups.length > 0,
      successfulImagesCount: successfulImages().length,
      onSubmitted: handleGenerationSubmitted,
      onOpenBasedOnPicker: () => {
        openImagePickerDialog({
          folderId,
          onPick: (img) => {
            openBasedOnPanel({
              folderId, sourceImage: img, sourceImageId: img.id,
              onSubmitted: handleGenerationSubmitted,
            });
          },
        });
      },
    });
    railSlot.append(panelEl);
  }

  // ---------- 结果区 ----------
  function renderResults() {
    for (const d of resultsDisposers) { try { d(); } catch { /* ignore */ } }
    resultsDisposers = [];
    const rctx = { track: (fn) => { if (typeof fn === 'function') resultsDisposers.push(fn); } };
    clear(resultsRoot);

    const allItems = flattenAllItems();
    const goodCount = allItems.filter((it) => it.good && it.good.marked).length;
    const resultsCount = allItems.length;
    const finalizedCount = state.finalizedTotal ?? state.finalized.length;
    const pendingCount = state.pendingImages.length;

    const card = h('section', { class: 'results-card', 'aria-label': '生成结果' });
    const tabs = h('div', { class: 'tabs results-tabs', role: 'tablist', 'aria-label': '结果分类' });
    const tabDefs = [
      ['results', `结果 ${resultsCount}`],
      ['finalized', `定稿 ${finalizedCount}`],
      ['pending', `待主人看 ${pendingCount}`],
    ];
    for (const [key, label] of tabDefs) {
      const b = h('button', {
        class: `tab${state.activeTab === key ? ' active' : ''}`, type: 'button', role: 'tab',
        'aria-selected': state.activeTab === key ? 'true' : 'false',
        onclick: () => { state.activeTab = key; renderResults(); },
      }, label);
      tabs.append(b);
    }
    card.append(tabs);

    const panel = h('div', { class: 'results-panel', role: 'tabpanel' });
    if (state.activeTab === 'results') {
      const toolbar = h('div', { class: 'results-toolbar' });
      const onlyGoodCb = h('input', {
        type: 'checkbox', checked: state.onlyGood,
        onchange: (e) => { state.onlyGood = e.target.checked; renderResults(); },
      });
      appendChildren(toolbar, [
        goodCount > 0 ? chip(`不错 ${goodCount}`, 'ok') : null,
        h('label', { class: 'checkbox-row' }, onlyGoodCb, '只看不错'),
      ]);
      panel.append(toolbar);

      if (state.onlyGood && goodCount === 0) {
        panel.append(emptyState({
          title: '还没有标记「不错」的图片',
          desc: '在图卡上点「不错」即可标记。',
          iconName: 'check',
          actions: [{ label: '显示全部', onClick: () => { state.onlyGood = false; renderResults(); } }],
        }));
      } else if (!state.groups.length) {
        const hasVersion = !!state.currentVersion;
        panel.append(emptyState({
          title: '还没有生成结果',
          desc: hasVersion
            ? '在右侧选择模型和张数，点「生成」开始第 1 轮。'
            : '先和对话助手敲定提示词，再选择模型生成第一张图。',
          iconName: 'image',
        }));
      } else {
        const sourceLookup = new Map();
        for (const it of allItems) sourceLookup.set(Number(it.id), it);
        const listBox = h('div', { style: { display: 'flex', flexDirection: 'column', gap: '14px' } });
        for (const g of state.groups) {
          const detail = state.groupDetails.get(g.id) || { batches: [] };
          let groupItems = [];
          for (const b of detail.batches || []) for (const it of (b.items || [])) groupItems.push(it);
          if (state.onlyGood && !groupItems.some((it) => it.good && it.good.marked)) continue;
          listBox.append(renderRoundGroup({
            group: g,
            batches: detail.batches || [],
            sourceLookup,
            ctx: rctx,
            onlyGood: state.onlyGood,
            onGoodChanged: () => { renderResults(); },
          }));
        }
        panel.append(listBox);
      }
      panel.append(h('div', { class: 'visually-hidden', 'aria-live': 'polite' }, state.announcement || ''));
    } else if (state.activeTab === 'finalized') {
      panel.append(renderFinalizedTabContent({
        folderId,
        folderName: state.folder.name || '文件夹',
        items: state.finalized,
        total: state.finalizedTotal,
        ctx: rctx,
        onUnfinalized: (imageId) => {
          state.finalized = state.finalized.filter((it) => it.id !== imageId);
          state.finalizedTotal = Math.max(0, state.finalizedTotal - 1);
          for (const detail of state.groupDetails.values()) {
            for (const b of (detail.batches || [])) {
              for (const it of (b.items || [])) {
                if (it.id === imageId) it.finalized = null;
              }
            }
          }
          renderResults();
        },
      }));
    } else {
      panel.append(renderPendingTabContent({
        images: state.pendingImages,
        ctx: rctx,
        onChanged: (image, action) => {
          state.pendingImages = state.pendingImages.filter((it) => it.id !== image.id);
          if (action === 'seen') {
            for (const detail of state.groupDetails.values()) {
              for (const b of (detail.batches || [])) {
                for (const it of (b.items || [])) {
                  if (it.id === image.id) it.review = image.review || it.review;
                }
              }
            }
          }
          renderResults();
        },
      }));
    }
    card.append(panel);
    resultsRoot.append(card);
  }

  // ---------- 轮询与刷新 ----------
  function activeGroupIds() {
    const out = [];
    for (const g of state.groups) {
      const detail = state.groupDetails.get(g.id);
      let active = false;
      if (detail && Array.isArray(detail.batches) && detail.batches.length) {
        active = detail.batches.some((b) => {
          const gen = b.generation || {};
          if (gen.status === 'queued' || gen.status === 'running') return true;
          return (b.items || []).some((it) => it.status === 'queued' || it.status === 'running');
        });
      } else if (g.status === 'queued' || g.status === 'running') {
        active = true;
      }
      if (active) out.push(g.id);
    }
    return out;
  }

  async function reloadGroups() {
    const list = await api.get(`/api/wb/folders/${folderId}/generation-groups`, { query: { limit: 100 } });
    const nextGroups = (list && list.items) || [];
    const nextDetails = new Map();
    await Promise.all(nextGroups.map(async (g) => {
      try {
        const detail = await api.get(`/api/wb/generation-groups/${g.id}`);
        nextDetails.set(g.id, detail || {});
      } catch {
        nextDetails.set(g.id, { batches: [] });
      }
    }));
    if (!alive) return;
    state.groups = nextGroups;
    state.groupDetails.clear();
    for (const [k, v] of nextDetails) state.groupDetails.set(k, v);
  }

  async function reloadFinalized() {
    try {
      const res = await api.get(`/api/wb/folders/${folderId}/finalized`, { query: { limit: 200 } });
      state.finalized = (res && res.items) || [];
      state.finalizedTotal = (res && typeof res.total === 'number') ? res.total : state.finalized.length;
    } catch { /* ignore */ }
  }

  async function reloadPending() {
    try {
      const res = await api.get('/api/wb/review/pending', { query: { folder_id: folderId } });
      state.pendingImages = flattenPending(res);
    } catch { /* ignore */ }
  }

  function scrollToGroup(gid, seq) {
    setTimeout(() => {
      let target = seq ? document.getElementById(`round-${seq}`) : null;
      if (!target && gid) target = resultsRoot.querySelector(`[data-group-id="${gid}"]`);
      if (!target) return;
      target.scrollIntoView({ block: 'start', behavior: 'smooth' });
      target.classList.add('highlight');
      setTimeout(() => target.classList.remove('highlight'), 2200);
    }, 60);
  }

  async function handleGenerationSubmitted(group, res) {
    if (!alive) return;
    try {
      await reloadGroups();
      if (!alive) return;
      renderRail();
      renderResults();
    } catch (err) {
      toast(`刷新结果失败：${errorMessage(err)}`, { kind: 'danger' });
    }
    refreshFolderMeta();
    reloadPending();
    refreshReviewCount();
    if (group) scrollToGroup(group.id, group.seq_in_folder);
    ensurePolling();
  }

  function announce(text) {
    state.announcement = text;
    const live = resultsRoot.querySelector('[aria-live="polite"].visually-hidden');
    if (live) live.textContent = text;
  }

  function ensurePolling() {
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    if (!alive) return;
    if (!activeGroupIds().length) return;
    pollTimer = setTimeout(pollTick, 2000);
  }

  async function pollTick() {
    pollTimer = null;
    if (!alive) return;
    if (document.hidden) { ensurePolling(); return; }
    const active = activeGroupIds();
    if (!active.length) return;
    let changed = false;
    const finishedGroups = [];
    for (const gid of active) {
      try {
        const progress = await api.get(`/api/wb/generation-groups/${gid}/progress`);
        const detail = state.groupDetails.get(gid);
        const localSig = statusesSignature(detail).replace(/"id":/g, '');
        const remoteSig = progressSignature(progress);
        const sigChanged = JSON.stringify(detail && detail.batches ? detail.batches.map((b) => [
          b.generation && b.generation.id, b.generation && b.generation.status,
          (b.items || []).map((it) => [it.id, it.status]),
        ]) : []) !== remoteSig;
        if (progress.finished || sigChanged) {
          const fresh = await api.get(`/api/wb/generation-groups/${gid}`);
          state.groupDetails.set(gid, fresh || { batches: [] });
          if (fresh && fresh.group) {
            const idx = state.groups.findIndex((x) => x.id === gid);
            if (idx >= 0) state.groups[idx] = { ...state.groups[idx], ...fresh.group };
          }
          changed = true;
          if (progress.finished) {
            const g = state.groups.find((x) => x.id === gid);
            let succeeded = 0;
            for (const b of (fresh && fresh.batches) || []) {
              for (const it of (b.items || [])) if (it.status === 'succeeded') succeeded += 1;
            }
            finishedGroups.push({ gid, seq: g ? g.seq_in_folder : '?', succeeded });
          }
        }
        void localSig;
      } catch {
        // 下一次轮询继续
      }
    }
    if (!alive) return;
    if (changed) {
      renderResults();
    }
    if (finishedGroups.length) {
      const last = finishedGroups[0];
      state.announcement = `第 ${last.seq} 轮生成完成：成功 ${last.succeeded} 张`;
      const live = resultsRoot.querySelector('[aria-live="polite"].visually-hidden');
      if (live) live.textContent = state.announcement;
      refreshFolderMeta();
      await reloadFinalized();
      await reloadPending();
      refreshReviewCount();
      if (alive) { renderRail(); renderResults(); }
    }
    ensurePolling();
  }

  // ---------- 对话面板 ----------
  let highlightId = null;
  try {
    const stored = sessionStorage.getItem('wb.highlight_message');
    if (stored) {
      highlightId = stored;
      sessionStorage.removeItem('wb.highlight_message');
    }
  } catch { /* ignore */ }

  chatPanel = createChatPanel({
    folderId,
    initialMessages: messagesRes,
    versions: state.versions,
    currentVersion: state.currentVersion,
    annotationSeqMap: null,
    highlightMessageId: highlightId,
    onOpenVersions: () => openVersionsModal(),
    onFinalized: async (version, draft) => {
      if (!alive) return;
      try {
        const [vRes, pRes, fRes] = await Promise.all([
          api.get(`/api/wb/folders/${folderId}/versions`),
          api.get(`/api/wb/folders/${folderId}/generation-panel`),
          api.get(`/api/wb/folders/${folderId}`),
        ]);
        if (!alive) return;
        state.versions = (vRes && vRes.items) || state.versions;
        state.panel = pRes || state.panel;
        if (fRes && fRes.folder) state.folder = fRes.folder;
        state.currentVersion = (pRes && pRes.current_version) || state.currentVersion;
        if (chatPanel) {
          chatPanel.setVersions(state.versions);
          chatPanel.setCurrentVersion(state.currentVersion);
        }
        renderHeader();
        renderRail();
        renderResults();
      } catch (err) {
        toast(`刷新版本失败：${errorMessage(err)}`, { kind: 'danger' });
      }
      void version; void draft;
    },
  });
  chatSlot.append(chatPanel.el);

  // ---------- 选中条 ----------
  const selectionBar = renderSelectionBar({
    ctx,
    onChanged: async () => {
      await reloadGroups();
      await reloadFinalized();
      await reloadPending();
      if (!alive) return;
      renderRail();
      renderResults();
      refreshFolderMeta();
      refreshReviewCount();
    },
  });
  selectionRoot.append(selectionBar);

  renderHeader();
  renderRail();
  renderResults();

  if (location.hash) {
    const mRound = /^#round-(\d+)$/.exec(location.hash);
    const mGroup = /^#group-(\d+)$/.exec(location.hash);
    if (mRound) scrollToGroup(null, mRound[1]);
    else if (mGroup) scrollToGroup(mGroup[1], null);
  }
  ensurePolling();

  return null;
}
