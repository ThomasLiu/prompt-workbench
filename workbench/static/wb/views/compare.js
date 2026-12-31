// 对比视图 `/compare?images=…`：全宽多卡同屏、批注画布、加选、交给 bot 优化提示词
import { api, errorMessage } from '../api.js';
import {
  h, btn, chip, toast, clear, setPageTitle, emptyState, errorState, loadingBlock,
  openModal, fmtShort, singleCostText, initiatorIsBot, originChip, itemStatusChip,
  copyText, absUrl, icon, debounce,
} from '../ui.js';
import { navigate, replaceUrl } from '../router.js';
import { setCompareIds, getCompareIds } from '../store.js';
import { renderAnnotCanvas, annotationTextEditor } from '../components/annotation-canvas.js';
import { openCompareSendDialog } from '../components/confirm-send.js';
import { loadFilterMeta } from '../components/filters-bar.js';

function parseIds(raw) {
  const out = [];
  const seen = new Set();
  for (const part of String(raw || '').split(',')) {
    const token = part.trim();
    if (!token || seen.has(token)) continue;
    seen.add(token);
    out.push(token);
  }
  return out;
}

function toIntIds(tokens) {
  const out = [];
  for (const t of tokens) {
    const n = Number(t);
    if (Number.isInteger(n) && n > 0 && !out.includes(n)) out.push(n);
  }
  return out;
}

function nextSeq(annotations) {
  return annotations.reduce((m, a) => Math.max(m, Number(a.seq) || 0), 0) + 1;
}

function modelOf(image) {
  return image.model_display_name || image.model_key || '模型';
}

