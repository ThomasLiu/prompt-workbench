// 待主人看队列 `/review`
import { api, errorMessage } from '../api.js';
import {
  h, btn, chip, toast, clear, setPageTitle, emptyState, errorState, loadingBlock, fmtShort,
} from '../ui.js';
import { navigate } from '../router.js';
import { setReviewCount } from '../store.js';
import { createCompareCheckbox } from '../components/image-card.js';
import { markSeen, openReturnDialog, finalizeImage, unfinalizeImage } from '../components/mark-controls.js';
import { renderSelectionBar } from '../components/selection-bar.js';

function flattenGroups(groups) {
  const out = [];
  for (const g of groups || []) {
    for (const f of g.folders || []) {
      out.push({ project: g.project, folder: f.folder, images: (f.images || []).slice() });
    }
  }
  // 未归类组放最后
  out.sort((a, b) => {
    const au = a.folder ? 0 : 1;
    const bu = b.folder ? 0 : 1;
    if (au !== bu) return au - bu;
    return 0;
  });
  return out;
}

export async function render(ctx) {
  const { container } = ctx;
  let alive = true;
  let renderDisposers = [];
  let data = { total: 0, groups: [] };
  let loading = true;
  let error = '';
  ctx.onCleanup(() => {
    alive = false;
    for (const d of renderDisposers) { try { d(); } catch { /* ignore */ } }
  });

  setPageTitle('待主人看');
  clear(container);
  container.append(loadingBlock('正在加载待主人看队列…'));

  const page = h('div', { class: 'page review-page' });
  const headerEl = h('div', { class: 'page-head' });
  const listRoot = h('div', {});
  const selectionRoot = h('div', {});
  page.append(headerEl, listRoot, selectionRoot);

  const selectionBar = renderSelectionBar({
    ctx,
    onChanged: async () => { await load(); },
  });
  selectionRoot.append(selectionBar);

  function totalImages() {
    let n = 0;
    for (const g of data.groups || []) for (const f of g.folders || []) n += (f.images || []).length;
    return n;
  }

  function removeImage(id) {
    for (const g of data.groups || []) {
      for (const f of g.folders || []) {
        f.images = (f.images || []).filter((it) => it.id !== id);
      }
    }
    const n = totalImages();
    data.total = n;
    setReviewCount(n);
  }

  async function refreshBadge() {
    try {
      const res = await api.get('/api/wb/review/pending');
      const n = res ? totalImagesFrom(res) : totalImages();
      setReviewCount(n);
    } catch { /* ignore */ }
  }

  function totalImagesFrom(res) {
    let n = 0;
    for (const g of res.groups || []) for (const f of g.folders || []) n += (f.images || []).length;
    return n;
  }

  function renderHeader() {
    clear(headerEl);
    const count = totalImages();
    headerEl.append(
      h('div', { class: 'page-head-main' },
        h('h1', { class: 'page-title lg' }, '待主人看'),
        h('div', { class: 'page-sub' }, `${count} 张待看`),
        h('div', { class: 'review-desc', style: { marginTop: '4px' } },
          'Orca bot 标为「请主人看」的图片会出现在这里；经授权 bot 定稿的图片仍留在队列，直到主人亲自标记已看或退回。'),
      ),
    );
  }

  function renderCard(image, rctx) {
    const modelName = image.model_display_name || image.model_key || '模型';
    const idx = image.idx || 1;
    const review = image.review || {};
    const card = h('article', { class: 'review-card', dataset: { imageId: String(image.id) } });
    const thumb = h('a', {
      class: 'review-thumb', href: image.direct_url || `/i/${image.id}`, 'data-link': '',
      'aria-label': `查看图片详情：${modelName} 第 ${idx} 张`,
    }, image.image_url ? h('img', { src: image.image_url, alt: `${modelName} 第 ${idx} 张`, loading: 'lazy' }) : null);

    const versionText = image.prompt_source === 'bot_draft'
      ? 'bot 草稿' : (image.prompt_version_label || '');
    const line1 = h('div', { class: 'review-line' },
      h('span', { class: 'review-model' }, `${modelName} · 第 ${idx} 张${versionText ? ` · ${versionText}` : ''}`),
      image.initiator && image.initiator.type === 'bot' ? chip(`发起方：${image.initiator.name}`, 'bot') : null,
      h('span', { class: 'muted small', title: review.requested_at || '' },
        `${review.requested_by || '对话助手'} · 标记于 ${fmtShort(review.requested_at)}`),
    );

    const chips = h('div', { class: 'chip-row' },
      image.good && image.good.marked ? chip('不错', 'ok') : null,
      chip('待主人看', 'warn'),
      image.finalized && image.finalized.by_type === 'bot'
        ? chip(`已定稿（${image.finalized.by}）`, 'accent')
        : (image.finalized ? chip('定稿 · 主人', 'accent') : null),
      image.finalized && image.finalized.by_type === 'bot' ? h('span', { class: 'muted small' }, '待主人确认已看') : null,
    );

    const actions = h('div', { class: 'review-actions' });
    const seenBtn = btn('标记已看', {
      kind: 'primary', size: 'sm',
      onClick: async () => {
        seenBtn.disabled = true;
        try {
          await markSeen(image);
          removeImage(image.id);
          toast('已标记已看，已从待主人看队列移出', { kind: 'ok' });
          refreshBadge();
          renderAll();
        } catch (err) {
          seenBtn.disabled = false;
          toast(`操作失败：${errorMessage(err)}`, { kind: 'danger' });
        }
      },
    });
    const returnBtn = btn('退回', {
      kind: 'secondary', size: 'sm',
      onClick: () => openReturnDialog(image, () => {
        removeImage(image.id);
        refreshBadge();
        renderAll();
      }),
    });
    let finBtn;
    if (image.finalized) {
      finBtn = btn('取消定稿', {
        kind: 'danger', size: 'sm',
        onClick: async () => {
          finBtn.disabled = true;
          try {
            await unfinalizeImage(image);
            toast('已取消定稿，图片仍保留在结果与全部图片中', { kind: 'ok' });
            renderAll();
          } catch (err) {
            finBtn.disabled = false;
            toast(`取消定稿失败：${errorMessage(err)}`, { kind: 'danger' });
          }
        },
      });
    } else {
      finBtn = btn('定稿', {
        kind: 'secondary', size: 'sm',
        onClick: async () => {
          finBtn.disabled = true;
          try {
            await finalizeImage(image);
            removeImage(image.id);
            toast('已定稿，已标记已看', { kind: 'ok' });
            refreshBadge();
            renderAll();
          } catch (err) {
            finBtn.disabled = false;
            toast(`定稿失败：${errorMessage(err)}`, { kind: 'danger' });
          }
        },
      });
    }
    const detailLink = h('a', { href: image.direct_url || `/i/${image.id}`, 'data-link': '', class: 'btn btn-ghost btn-sm' }, '查看详情');
    actions.append(seenBtn, returnBtn, finBtn, detailLink);

    card.append(
      createCompareCheckbox(image, rctx, { label: '对比' }),
      thumb,
      h('div', { class: 'review-main' },
        line1,
        review.note ? h('div', { class: 'review-note' }, `为什么看这张：${review.note}`) : null,
        chips,
        actions,
      ),
    );
    return card;
  }

  function renderList() {
    for (const d of renderDisposers) { try { d(); } catch { /* ignore */ } }
    renderDisposers = [];
    const rctx = { track: (fn) => { if (typeof fn === 'function') renderDisposers.push(fn); } };
    clear(listRoot);
    if (loading) {
      listRoot.append(h('div', { class: 'empty-desc' }, '正在加载待主人看队列…'));
      listRoot.append(h('div', { class: 'skeleton skeleton-card', style: { marginTop: '8px' } }));
      listRoot.append(h('div', { class: 'skeleton skeleton-card', style: { marginTop: '8px' } }));
      return;
    }
    if (error) {
      listRoot.append(errorState({
        title: '待主人看加载失败', message: error,
        onRetry: () => load(),
      }));
      return;
    }
    const groups = flattenGroups(data.groups);
    const total = totalImages();
    if (!total) {
      listRoot.append(emptyState({
        title: '待主人看队列是空的',
        desc: '当 Orca bot 把图片标为「请主人看」时，会出现在这里。',
        iconName: 'image',
      }));
      return;
    }
    for (const group of groups) {
      if (!group.images.length) continue;
      const projectName = group.project ? group.project.name : '未归类';
      const folderName = group.folder ? group.folder.name : '未归类';
      const groupHead = h('div', { class: 'review-group-head' },
        h('span', {}, group.folder ? `${projectName} › ${folderName}` : '未归类'),
        chip(`${group.images.length} 张`, 'neutral'),
        group.folder && group.project ? h('a', {
          href: `/p/${group.project.id}/f/${group.folder.id}`, 'data-link': '', class: 'small',
        }, '打开文件夹') : null,
      );
      const grid = h('div', { class: 'review-grid' });
      for (const image of group.images) grid.append(renderCard(image, rctx));
      listRoot.append(h('section', { class: 'review-group' }, groupHead, grid));
    }
  }

  function renderAll() {
    renderHeader();
    renderList();
  }

  async function load() {
    loading = true;
    error = '';
    renderAll();
    try {
      const res = await api.get('/api/wb/review/pending');
      if (!alive) return;
      data = res || { total: 0, groups: [] };
      loading = false;
      setReviewCount(totalImages());
    } catch (err) {
      if (!alive) return;
      loading = false;
      error = errorMessage(err);
    }
    renderAll();
  }

  clear(container);
  container.append(page);
  await load();
  return null;
}
