// 结果组（轮次）卡片、定稿页签内容、待主人看页签内容
import { api, errorMessage } from '../api.js';
import {
  h, btn, chip, toast, emptyState, fmtShort, fmtYuan, originChip, finalizedChip,
  initiatorIsBot, initiatorChip, downloadBlob, safeFilename, todayKey, spinner, appendChildren,
} from '../ui.js';
import { renderImageCard, imageChips, createCompareCheckbox } from './image-card.js';
import { openReturnDialog, markSeen } from './mark-controls.js';
import { refreshReviewCount } from '../store.js';
import { navigate } from '../router.js';

function promptChip(prompt, group) {
  const source = (prompt && prompt.source) || group.prompt_source || 'finalized';
  if (source === 'bot_draft') return chip('bot 草稿（未经主人敲定）', 'warn');
  if (source === 'library') return chip('旧提示词', 'neutral');
  const label = (prompt && prompt.label) || (prompt && prompt.version_no ? `v${prompt.version_no}` : '');
  return chip(label ? `提示词 ${label}` : '敲定版本', 'accent');
}

function groupCostText(group) {
  const unpriced = Number(group.unpriced_count) || 0;
  const amount = group.amount_cents;
  if (unpriced > 0 && (amount === null || amount === undefined || amount === 0)) {
    return '花费 无单价记录';
  }
  const base = `花费 ${fmtYuan(amount ?? 0)}`;
  return unpriced > 0 ? `${base}（${unpriced} 项无单价记录）` : base;
}

function groupStatusChips(group, items) {
  const counts = { succeeded: 0, failed: 0, uncertain: 0, running: 0, canceled: 0 };
  for (const it of items) {
    if (it.status === 'succeeded') counts.succeeded += 1;
    else if (it.status === 'failed') counts.failed += 1;
    else if (it.status === 'uncertain') counts.uncertain += 1;
    else if (it.status === 'canceled') counts.canceled += 1;
    else counts.running += 1;
  }
  if (!items.length && group) {
    if (group.status === 'running' || group.status === 'queued') counts.running = 1;
    else if (group.status === 'failed') counts.failed = Number(group.requested_n) || 0;
    else if (group.status === 'partial' || group.status === 'succeeded') counts.succeeded = Number(group.succeeded_n) || 0;
  }
  const out = [
    chip(`成功 ${counts.succeeded}`, counts.succeeded > 0 ? 'ok' : 'neutral'),
    chip(`失败 ${counts.failed}`, counts.failed > 0 ? 'danger' : 'neutral'),
  ];
  if (counts.running > 0) {
    out.push(h('span', { class: 'chip chip-accent' }, spinner(), '生成中'));
  }
  if (counts.uncertain > 0) out.push(chip(`不确定 ${counts.uncertain} · 待核对`, 'warn'));
  if (counts.canceled > 0) out.push(chip(`已取消 ${counts.canceled}`, 'neutral'));
  return out;
}

export function renderRoundGroup({ group, batches = [], sourceLookup = null, ctx, onlyGood = false, onGoodChanged }) {
  const items = [];
  for (const batch of batches) {
    for (const item of (batch.items || [])) items.push(item);
  }
  // 按批次顺序（模型顺序）+ 张序号
  items.sort((a, b) => {
    const ga = (a.generation_id ?? 0) - (b.generation_id ?? 0);
    if (ga !== 0 && group.models) {
      const order = group.models.map((m) => m.generation_id);
      const ia = order.indexOf(a.generation_id);
      const ib = order.indexOf(b.generation_id);
      if (ia !== -1 && ib !== -1 && ia !== ib) return ia - ib;
    }
    return (a.idx || 0) - (b.idx || 0);
  });
  const shown = onlyGood ? items.filter((it) => it.good && it.good.marked) : items;

  const origin = group.origin || { type: 'first' };
  const line1 = h('div', { class: 'round-line' },
    h('span', { class: 'round-title' }, `第 ${group.seq_in_folder} 轮`),
    h('span', { class: 'muted', title: group.created_at || '' }, fmtShort(group.created_at)),
    promptChip(group.prompt, group),
    originChip(origin.type || 'first'),
    origin.type === 'based_on_image' && origin.source_image_id
      ? (() => {
        const src = sourceLookup && sourceLookup.get(Number(origin.source_image_id));
        const label = src ? `来源：${src.model_display_name || '模型'} · 第 ${src.idx || 1} 张` : `来源：图片 #${origin.source_image_id}`;
        return h('a', {
          class: 'round-link', href: (src && src.direct_url) || `/i/${origin.source_image_id}`, 'data-link': '',
        }, `${label} ↗`);
      })()
      : null,
    initiatorIsBot(group.initiator) ? initiatorChip(group.initiator) : null,
  );
  const modelsText = (group.models || []).map((m) => `${m.display_name || m.model_key} ×${m.requested_n}`).join(' + ');
  appendChildren(line1, [
    modelsText ? h('span', { class: 'round-summary-line' }, modelsText) : null,
    h('span', { class: 'round-summary-line tabular' }, groupCostText(group)),
  ]);
  const line2 = h('div', { class: 'round-line' }, ...groupStatusChips(group, items));

  const grid = h('div', { class: 'image-grid' });
  for (const image of shown) {
    grid.append(renderImageCard(image, {
      ctx,
      onGoodChanged: (img) => { if (onGoodChanged) onGoodChanged(img); },
    }));
  }
  if (!shown.length) {
    grid.append(h('div', { class: 'round-empty' }, onlyGood ? '这一轮没有标记「不错」的图片' : '正在加载本组图片…'));
  }
  return h('section', {
    class: 'round-group', id: `round-${group.seq_in_folder}`,
    dataset: { groupId: String(group.id), roundSeq: String(group.seq_in_folder) },
    'aria-label': `第 ${group.seq_in_folder} 轮`,
  }, h('div', { class: 'round-head' }, line1, line2), grid);
}

