// 搜索 `/search` 与全部图片 `/images`（同一组件）
import { api, errorMessage } from '../api.js';
import {
  h, btn, chip, clear, setPageTitle, errorState, emptyState, loadingBlock,
  openModal, debounce,
} from '../ui.js';
import { replaceUrl } from '../router.js';
import { renderImageCard, renderSnippet } from '../components/image-card.js';
import { renderSelectionBar } from '../components/selection-bar.js';
import {
  loadFilterMeta, renderSearchFilterControls, parseTagList, TAG_OPTIONS,
} from '../components/filters-bar.js';
import { getRecentFolder } from '../store.js';
import { openNameDialog } from '../components/entity-dialogs.js';
import { navigate } from '../router.js';

const MAX_LIMIT = 200;
const PAGE_SIZE = 30;

function activeFilterCount(q) {
  const tags = parseTagList(q.tag);
  return (q.project ? 1 : 0) + (q.folder ? 1 : 0) + (q.model ? 1 : 0) + (q.by ? 1 : 0)
    + (q.from || q.to ? 1 : 0) + tags.length;
}

function clearPatch() {
  return { q: '', project: '', folder: '', model: '', by: '', from: '', to: '', tag: '', sort: '' };
}

async function renderSearchLike(ctx) {
  const { container } = ctx;
  let alive = true;
  let viewDisposers = [];
  ctx.onCleanup(() => {
    alive = false;
    for (const d of viewDisposers) { try { d(); } catch { /* ignore */ } }
    viewDisposers = [];
  });

  const initialQuery = { ...(ctx.query || {}) };
  const state = {
    query: {
      q: initialQuery.q || '',
      project: initialQuery.project || '',
      folder: initialQuery.folder || '',
      model: initialQuery.model || '',
      tag: initialQuery.tag || '',
      by: initialQuery.by || '',
      from: initialQuery.from || '',
      to: initialQuery.to || '',
      sort: initialQuery.sort || '',
    },
    meta: { projects: [], models: [], initiators: ['主人'] },
    items: [],
    total: 0,
    hasMore: false,
    loading: true,
    loadingMore: false,
    error: '',
    metaError: '',
  };
  let requestSeq = 0;

  function isSearchMode() {
    return !!state.query.q;
  }

  function endpoint() {
    return isSearchMode() ? '/api/wb/search' : '/api/wb/images';
  }

  function titleFor() {
    return isSearchMode() ? '搜索' : '全部图片';
  }

  setPageTitle(titleFor());
  clear(container);
  container.append(loadingBlock('正在加载…'));

  // 先加载元数据
  try {
    state.meta = await loadFilterMeta();
  } catch (err) {
    state.metaError = errorMessage(err);
  }
  if (!alive) return null;

  const page = h('div', { class: 'page search-page' });
  const headEl = h('div', { class: 'search-head' });
  const searchInput = h('input', {
    class: 'input', type: 'search', placeholder: '搜索图片、提示词、批注…',
    'aria-label': '搜索图片、提示词、批注', value: state.query.q || '',
  });
  const clearInputBtn = h('button', {
    class: 'btn btn-ghost btn-icon btn-sm search-clear', type: 'button', 'aria-label': '清空关键词',
    title: '清空关键词', hidden: !state.query.q,
  }, h('span', { 'aria-hidden': 'true' }, '×'));
  const searchWrap = h('div', { class: 'search-input-wrap' }, searchInput, clearInputBtn);
  const filtersRoot = h('div', {});
  const summaryEl = h('div', {});
  const resultsEl = h('div', { class: 'results-area' });
  const selectionRoot = h('div', {});
  headEl.append(searchWrap, filtersRoot);
  page.append(headEl, summaryEl, resultsEl, selectionRoot);
  clear(container);
  container.append(page);

  const selectionBar = renderSelectionBar({
    ctx,
    onChanged: async () => {
      const limit = Math.min(MAX_LIMIT, Math.max(PAGE_SIZE, state.items.length));
      await fetchResults(true, limit);
    },
  });
  selectionRoot.append(selectionBar);

  function updateInputClear() {
    clearInputBtn.hidden = !searchInput.value;
  }

  function syncSearchEvent() {
    window.dispatchEvent(new CustomEvent('wb:search-q', { detail: { q: state.query.q || '' } }));
  }

  function buildUrl() {
    const q = state.query;
    const params = new URLSearchParams();
    for (const key of ['q', 'project', 'folder', 'model', 'tag', 'by', 'from', 'to', 'sort']) {
      if (q[key]) params.set(key, q[key]);
    }
    const qs = params.toString();
    const path = q.q ? '/search' : '/images';
    return qs ? `${path}?${qs}` : path;
  }

  function applyQuery(patch) {
    const next = { ...state.query, ...patch };
    for (const [k, v] of Object.entries(next)) {
      if (v === undefined || v === null || v === '') delete next[k];
    }
    state.query = { q: next.q || '', project: next.project || '', folder: next.folder || '', model: next.model || '', tag: next.tag || '', by: next.by || '', from: next.from || '', to: next.to || '', sort: next.sort || '' };
    replaceUrl(buildUrl());
    setPageTitle(titleFor());
    searchInput.value = state.query.q;
    updateInputClear();
    syncSearchEvent();
    rebuildHead();
    fetchResults(true);
  }

  async function fetchResults(reset = false, limitOverride = null) {
    const seq = ++requestSeq;
    const limit = limitOverride || PAGE_SIZE;
    const offset = reset ? 0 : state.items.length;
    if (reset) {
      state.loading = true;
      state.error = '';
      renderSummary();
      renderResults();
    } else {
      state.loadingMore = true;
      renderLoadMore();
    }
    const q = state.query;
    const params = { limit, offset };
    if (q.q) params.q = q.q;
    if (q.project) params.project = q.project;
    if (q.folder) params.folder = q.folder;
    if (q.model) params.model = q.model;
    if (q.tag) params.tag = q.tag;
    if (q.by) params.by = q.by;
    if (q.from) params.from = q.from;
    if (q.to) params.to = q.to;
    if (q.sort) params.sort = q.sort;
    try {
      const data = await api.get(endpoint(), { query: params });
      if (!alive || seq !== requestSeq) return;
      const newItems = Array.isArray(data.items) ? data.items : [];
      if (reset) {
        state.items = newItems;
      } else {
        const seen = new Set(state.items.map((it) => it.id));
        for (const it of newItems) {
          if (!seen.has(it.id)) { seen.add(it.id); state.items.push(it); }
        }
      }
      state.total = typeof data.total === 'number' ? data.total : state.items.length;
      state.hasMore = !!data.has_more;
      state.loading = false;
      state.loadingMore = false;
      state.error = '';
    } catch (err) {
      if (!alive || seq !== requestSeq) return;
      state.loading = false;
      state.loadingMore = false;
      state.error = errorMessage(err);
      if (reset) { state.items = []; state.total = 0; state.hasMore = false; }
    }
    renderSummary();
    renderResults();
  }

  function rebuildHead() {
    const q = state.query;
    const tags = parseTagList(q.tag);
    const count = activeFilterCount(q);
    const toggleBtn = h('button', {
      class: 'btn btn-secondary btn-sm filters-toggle', type: 'button',
      onclick: () => openMobileFilterSheet(),
    }, `筛选（${count}）`);
    const desktopControls = renderSearchFilterControls({
      meta: state.meta, query: q, onChange: (patch) => applyQuery(patch),
      includeSort: true, idPrefix: 'flt', vertical: false,
    });
    const headRow = h('div', { class: 'search-head-row', style: { display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' } },
      toggleBtn,
    );
    // 标题行
    const titleRow = h('div', { style: { display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' } },
      h('h1', { class: 'page-title' }, titleFor()),
      q.q ? h('span', { class: 'muted small' }, `关键词：${q.q}`) : null,
    );
    clear(filtersRoot);
    filtersRoot.append(titleRow, h('div', { style: { height: '8px' } }), desktopControls, headRow);
    void tags;
  }

  function openMobileFilterSheet() {
    const draft = { ...state.query };
    const body = h('div', { class: 'filter-sheet-fields' });
    function draw() {
      clear(body);
      body.append(renderSearchFilterControls({
        meta: state.meta, query: draft,
        onChange: (patch) => {
          Object.assign(draft, patch);
          for (const [k, v] of Object.entries(draft)) if (!v) delete draft[k];
          draw();
        },
        includeSort: true, idPrefix: 'mflt', vertical: true,
      }));
    }
    draw();
    const applyBtn = btn('应用', {
      kind: 'primary',
      onClick: () => {
        const patch = {};
        for (const key of ['q', 'project', 'folder', 'model', 'tag', 'by', 'from', 'to', 'sort']) {
          patch[key] = draft[key] || '';
        }
        applyQuery(patch);
        modal.close(null);
      },
    });
    const clearBtn = btn('清空', { kind: 'secondary', onClick: () => { for (const key of Object.keys(draft)) draft[key] = ''; draw(); } });
    const modal = openModal({
      title: '筛选', size: 'md', content: body,
      footer: [clearBtn, applyBtn],
    });
  }

  function activeChips() {
    const q = state.query;
    const tags = parseTagList(q.tag);
    const chipsOut = [];
    if (q.q) chipsOut.push({ label: `关键词：${q.q}`, patch: { q: '' } });
    if (q.project) {
      const p = state.meta.projects.find((x) => String(x.id) === String(q.project));
      chipsOut.push({ label: `项目：${p ? p.name : q.project}`, patch: { project: '', folder: '' } });
    }
    if (q.folder) {
      let fname = q.folder;
      for (const p of state.meta.projects) {
        const f = p.folders.find((x) => String(x.id) === String(q.folder));
        if (f) { fname = f.name; break; }
      }
      chipsOut.push({ label: `文件夹：${fname}`, patch: { folder: '' } });
    }
    if (q.model) {
      const m = state.meta.models.find((x) => String(x.key) === String(q.model));
      chipsOut.push({ label: `模型：${m ? m.label : q.model}`, patch: { model: '' } });
    }
    for (const t of tags) {
      const opt = TAG_OPTIONS.find(([k]) => k === t);
      const rest = tags.filter((x) => x !== t);
      chipsOut.push({ label: `标记：${opt ? opt[1] : t}`, patch: { tag: rest.join(',') } });
    }
    if (q.by) chipsOut.push({ label: `发起方：${q.by}`, patch: { by: '' } });
    if (q.from || q.to) chipsOut.push({ label: `时间：${q.from || '…'} 至 ${q.to || '…'}`, patch: { from: '', to: '' } });
    return chipsOut;
  }

  function renderSummary() {
    clear(summaryEl);
    if (state.loading) {
      summaryEl.append(h('div', { class: 'skeleton skeleton-line', style: { maxWidth: '180px' }, 'aria-hidden': 'true' }));
      return;
    }
    if (state.error) return;
    const chipsList = activeChips();
    const row = h('div', { class: 'result-summary' },
      h('span', {}, `找到 ${state.total} 张图片`),
      chipsList.length ? h('div', { class: 'active-filters' },
        chipsList.map((c) => h('span', { class: 'active-chip' },
          c.label,
          h('button', {
            type: 'button', 'aria-label': `移除筛选：${c.label}`,
            onclick: () => applyQuery(c.patch),
          }, '×'),
        )),
      ) : null,
    );
    summaryEl.append(row);
  }

  function hasAnyFilter() {
    return Object.values(state.query).some((v) => v);
  }

  function renderEmptyOrGrid() {
    if (state.error) {
      clear(resultsEl);
      resultsEl.append(errorState({
        title: isSearchMode() ? `搜索失败：${state.error}` : '图片列表加载失败',
        message: isSearchMode() ? '' : state.error,
        onRetry: () => fetchResults(true),
      }));
      return;
    }
    if (state.loading) {
      clear(resultsEl);
      resultsEl.append(h('div', { class: 'skeleton-grid', 'aria-busy': 'true', 'aria-label': '加载中' },
        Array.from({ length: 8 }, () => h('div', { class: 'skeleton skeleton-card-img' }))));
      return;
    }
    if (!state.items.length) {
      clear(resultsEl);
      const tags = parseTagList(state.query.tag);
      const onlyUnclassified = tags.length === 1 && tags[0] === 'unclassified'
        && !state.query.q && !state.query.project && !state.query.folder
        && !state.query.model && !state.query.by && !state.query.from && !state.query.to;
      if (onlyUnclassified) {
        resultsEl.append(emptyState({
          title: '没有未归类的图片',
          desc: '删除文件夹后，其中的图片会出现在这里。',
          iconName: 'image',
        }));
      } else if (hasAnyFilter()) {
        resultsEl.append(emptyState({
          title: '没有找到匹配的图片',
          desc: '试试换一个关键词，或少选几个筛选条件。',
          iconName: 'search',
          actions: [{ label: '清空关键词与筛选', onClick: () => applyQuery(clearPatch()) }],
        }));
      } else {
        const actions = [];
        if (!state.meta.projects.length) {
          actions.push({
            label: '去新建项目', primary: true,
            onClick: () => openNameDialog({
              kind: 'project', mode: 'create',
              onDone: (project) => navigate(`/p/${project.id}`),
            }),
          });
        } else {
          const recent = getRecentFolder();
          if (recent) actions.push({ label: '打开最近的文件夹', primary: true, onClick: () => navigate(`/p/${recent.projectId}/f/${recent.folderId}`) });
        }
        resultsEl.append(emptyState({
          title: '还没有图片',
          desc: '进入一个文件夹，和对话助手敲定提示词后生成第一张图。',
          iconName: 'image',
          actions,
        }));
      }
      return;
    }
    // 清理上一轮订阅
    for (const d of viewDisposers) { try { d(); } catch { /* ignore */ } }
    viewDisposers = [];
    const rctx = { track: (fn) => { if (typeof fn === 'function') viewDisposers.push(fn); } };
    clear(resultsEl);
    const grid = h('div', { class: 'image-grid' });
    for (const item of state.items) {
      let extraBody = null;
      if (Array.isArray(item.snippets) && item.snippets.length) {
        extraBody = h('div', { class: 'chip-row', style: { flexDirection: 'column', alignItems: 'stretch', gap: '4px' } },
          item.snippets.slice(0, 2).map((sn) => renderSnippet(sn, state.query.q || '')));
      }
      grid.append(renderImageCard(item, {
        ctx: rctx, extraBody, query: state.query.q || '',
        onGoodChanged: () => { renderSummary(); },
      }));
    }
    resultsEl.append(grid);
    renderLoadMore();
  }

  function renderLoadMore() {
    const existing = resultsEl.querySelector('.load-more-row');
    if (existing) existing.remove();
    if (state.loading || state.error || !state.items.length) return;
    const row = h('div', { class: 'load-more-row' });
    if (state.hasMore) {
      row.append(
        btn(state.loadingMore ? '加载中…' : '加载更多', {
          kind: 'secondary', busy: state.loadingMore, disabled: state.loadingMore,
          onClick: () => fetchResults(false),
        }),
        h('span', { class: 'load-more-status' }, `已显示 ${state.items.length} / ${state.total} 条`),
      );
    } else if (state.total > PAGE_SIZE) {
      row.append(h('span', { class: 'load-more-status' }, `已显示 ${state.items.length} / ${state.total} 条`));
    }
    if (row.firstChild) resultsEl.append(row);
  }

  function renderResults() {
    renderEmptyOrGrid();
  }

  // 绑定搜索框
  searchInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      applyQuery({ q: searchInput.value.trim() });
    }
  });
  searchInput.addEventListener('input', updateInputClear);
  clearInputBtn.addEventListener('click', () => {
    searchInput.value = '';
    updateInputClear();
    applyQuery({ q: '' });
  });

  rebuildHead();
  updateInputClear();
  await fetchResults(true);
  if (!alive) return null;
  renderSummary();
  renderResults();
  return null;
}

export async function render(ctx) {
  return renderSearchLike(ctx);
}

export async function renderImages(ctx) {
  return renderSearchLike(ctx);
}