export async function render(ctx) {
  const { container, query } = ctx;
  let alive = true;
  ctx.onCleanup(() => { alive = false; });
  setPageTitle('对比');
  clear(container);
  container.append(loadingBlock('正在加载对比图片…'));

  let ids = parseIds(query.images);
  const rawIds = String(query.images || '');
  if (ids.length) {
    const canonicalRaw = ids.join(',');
    if (canonicalRaw !== rawIds) replaceUrl(`/compare?images=${canonicalRaw}`);
  }
  const invalidTokens = ids.filter((t) => !/^\d+$/.test(t) || Number(t) <= 0);
  const intIds = toIntIds(ids);
  setCompareIds(intIds);
  if (!ids.length) setCompareIds([], { silent: true });

  const state = {
    ids: ids.slice(),
    cards: new Map(),
    missing: [],
    invalidTokens: invalidTokens.slice(),
    assistantName: null,
    meta: null,
    loading: true,
    loadError: '',
  };
  let batchMissing = [];
  const page = h('div', { class: 'page compare-page' });
  const headEl = h('div', { class: 'compare-head' });
  const bannersEl = h('div', { class: 'compare-banners' });
  const contentEl = h('div', { class: 'compare-content' });
  page.append(headEl, bannersEl, contentEl);
  // 保留 loading 骨架，数据到了再替换
  const rootFragmentReady = false;
  void rootFragmentReady;

  let urlInput = null;

  function fullUrl() {
    const qs = state.ids.length ? `?images=${state.ids.join(',')}` : '';
    return absUrl(`/compare${qs}`);
  }

  function syncUrl() {
    const qs = state.ids.length ? `?images=${state.ids.join(',')}` : '';
    replaceUrl(`/compare${qs}`);
    setCompareIds(toIntIds(state.ids));
    if (urlInput) {
      urlInput.value = fullUrl();
      urlInput.title = fullUrl();
    }
    updateHeader();
  }

  async function reloadBatch() {
    const ints = toIntIds(state.ids);
    if (!ints.length) {
      state.cards.clear();
      batchMissing = [];
      return;
    }
    const data = await api.get('/api/wb/images/batch', { query: { ids: ints.join(',') } });
    const items = (data && data.items) || [];
    batchMissing = (data && data.missing) || [];
    const newCards = new Map();
    for (const it of items) newCards.set(String(it.id), it);
    for (const [id, cs] of state.cards) {
      // 保留已有卡片的批注与编辑状态
      const fresh = newCards.get(id);
      if (fresh) {
        cs.image = { ...cs.image, ...fresh };
        newCards.set(id, cs);
      }
    }
    // 新图补批注
    const freshItems = items.filter((it) => !state.cards.has(String(it.id)));
    await Promise.all(freshItems.map(async (it) => {
      let anns = [];
      try {
        const r = await api.get(`/api/wb/images/${it.id}/annotations`);
        anns = (r && r.items) || [];
      } catch { anns = []; }
      newCards.set(String(it.id), {
        image: it, annotations: anns, included: true,
        mode: 'none', selectedAnnId: null, draft: null, editingAnnId: null, editText: '', deletingAnnId: null,
        canvas: null,
      });
    }));
    state.cards = newCards;
  }

  function missingCount() {
    return batchMissing.length + state.invalidTokens.length;
  }

  function orderedCards() {
    const out = [];
    for (const id of state.ids) {
      const cs = state.cards.get(String(id));
      if (cs) out.push(cs);
    }
    return out;
  }

  function updateHeader() {
    if (!headEl.firstChild) return;
    const title = headEl.querySelector('.compare-title');
    const items = orderedCards();
    if (title) title.textContent = `对比（${items.length}）`;
    if (urlInput) { urlInput.value = fullUrl(); urlInput.title = fullUrl(); }
  }

  async function copyCompareLink() {
    const ok = await copyText(fullUrl());
    if (ok) toast('已复制对比链接', { kind: 'ok' });
    else toast('复制失败，请手动复制地址栏链接', { kind: 'danger' });
  }

  async function openAddDialog() {
    if (!state.meta) {
      try { state.meta = await loadFilterMeta(); } catch { state.meta = { projects: [], models: [], initiators: [] }; }
    }
    const filters = { q: '', project: '', model: '' };
    const body = h('div', {});
    const searchInput = h('input', {
      class: 'input', type: 'search', placeholder: '搜索图片、提示词、批注…', 'aria-label': '搜索图片',
    });
    const projectSel = h('select', { class: 'select', 'aria-label': '项目筛选' });
    projectSel.append(h('option', { value: '' }, '全部项目'));
    for (const p of state.meta.projects) projectSel.append(h('option', { value: String(p.id) }, p.name));
    const modelSel = h('select', { class: 'select', 'aria-label': '模型筛选' });
    modelSel.append(h('option', { value: '' }, '全部模型'));
    for (const m of state.meta.models) modelSel.append(h('option', { value: m.key }, m.label));
    const listBox = h('div', {});
    const countEl = h('span', { class: 'small muted' });

    async function addFromSearch(item) {
      const id = String(item.id);
      if (state.cards.has(id) || state.ids.includes(id)) return;
      try {
        let anns = [];
        try {
          const r = await api.get(`/api/wb/images/${item.id}/annotations`);
          anns = (r && r.items) || [];
        } catch { anns = []; }
        state.ids.push(id);
        state.cards.set(id, {
          image: item, annotations: anns, included: true,
          mode: 'none', selectedAnnId: null, draft: null, editingAnnId: null, editText: '', deletingAnnId: null,
          canvas: null,
        });
        syncUrl();
        renderContent();
        rowRefreshers.forEach((fn) => fn());
        updateCount();
      } catch (err) {
        toast(`加入对比失败：${errorMessage(err)}`, { kind: 'danger' });
      }
    }

    const rowRefreshers = [];
    function renderList(items) {
      clear(listBox);
      rowRefreshers.length = 0;
      const succeeded = items.filter((it) => it.status === 'succeeded');
      if (!succeeded.length) {
        listBox.append(h('div', { class: 'empty-state' },
          h('div', { class: 'empty-title' }, '没有找到匹配的图片'),
          h('div', { class: 'empty-desc' }, '试试换一个关键词，或调整项目/模型筛选。')));
        return;
      }
      const grid = h('div', { class: 'based-on-picker-grid' });
      for (const item of succeeded) {
        const modelName = modelOf(item);
        const idx = item.idx || 1;
        const input = h('input', { type: 'checkbox' });
        const stateChip = h('span', {});
        function refreshRow() {
          const inCompare = state.ids.includes(String(item.id));
          input.checked = inCompare;
          input.disabled = inCompare;
          clear(stateChip);
          if (inCompare) stateChip.append(chip('已在对比', 'accent'));
        }
        input.addEventListener('change', () => {
          if (input.checked) addFromSearch(item);
        });
        rowRefreshers.push(refreshRow);
        refreshRow();
        grid.append(h('label', { class: 'based-on-pick', style: { cursor: 'pointer' } },
          item.image_url ? h('img', { src: item.image_url, alt: `${modelName} 第 ${idx} 张`, loading: 'lazy' }) : h('div', { class: 'skeleton', style: { aspectRatio: '1 / 1' } }),
          h('span', { style: { display: 'flex', alignItems: 'center', gap: '5px' } }, input, `${modelName} · 第 ${idx} 张`),
          stateChip,
        ));
      }
      listBox.append(grid);
    }

    async function loadList() {
      clear(listBox);
      listBox.append(h('div', { class: 'empty-desc', style: { padding: '12px' } }, '正在加载…'));
      try {
        const data = await api.get('/api/wb/images', {
          query: { q: filters.q || undefined, project: filters.project || undefined, model: filters.model || undefined, limit: 60 },
        });
        if (!modal) return;
        renderList((data && data.items) || []);
      } catch (err) {
        clear(listBox);
        listBox.append(h('div', { class: 'danger-block' }, `加载失败：${errorMessage(err)}`));
      }
    }

    const debouncedLoad = debounce(loadList, 280);
    searchInput.addEventListener('input', () => { filters.q = searchInput.value.trim(); debouncedLoad(); });
    projectSel.addEventListener('change', () => { filters.project = projectSel.value; loadList(); });
    modelSel.addEventListener('change', () => { filters.model = modelSel.value; loadList(); });

    body.append(
      h('div', { class: 'form-grid' },
        searchInput,
        h('div', { class: 'form-row' }, projectSel, modelSel),
        listBox,
      ),
    );
    const doneBtn = btn('完成', { kind: 'primary', onClick: () => modal.close(null) });
    const modal = openModal({
      title: '加选图片', size: 'lg', content: body,
      footer: [countEl, doneBtn],
      initialFocus: searchInput,
    });
    const updateCount = () => { countEl.textContent = `已选 ${state.ids.filter((id) => state.cards.has(String(id))).length} 张`; };
    updateCount();
    loadList();
  }

  // ---------- 单卡渲染 ----------
  function renderCard(cs, index) {
    const image = cs.image;
    const modelName = modelOf(image);
    const idx = image.idx || 1;
    const card = h('article', {
      class: 'compare-card', role: 'listitem',
      'aria-label': `图片 ${index + 1}：${modelName} 第 ${idx} 张`,
      dataset: { imageId: String(image.id) },
    });

    const includeCb = h('input', {
      type: 'checkbox', checked: !!cs.included,
      'aria-label': `包含在评审请求：${modelName} 第 ${idx} 张`,
      onchange: (e) => { cs.included = e.target.checked; },
    });
    const removeBtn = h('button', {
      class: 'btn btn-ghost btn-icon btn-sm', type: 'button',
      'aria-label': `从对比移除：${modelName} 第 ${idx} 张`, title: '从对比移除',
      onclick: () => removeCard(cs),
    }, icon('x', 16));

    card.append(h('div', { class: 'compare-card-head' },
      h('span', { class: 'compare-card-title' }, `图片 ${index + 1}`),
      h('label', { class: 'checkbox-row', style: { minHeight: 'auto' } }, includeCb, h('span', { class: 'small' }, '包含在评审请求')),
      removeBtn,
    ));

    // 画布
    const canvasWrap = h('div', { class: 'compare-card-img-wrap' });
    const annsForCanvas = cs.annotations.slice();
    if (cs.draft) {
      annsForCanvas.push({
        id: 'tmp-draft', seq: cs.draft.seq, shape: cs.draft.shape, geometry: cs.draft.geometry, text: '', temp: true,
      });
    }
    const canvas = renderAnnotCanvas({
      image: { image_url: image.image_url, model_display_name: modelName, idx, id: image.id },
      annotations: annsForCanvas,
      interactive: !cs.draft,
      mode: cs.draft ? 'none' : cs.mode,
      selectedId: cs.draft ? 'tmp-draft' : cs.selectedAnnId,
      compact: false,
      onDrawEnd: (shape, geometry) => {
        cs.mode = 'none';
        cs.draft = { shape, geometry, seq: nextSeq(cs.annotations) };
        renderContent();
      },
      onTooSmall: () => toast('区域太小了，请重新画', { kind: 'warn' }),
      onSelect: (ann) => {
        if (ann.temp) return;
        cs.selectedAnnId = ann.id;
        if (cs.canvas) cs.canvas.setSelected(ann.id);
        const cardEl = contentEl.querySelector(`.compare-card[data-image-id="${image.id}"]`);
        if (cardEl) {
          cardEl.querySelectorAll('.annot-item').forEach((el) => {
            el.classList.toggle('selected', Number(el.dataset.annId) === Number(ann.id));
          });
        }
      },
    });
    cs.canvas = canvas;
    canvasWrap.append(canvas.el);
    card.append(canvasWrap);

    // 批注工具条
    const toolbar = h('div', { class: 'annot-toolbar' },
      h('span', { class: 'annot-toolbar-label' }, '添加批注：'),
    );
    const seg = h('div', { class: 'segmented', role: 'group', 'aria-label': '添加批注工具' });
    const mk = (mode, label) => h('button', {
      type: 'button',
      'aria-pressed': (!cs.draft && cs.mode === mode) ? 'true' : 'false',
      disabled: !!cs.draft,
      title: cs.draft ? '请先保存或取消当前批注' : '',
      onclick: () => {
        cs.mode = cs.mode === mode ? 'none' : mode;
        renderContent();
      },
    }, label);
    seg.append(mk('rect', '▭ 框选'), mk('path', '✎ 圈画'));
    toolbar.append(seg);
    if (cs.mode !== 'none' && !cs.draft) {
      toolbar.append(btn('取消', { kind: 'ghost', size: 'sm', onclick: () => { cs.mode = 'none'; renderContent(); } }));
    }
    card.append(toolbar);

    // 草稿文字编辑区
    if (cs.draft) {
      const editor = annotationTextEditor({
        initial: '',
        saveLabel: '保存批注',
        onSave: async (text) => {
          try {
            const res = await api.post(`/api/wb/images/${image.id}/annotations`, {
              shape: cs.draft.shape, geometry: cs.draft.geometry, text,
            });
            const ann = res && res.annotation;
            if (ann) cs.annotations = [...cs.annotations, ann].sort((a, b) => (a.seq || 0) - (b.seq || 0));
            cs.image.annotation_count = cs.annotations.length;
            cs.draft = null;
            cs.mode = 'none';
            toast(`批注 ${ann ? ann.seq : ''} 已保存。需要时点「交给 bot 优化提示词」发送。`, { kind: 'ok' });
            renderContent();
          } catch (err) {
            throw new Error(errorMessage(err));
          }
        },
        onCancel: () => { cs.draft = null; cs.mode = 'none'; renderContent(); },
      });
      card.append(editor.el);
    }

    // 元信息
    const promptLabel = image.prompt_source === 'bot_draft'
      ? 'bot 草稿'
      : `提示词 ${image.prompt_version_label || ''}`.trim();
    const meta = h('div', { class: 'compare-meta' },
      h('div', { class: 'compare-meta-line' },
        h('strong', {}, `${modelName} · ${promptLabel}`),
        image.prompt_source === 'bot_draft' ? chip('bot 草稿', 'warn') : null,
        initiatorIsBot(image.initiator) ? chip(`发起方：${image.initiator.name}`, 'bot') : null,
      ),
      h('div', { class: 'compare-meta-line muted-line' }, `花费 ${singleCostText(image)}`),
      h('div', { class: 'chip-row' },
        image.good && image.good.marked ? chip('不错', 'ok') : null,
        image.finalized ? chip('定稿', 'accent') : null,
        image.review && image.review.state === 'pending_owner' ? chip('待主人看', 'warn') : null,
        image.review && image.review.state === 'seen' ? chip('已看', 'neutral') : null,
        image.review && image.review.state === 'returned' ? chip('已退回', 'danger') : null,
      ),
      h('div', { class: 'compare-meta-line muted-line' },
        image.folder && image.project
          ? h('span', { title: `${image.project.name} / ${image.folder.name}` },
            '所属：',
            h('a', { href: `/p/${image.project.id}`, 'data-link': '' }, image.project.name),
            ' / ',
            h('a', { href: `/p/${image.project.id}/f/${image.folder.id}`, 'data-link': '' }, image.folder.name))
          : h('span', { class: 'chip-row' }, '所属：', chip('未归类', 'warn')),
      ),
    );
    card.append(meta);

    // 批注区
    card.append(renderCompareAnnotations(cs));
    return card;
  }

  function renderCompareAnnotations(cs) {
    const image = cs.image;
    const modelName = modelOf(image);
    const idx = image.idx || 1;
    const list = [...cs.annotations].sort((a, b) => (a.seq || 0) - (b.seq || 0));
    const area = h('div', { class: 'compare-annot-area' });
    area.append(h('div', { class: 'compare-annot-title' }, `批注 ${list.length}`));
    if (!list.length) {
      area.append(h('div', { class: 'compare-annot-empty' }, '还没有批注'));
    }
    for (const ann of list) {
      const isSelected = Number(ann.id) === Number(cs.selectedAnnId);
      const isEditing = Number(cs.editingAnnId) === Number(ann.id);
      const isDeleting = Number(cs.deletingAnnId) === Number(ann.id);
      const item = h('div', {
        class: `annot-item${isSelected ? ' selected' : ''}`, dataset: { annId: String(ann.id) },
        onclick: (e) => {
          if (e.target.closest('button, textarea, label')) return;
          cs.selectedAnnId = ann.id;
          if (cs.canvas) cs.canvas.setSelected(ann.id);
          const cardEl = contentEl.querySelector(`.compare-card[data-image-id="${image.id}"]`);
          if (cardEl) cardEl.querySelectorAll('.annot-item').forEach((el) => el.classList.toggle('selected', Number(el.dataset.annId) === Number(ann.id)));
        },
      });
      if (isEditing) {
        const editor = annotationTextEditor({
          initial: cs.editText || ann.text || '',
          saveLabel: '保存',
          onSave: async (text) => {
            try {
              const res = await api.patch(`/api/wb/annotations/${ann.id}`, { text });
              if (res && res.annotation) {
                cs.annotations = cs.annotations.map((a) => (a.id === ann.id ? res.annotation : a));
              } else ann.text = text;
              cs.editingAnnId = null;
              cs.editText = '';
              toast('批注已更新', { kind: 'ok' });
              renderContent();
            } catch (err) {
              throw new Error(errorMessage(err));
            }
          },
          onCancel: () => { cs.editingAnnId = null; cs.editText = ''; renderContent(); },
          onInput: (val) => { cs.editText = val; },
        });
        item.append(editor.el);
      } else {
        item.append(
          h('div', { class: 'annot-item-head' },
            h('span', { class: 'seq-badge sm' }, String(ann.seq)),
            h('span', { class: 'annot-text' }, ann.text || ''),
          ),
          h('div', { class: 'annot-meta' },
            `${ann.author || '主人'} · 创建 ${fmtShort(ann.created_at)}${ann.updated_at && ann.updated_at !== ann.created_at ? ` · 更新 ${fmtShort(ann.updated_at)}` : ''}`),
          h('div', { class: 'annot-actions' },
            btn('编辑', {
              kind: 'ghost', size: 'sm',
              onClick: () => { cs.editingAnnId = ann.id; cs.editText = ann.text || ''; cs.deletingAnnId = null; renderContent(); },
            }),
            btn('删除', { kind: 'ghost', size: 'sm', onClick: () => { cs.deletingAnnId = ann.id; renderContent(); } }),
          ),
        );
        if (isDeleting) {
          item.append(h('div', { class: 'inline-confirm' },
            h('span', {}, '删除这条批注？'),
            btn('取消', { kind: 'secondary', size: 'sm', onClick: () => { cs.deletingAnnId = null; renderContent(); } }),
            btn('删除', {
              kind: 'danger', size: 'sm',
              onClick: async () => {
                try {
                  if (ann.id !== undefined) await api.del(`/api/wb/annotations/${ann.id}`);
                  cs.annotations = cs.annotations.filter((a) => a.id !== ann.id);
                  cs.image.annotation_count = cs.annotations.length;
                  if (Number(cs.selectedAnnId) === Number(ann.id)) cs.selectedAnnId = null;
                  cs.deletingAnnId = null;
                  toast('批注已删除', { kind: 'ok' });
                  renderContent();
                } catch (err) {
                  toast(`删除失败：${errorMessage(err)}`, { kind: 'danger' });
                  renderContent();
                }
              },
            }),
          ));
        }
      }
      area.append(item);
    }
    area.append(h('div', {},
      btn('＋ 添加批注', {
        kind: 'secondary', size: 'sm', disabled: !!cs.draft,
        title: cs.draft ? '请先保存或取消当前批注' : '',
        onClick: () => { cs.mode = 'rect'; renderContent(); },
      })));
    void modelName; void idx;
    return area;
  }

  function removeCard(cs) {
    const id = String(cs.image.id);
    state.ids = state.ids.filter((x) => x !== id);
    state.cards.delete(id);
    if (state.invalidTokens.length) {
      // 无效 id 保留在 URL 上会继续提示；移除卡片时保持其它 id 不变
    }
    batchMissing = batchMissing.filter((m) => String(m) !== id);
    syncUrl();
    renderContent();
  }

  function clearAll() {
    state.ids = [];
    state.cards.clear();
    batchMissing = [];
    syncUrl();
    renderContent();
  }

  function renderHeader() {
    clear(headEl);
    const items = orderedCards();
    urlInput = h('input', {
      class: 'compare-url', type: 'text', readonly: '', value: fullUrl(),
      'aria-label': '对比链接', title: fullUrl(),
      onclick: (e) => e.target.select(),
    });
    headEl.append(
      h('div', { class: 'compare-title' }, `对比（${items.length}）`),
      urlInput,
      btn('复制链接', { kind: 'secondary', size: 'sm', onClick: () => copyCompareLink() }),
      h('div', { class: 'compare-actions' },
        btn('＋ 加选图片', { kind: 'secondary', size: 'sm', onClick: () => openAddDialog() }),
        btn('清空', { kind: 'ghost', size: 'sm', disabled: !state.ids.length, onClick: () => clearAll() }),
        btn('交给 bot 优化提示词', { kind: 'primary', size: 'sm', onClick: () => openSendDialog() }),
      ),
    );
  }

  function openSendDialog() {
    const cards = orderedCards().map((cs) => ({
      image: cs.image,
      annotations: cs.annotations,
      included: cs.included,
      folder: cs.image.folder,
    }));
    openCompareSendDialog({
      cards,
      assistantName: state.assistantName,
      onSent: () => { /* 停留在对比页，toast 已提示 */ },
    });
  }

  function renderBanners() {
    clear(bannersEl);
    if (state.loadError) {
      bannersEl.append(h('div', { class: 'banner banner-danger', role: 'alert' },
        h('div', { class: 'banner-body' }, `对比加载失败：${state.loadError}`),
        h('div', { class: 'banner-actions' },
          btn('重试', { kind: 'secondary', size: 'sm', onClick: () => reloadAll() })),
      ));
      return;
    }
    const items = orderedCards();
    if (items.length > 0 && missingCount() > 0) {
      bannersEl.append(h('div', { class: 'banner banner-warn' },
        h('span', { class: 'banner-icon' }, icon('warning', 16)),
        h('div', { class: 'banner-body' }, `有 ${missingCount()} 张图片不存在或不可见，已跳过。`),
      ));
    }
    if (items.length === 1) {
      bannersEl.append(h('div', { class: 'banner banner-info' },
        h('div', { class: 'banner-body' }, '至少需要 2 张图片才能对比'),
        h('div', { class: 'banner-actions' },
          btn('＋ 加选图片', { kind: 'secondary', size: 'sm', onClick: () => openAddDialog() })),
      ));
    }
  }

  function renderContent() {
    clear(contentEl);
    renderHeader();
    renderBanners();
    if (state.loading) {
      contentEl.append(loadingBlock('正在加载对比图片…'));
      return;
    }
    if (state.loadError) return;
    const items = orderedCards();
    if (!state.ids.length) {
      contentEl.append(h('div', { class: 'compare-empty' }, emptyState({
        title: '对比篮是空的',
        desc: '在任意图片列表勾选至少 2 张图片，再点「对比」；也可把对比链接直接粘贴到地址栏。',
        iconName: 'image',
        actions: [{ label: '打开全部图片', primary: true, onClick: () => navigate('/images') }],
      })));
      return;
    }
    if (!items.length) {
      contentEl.append(h('div', { class: 'compare-empty' }, emptyState({
        title: '对比列表中的图片不存在或不可见',
        desc: '这些图片可能已被删除，或不是成功生成的图片。',
        iconName: 'warning',
        actions: [
          { label: '打开全部图片', onClick: () => navigate('/images') },
          { label: '清空对比', onClick: () => clearAll() },
        ],
      })));
      return;
    }
    const grid = h('div', {
      class: `compare-grid${items.length > 3 ? ' many' : ''}${items.length === 1 ? ' single' : ''}`,
      style: { '--compare-cols': String(Math.min(items.length, 3)) },
      role: 'list', 'aria-label': '对比图片列表',
      tabindex: items.length > 3 ? '0' : undefined,
    });
    items.forEach((cs, i) => grid.append(renderCard(cs, i)));
    contentEl.append(grid);
  }

  async function reloadAll() {
    state.loading = true;
    state.loadError = '';
    renderContent();
    try {
      await reloadBatch();
      state.loading = false;
    } catch (err) {
      state.loading = false;
      state.loadError = errorMessage(err);
    }
    if (!alive) return;
    renderContent();
  }

  // 首屏：先渲染骨架（填充容器），再拉数据
  clear(container);
  container.append(page);
  state.loading = true;
  page.style.display = '';
  // loading 阶段先展示头部与占位
  renderHeader();
  const initialLoad = (async () => {
    try {
      const [_, settings] = await Promise.all([
        reloadBatch(),
        api.get('/api/wb/settings').catch(() => null),
      ]);
      if (!alive) return;
      state.assistantName = settings && settings.chat_assistant ? settings.chat_assistant.name : null;
      state.loading = false;
    } catch (err) {
      if (!alive) return;
      state.loading = false;
      state.loadError = errorMessage(err);
    }
    renderContent();
  })();
  // 首屏 loading 占位
  renderContent();
  await initialLoad;
  return null;
}