export function renderFinalizedTabContent({
  folderId, folderName, items = [], total = 0, ctx, onUnfinalized,
}) {
  const root = h('div', { class: 'results-panel' });
  let exporting = false;
  const exportBtn = btn('导出定稿集', { kind: 'primary', disabled: total <= 0, onClick: () => doExport() });
  const reasonEl = h('div', { class: 'gen-reason', hidden: total > 0 });
  if (total <= 0) reasonEl.textContent = '还没有定稿图片';

  async function doExport() {
    if (exporting || total <= 0) return;
    exporting = true;
    exportBtn.disabled = true;
    exportBtn.setAttribute('aria-busy', 'true');
    exportBtn.textContent = '正在导出…';
    try {
      const { blob, filename } = await api.fetchBlob(`/api/wb/folders/${folderId}/finalized/export`);
      const fallback = `${safeFilename(folderName)}-定稿集-${todayKey().replace(/-/g, '')}.zip`;
      downloadBlob(blob, filename || fallback);
      toast(`已导出定稿集（${total} 张图片 + 清单）`, { kind: 'ok' });
    } catch (err) {
      toast(`导出失败：${errorMessage(err)}`, { kind: 'danger' });
    } finally {
      exporting = false;
      exportBtn.disabled = total <= 0;
      exportBtn.removeAttribute('aria-busy');
      exportBtn.textContent = '导出定稿集';
    }
  }

  root.append(h('div', { class: 'finalized-head' },
    h('div', {}, h('strong', {}, `定稿 ${total} 张`),
      h('div', { class: 'muted small' }, '导出为压缩包：全部定稿原图 + 清单（含提示词与参数）。')),
    exportBtn,
  ), reasonEl);

  if (!items.length) {
    root.append(emptyState({
      title: '这个文件夹还没有定稿图片',
      desc: '在结果里勾选图片后点「定稿」，或打开图片详情点「定稿」。',
      iconName: 'check',
    }));
    return root;
  }

  const list = h('div', { class: 'finalized-list' });
  for (const image of items) {
    const modelName = image.model_display_name || image.model_key || '模型';
    const idx = image.idx || 1;
    const fin = image.finalized || {};
    const unfinalizeBtn = btn('取消定稿', {
      kind: 'danger', size: 'sm',
      onClick: async () => {
        unfinalizeBtn.disabled = true;
        try {
          await api.del(`/api/wb/images/${image.id}/finalize`);
          toast('已取消定稿，图片仍保留在结果与全部图片中', { kind: 'ok' });
          if (onUnfinalized) onUnfinalized(image.id);
        } catch (err) {
          unfinalizeBtn.disabled = false;
          toast(`取消定稿失败：${errorMessage(err)}`, { kind: 'danger' });
        }
      },
    });
    const downloadBtn = btn('下载原图', {
      kind: 'secondary', size: 'sm',
      onClick: async () => {
        // F10：校验 HTTP 状态；失败给出错误提示，不再无条件报「已开始下载」
        downloadBtn.disabled = true;
        try {
          const { blob, filename } = await api.fetchBlob(`/api/wb/images/${image.id}/download`, { filename: `image-${image.id}.png` });
          const name = filename || `image-${image.id}.png`;
          downloadBlob(blob, name);
          toast(`已开始下载原图（${name}）`, { kind: 'ok' });
        } catch (err) {
          toast(`下载失败：${errorMessage(err)}`, { kind: 'danger' });
        } finally {
          downloadBtn.disabled = false;
        }
      },
    });
    const versionChip = image.prompt_source === 'bot_draft'
      ? chip('bot 草稿', 'warn')
      : chip(image.prompt_version_label ? `提示词 ${image.prompt_version_label}` : '敲定版本', 'accent');
    list.append(h('article', { class: 'finalized-card', dataset: { imageId: String(image.id) } },
      createCompareCheckbox(image, ctx, { label: '对比' }),
      h('a', {
        class: 'finalized-thumb', href: image.direct_url || `/i/${image.id}`, 'data-link': '',
        'aria-label': `查看图片详情：${modelName} 第 ${idx} 张`,
      }, h('img', { src: image.image_url, alt: `${modelName} 第 ${idx} 张`, loading: 'lazy' })),
      h('div', { class: 'finalized-body' },
        h('div', { class: 'finalized-title' },
          versionChip,
          h('span', {}, `${modelName} · 第 ${idx} 张`),
        ),
        h('div', { class: 'finalized-meta', title: image.generated_at || '' }, `生成时间 ${fmtShort(image.generated_at)}`),
        h('div', { class: 'finalized-meta', title: fin.at || '' },
          `定稿人：${fin.by || '主人'}${fin.by_type === 'bot' ? '（经主人授权）' : ''} · ${fmtShort(fin.at)}`),
        h('div', { class: 'chip-row' }, imageChips(image, { includeInitiator: true })),
        h('div', { class: 'finalized-actions' },
          unfinalizeBtn,
          downloadBtn,
          h('a', { href: image.direct_url || `/i/${image.id}`, 'data-link': '', class: 'btn btn-ghost btn-sm' }, '查看详情'),
        ),
      ),
    ));
  }
  root.append(list);
  return root;
}

export function renderPendingTabContent({ images = [], ctx, onChanged }) {
  const root = h('div', { class: 'results-panel' });
  root.append(h('div', {},
    h('a', { href: '/review', 'data-link': '' }, '查看全部待主人看队列 →'),
  ));
  if (!images.length) {
    root.append(emptyState({
      title: '这个文件夹没有待主人看的图片',
      desc: '当 Orca bot 把图片标为「请主人看」时，会出现在这里。',
      iconName: 'image',
    }));
    return root;
  }
  const list = h('div', { class: 'pending-list' });
  for (const image of images) {
    const modelName = image.model_display_name || image.model_key || '模型';
    const idx = image.idx || 1;
    const review = image.review || {};
    const seenBtn = btn('标记已看', {
      kind: 'primary', size: 'sm',
      onClick: async () => {
        seenBtn.disabled = true;
        try {
          await markSeen(image);
          toast('已标记已看，已从待主人看队列移出', { kind: 'ok' });
          refreshReviewCount();
          if (onChanged) onChanged(image, 'seen');
        } catch (err) {
          seenBtn.disabled = false;
          toast(`操作失败：${errorMessage(err)}`, { kind: 'danger' });
        }
      },
    });
    const returnBtn = btn('退回', {
      kind: 'secondary', size: 'sm',
      onClick: () => openReturnDialog(image, () => {
        refreshReviewCount();
        if (onChanged) onChanged(image, 'returned');
      }),
    });
    const versionChip = image.prompt_source === 'bot_draft'
      ? chip('bot 草稿', 'warn')
      : chip(image.prompt_version_label ? `提示词 ${image.prompt_version_label}` : '敲定版本', 'accent');
    list.append(h('article', { class: 'pending-card', dataset: { imageId: String(image.id) } },
      createCompareCheckbox(image, ctx, { label: '对比' }),
      h('a', {
        class: 'pending-thumb', href: image.direct_url || `/i/${image.id}`, 'data-link': '',
        'aria-label': `查看图片详情：${modelName} 第 ${idx} 张`,
      }, h('img', { src: image.image_url, alt: `${modelName} 第 ${idx} 张`, loading: 'lazy' })),
      h('div', { class: 'pending-body' },
        h('div', { class: 'finalized-title' },
          versionChip,
          h('span', {}, `${modelName} · 第 ${idx} 张`),
        ),
        review.note ? h('div', { class: 'pending-note' }, `说明：${review.note}`) : null,
        h('div', { class: 'chip-row' },
          ...imageChips(image, { includeInitiator: true, includeAnnot: false }),
          image.finalized && image.finalized.by_type === 'bot'
            ? chip(`已定稿（${image.finalized.by}）`, 'accent')
            : null,
        ),
        h('div', { class: 'finalized-actions' },
          seenBtn,
          returnBtn,
          h('a', { href: image.direct_url || `/i/${image.id}`, 'data-link': '', class: 'btn btn-ghost btn-sm' }, '查看详情'),
        ),
      ),
    ));
  }
  root.append(list);
  return root;
}
