// 图片详情与直达页 `/p/{p}/f/{f}/i/{i}`、`/i/{i}`
import { api, errorMessage } from '../api.js';
import {
  h, btn, chip, toast, clear, setPageTitle, errorState, loadingBlock, icon,
  fmtShort, fmtFull, priceText, fmtYuan, itemStatusChip, initiatorChip, initiatorIsBot,
  reviewStateChip, copyText, absUrl, downloadBlob,
} from '../ui.js';
import { navigate, replaceUrl } from '../router.js';
import {
  toggleCompare, getCompareIds, on, refreshReviewCount,
} from '../store.js';
import { renderNotFoundInto } from './not-found.js';
import { renderAnnotCanvas, annotationTextEditor, validateAnnotationText } from '../components/annotation-canvas.js';
import {
  toggleGood, openGoodNote, openReturnDialog, markSeen, finalizeImage, unfinalizeImage,
} from '../components/mark-controls.js';
import { openSingleSendDialog } from '../components/confirm-send.js';
import { openBasedOnPanel } from '../components/based-on-panel.js';

const PARAM_FIXED = [
  ['size', '尺寸'], ['n', '张数'], ['seed', '随机种子'], ['negative_prompt', '负向词'], ['ref_image', '参考图来源'],
];

function stringifyValue(v) {
  if (v === null || v === undefined) return '';
  if (typeof v === 'object') return JSON.stringify(v);
  return String(v);
}

function buildParamItems(apiParams) {
  if (apiParams && Array.isArray(apiParams.items) && apiParams.items.length) return apiParams.items;
  const recorded = (apiParams && apiParams.recorded) || {};
  const items = [];
  const used = new Set();
  for (const [key, label] of PARAM_FIXED) {
    if (Object.prototype.hasOwnProperty.call(recorded, key)) {
      used.add(key);
      items.push({ key, label, value: recorded[key], recorded: true });
    } else {
      items.push({ key, label, value: null, recorded: false, display: '未记录' });
    }
  }
  for (const [key, value] of Object.entries(recorded)) {
    if (used.has(key)) continue;
    items.push({ key, label: key, value, recorded: true });
  }
  return items;
}

export async function render(ctx) {
  const { container, params } = ctx;
  const imageId = params.imageId;
  let alive = true;
  let pollTimer = null;
  ctx.onCleanup(() => {
    alive = false;
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
  });

  setPageTitle('图片详情');
  clear(container);
  container.append(loadingBlock('正在加载图片详情…'));

  let image;
  try {
    const res = await api.get(`/api/wb/images/${imageId}`);
    image = res.image;
  } catch (err) {
    if (!alive) return null;
    if (err && (err.status === 404 || err.status === 422 || err.code === 'image_not_found')) {
      renderNotFoundInto(container, 'image');
      return null;
    }
    clear(container);
    container.append(errorState({
      title: '图片详情加载失败', message: errorMessage(err),
      onRetry: () => ctx.reload(),
    }));
    return null;
  }
  if (!alive || !image) return null;

  // 规范化地址（以 imageId 为准）
  const canonical = image.direct_url || (image.folder && image.project
    ? `/p/${image.project.id}/f/${image.folder.id}/i/${image.id}`
    : `/i/${image.id}`);
  let unclassifiedNotice = false;
  const oldPath = window.location.pathname;
  if (oldPath !== canonical) {
    if (/^\/p\//.test(oldPath) && !image.folder) unclassifiedNotice = true;
    replaceUrl(canonical);
  }

  const state = {
    image,
    annotations: Array.isArray(image.annotations) ? [...image.annotations] : [],
    drawingMode: 'none',
    selectedAnnId: null,
    draft: null,
    editingAnnId: null,
    editText: '',
    deletingAnnId: null,
    unclassifiedNotice,
    busy: false,
    batchDetail: null,
    folderDetail: null,
    assistantName: null,
    assistantSet: false,
    currentFolderVersion: null,
    sourceImageDetail: null,
    sourceGeneration: null,
    sourceGroup: null,
    sourceImageMissing: false,
  };

  // 额外数据（不阻塞主内容太久，失败用兜底）
  const extras = [];
  if (!Array.isArray(image.annotations)) {
    extras.push(api.get(`/api/wb/images/${image.id}/annotations`).then((r) => {
      if (r && Array.isArray(r.items)) state.annotations = r.items.slice();
    }).catch(() => {}));
  }
  if (image.generation_id) {
    extras.push(api.get(`/api/wb/generations/${image.generation_id}`).then((r) => {
      state.batchDetail = (r && r.generation) || null;
    }).catch(() => {}));
  }
  if (image.folder && image.folder.id) {
    extras.push(api.get(`/api/wb/folders/${image.folder.id}`).then((r) => {
      state.folderDetail = (r && r.folder) || null;
      state.assistantName = state.folderDetail ? state.folderDetail.chat_assistant_name : null;
      state.assistantSet = !!(state.folderDetail && state.folderDetail.chat_assistant_name);
    }).catch(() => {}));
    extras.push(api.get(`/api/wb/folders/${image.folder.id}/versions/current`).then((r) => {
      state.currentFolderVersion = (r && r.version) || null;
    }).catch(() => {}));
  }
  const origin = image.origin || {};
  if (origin.type === 'based_on_image' && origin.source_image_id) {
    extras.push(api.get(`/api/wb/images/${origin.source_image_id}`).then((r) => {
      state.sourceImageDetail = (r && r.image) || null;
    }).catch(() => { state.sourceImageMissing = true; }));
  }
  if (origin.type === 'based_on_image' && origin.source_generation_id) {
    extras.push((async () => {
      try {
        const r = await api.get(`/api/wb/generations/${origin.source_generation_id}`);
        state.sourceGeneration = (r && r.generation) || null;
        if (state.sourceGeneration && state.sourceGeneration.group_id) {
          try {
            const gr = await api.get(`/api/wb/generation-groups/${state.sourceGeneration.group_id}`);
            state.sourceGroup = (gr && gr.group) || null;
          } catch { /* 忽略 */ }
        }
      } catch { /* 忽略 */ }
    })());
  }
  await Promise.all(extras);
  if (!alive) return null;

  const succeeded = image.status === 'succeeded';
  const modelName = image.model_display_name || (image.model && image.model.display_name) || image.model_key || '模型';
  const idx = image.idx || 1;

  // ---------- DOM 骨架 ----------
  clear(container);
  const page = h('div', { class: 'page detail-page' });
  const headerEl = h('div', { class: 'detail-head' });
  const bannerEl = h('div', { style: { display: 'flex', flexDirection: 'column', gap: '8px', marginBottom: '12px' } });
  const layout = h('div', { class: 'detail-layout' });
  const stageCol = h('div', { class: 'detail-stage-col' });
  const stageCardEl = h('div', { class: 'detail-stage-card' });
  const quickBarEl = h('div', { class: 'quick-bar' });
  stageCol.append(stageCardEl, quickBarEl);
  const infoPanel = h('div', { class: 'info-panel' });
  layout.append(stageCol, infoPanel);
  page.append(headerEl, bannerEl, layout);
  container.append(page);

  let canvasController = null;
  let compareBtnEl = null;

  function syncCompareBtn() {
    if (!compareBtnEl) return;
    const inCompare = getCompareIds().includes(Number(image.id));
    compareBtnEl.textContent = inCompare ? '已加入对比' : '加入对比';
    compareBtnEl.setAttribute('aria-pressed', inCompare ? 'true' : 'false');
  }
  if (ctx.track) ctx.track(on('compare', syncCompareBtn));

  // ---------- 顶栏/标题 ----------
  function renderHeader() {
    clear(headerEl);
    setPageTitle(`${modelName} · 第 ${idx} 张`);
    const back = image.folder
      ? h('a', {
        class: 'detail-back', href: image.project ? `/p/${image.project.id}/f/${image.folder.id}` : (image.folder.direct_url || `/i/${image.id}`),
        'data-link': '',
      }, `← 返回「${image.folder.name}」`)
      : h('a', { class: 'detail-back', href: '/images?tag=unclassified', 'data-link': '' }, '← 全部图片');
    const copyBtn = btn('复制链接', {
      kind: 'secondary', size: 'sm',
      onClick: () => copyLink(),
    });
    headerEl.append(
      h('div', { class: 'detail-head-main' },
        back,
        h('div', { class: 'detail-title-row' },
          h('h1', { class: 'page-title' }, `${modelName} · 第 ${idx} 张`),
          itemStatusChip(image.status),
        ),
      ),
      h('div', { class: 'page-actions' }, copyBtn),
    );
  }

  async function copyLink() {
    const ok = await copyText(absUrl(image.direct_url || canonical));
    if (ok) toast('已复制链接', { kind: 'ok' });
    else toast('复制失败，请手动复制地址栏链接', { kind: 'danger' });
  }

  // ---------- 提示条 ----------
  function failureReason() {
    const batch = state.batchDetail || image.batch || {};
    return batch.error_message || image.error_message || image.error || '未记录原因';
  }

  function renderBanners() {
    clear(bannerEl);
    if (state.unclassifiedNotice) {
      bannerEl.append(h('div', { class: 'banner banner-warn' },
        h('span', { class: 'banner-icon' }, icon('warning', 16)),
        h('div', { class: 'banner-body' }, '原文件夹已删除，这张图片现为「未归类」。'),
        h('button', {
          class: 'banner-close', type: 'button', 'aria-label': '关闭提示',
          onclick: () => { state.unclassifiedNotice = false; renderBanners(); },
        }, icon('x', 14)),
      ));
    }
    if (image.status === 'queued' || image.status === 'running') {
      bannerEl.append(h('div', { class: 'banner banner-info' },
        h('span', { class: 'banner-icon' }, icon('image', 16)),
        h('div', { class: 'banner-body' }, '仍在生成中…完成后可操作。页面会自动刷新状态。'),
      ));
    } else if (image.status === 'failed') {
      bannerEl.append(h('div', { class: 'banner banner-danger', role: 'alert' },
        h('span', { class: 'banner-icon' }, icon('warning', 16)),
        h('div', { class: 'banner-body' }, `这张图片生成失败：${failureReason()}。仅可查看记录，不能标记、定稿或添加批注。`),
      ));
    } else if (image.status === 'uncertain') {
      bannerEl.append(h('div', { class: 'banner banner-warn', role: 'alert' },
        h('span', { class: 'banner-icon' }, icon('warning', 16)),
        h('div', { class: 'banner-body' }, `生成结果不确定（可能已扣费）：${failureReason()}。金额按预估记为「待核对」，不会自动重提。`),
      ));
    }
  }

  // ---------- 舞台与批注工具条 ----------
  function maxSeq() {
    return state.annotations.reduce((m, a) => Math.max(m, Number(a.seq) || 0), 0);
  }

  function nextSeq() {
    return maxSeq() + 1;
  }

  function startDraftEditor() {
    if (!state.draft) return null;
    const editor = annotationTextEditor({
      initial: '',
      saveLabel: '保存批注',
      onSave: async (text) => {
        const d = state.draft;
        if (!d) return;
        try {
          const res = await api.post(`/api/wb/images/${image.id}/annotations`, {
            shape: d.shape, geometry: d.geometry, text,
          });
          const ann = res && res.annotation;
          if (ann) state.annotations = [...state.annotations, ann].sort((a, b) => a.seq - b.seq);
          if (image.review && image.review.state === 'pending_owner') {
            try {
              const fresh = await api.get(`/api/wb/images/${image.id}`);
              if (fresh && fresh.image && fresh.image.review) image.review = fresh.image.review;
            } catch { /* 忽略 */ }
          }
          state.draft = null;
          state.drawingMode = 'none';
          toast(`批注 ${ann ? ann.seq : d.seq} 已保存。需要时点「交给 bot 优化提示词」发送。`, { kind: 'ok' });
          refreshAll();
          refreshReviewCount();
        } catch (err) {
          throw new Error(errorMessage(err));
        }
      },
      onCancel: () => { state.draft = null; state.drawingMode = 'none'; refreshAll(); },
    });
    return editor;
  }

  function renderStageCard() {
    clear(stageCardEl);
    if (canvasController) { canvasController.destroy(); canvasController = null; }
    const stage = h('div', { class: 'detail-stage' });
    if (succeeded) {
      const annsForCanvas = state.annotations.slice();
      if (state.draft) {
        annsForCanvas.push({
          id: 'tmp-draft', seq: state.draft.seq, shape: state.draft.shape,
          geometry: state.draft.geometry, text: '', temp: true,
        });
      }
      const canvas = renderAnnotCanvas({
        image: { image_url: image.image_url, model_display_name: modelName, idx, id: image.id },
        annotations: annsForCanvas,
        interactive: !state.draft,
        mode: state.draft ? 'none' : state.drawingMode,
        selectedId: state.draft ? 'tmp-draft' : state.selectedAnnId,
        onDrawEnd: (shape, geometry) => {
          state.drawingMode = 'none';
          state.draft = { shape, geometry, seq: nextSeq(), tempId: `tmp-${Date.now()}` };
          refreshAll();
        },
        onTooSmall: () => { toast('区域太小了，请重新画', { kind: 'warn' }); },
        onSelect: (ann) => {
          if (ann.temp) return;
          state.selectedAnnId = ann.id;
          canvasController.setSelected(ann.id);
          refreshInfoSelection();
        },
      });
      canvasController = canvas;
      stage.append(canvas.el);
    } else if (image.status === 'failed') {
      stage.append(h('div', { class: 'detail-stage-placeholder failed' },
        icon('warning', 28),
        h('div', { class: 'detail-stage-placeholder-text' }, '生成失败'),
        h('div', { class: 'detail-stage-placeholder-reason' }, failureReason()),
      ));
    } else if (image.status === 'uncertain') {
      stage.append(h('div', { class: 'detail-stage-placeholder uncertain' },
        icon('warning', 28),
        h('div', { class: 'detail-stage-placeholder-text' }, '不确定 · 待核对'),
        h('div', { class: 'detail-stage-placeholder-reason' }, failureReason()),
      ));
    } else {
      stage.append(h('div', { class: 'detail-stage-placeholder' },
        icon('image', 28),
        h('div', { class: 'detail-stage-placeholder-text' }, '仍在生成中'),
        h('div', { class: 'detail-stage-placeholder-reason' }, '完成后可在此查看图片与批注。'),
      ));
    }
    stageCardEl.append(stage);

    if (succeeded) {
      const toolbar = h('div', { class: 'annot-toolbar' },
        h('span', { class: 'annot-toolbar-label' }, '添加批注：'),
      );
      const seg = h('div', { class: 'segmented', role: 'group', 'aria-label': '添加批注工具' });
      const mkTool = (mode, label) => h('button', {
        type: 'button', 'aria-pressed': (!state.draft && state.drawingMode === mode) ? 'true' : 'false',
        disabled: !!state.draft,
        title: state.draft ? '请先保存或取消当前批注' : '',
        onclick: () => {
          state.drawingMode = state.drawingMode === mode ? 'none' : mode;
          renderStageCard();
        },
      }, label);
      seg.append(mkTool('rect', '▭ 框选'), mkTool('path', '✎ 圈画'));
      toolbar.append(seg);
      if (state.drawingMode !== 'none' && !state.draft) {
        toolbar.append(btn('取消', { kind: 'ghost', size: 'sm', onClick: () => { state.drawingMode = 'none'; renderStageCard(); } }));
      }
      stageCardEl.append(toolbar);
      if (state.draft) {
        const editor = startDraftEditor();
        if (editor) stageCardEl.append(editor.el);
      }
    }
  }

  // ---------- 快捷操作栏 ----------
  function renderQuickBar() {
    clear(quickBarEl);
    const quickButtons = [];
    const allowed = { good: succeeded, annotate: succeeded, finalize: succeeded, regenerate: succeeded, review_request: succeeded };
    const disabledTitle = (action) => `仅成功生成的图片可${action}`;
    const busy = state.busy;

    const goodPressed = !!(image.good && image.good.marked);
    quickButtons.push(btn('不错', {
      kind: 'secondary', size: 'sm', ariaPressed: goodPressed, title: '标记或取消不错',
      ariaDisabled: !allowed.good || busy,
      onClick: async () => {
        if (!allowed.good || state.busy) return;
        state.busy = true;
        try {
          const next = await toggleGood(image);
          toast(next ? '已标记不错' : '已取消不错', { kind: 'ok' });
        } catch (err) {
          toast(`操作失败：${errorMessage(err)}`, { kind: 'danger' });
        }
        state.busy = false;
        refreshReviewCount();
        refreshAll();
      },
    }));
    quickButtons.push(btn((image.good && image.good.note) ? '编辑备注' : '备注', {
      kind: 'secondary', size: 'sm', ariaDisabled: !allowed.good || busy,
      onClick: async () => {
        if (!allowed.good || state.busy) return;
        await openGoodNote(image, () => { refreshReviewCount(); refreshAll(); });
      },
    }));
    if (image.finalized) {
      quickButtons.push(btn('取消定稿', {
        kind: 'danger', size: 'sm', ariaDisabled: !allowed.finalize || busy,
        onClick: async () => {
          if (!allowed.finalize || state.busy) return;
          state.busy = true;
          try {
            await unfinalizeImage(image);
            toast('已取消定稿，图片仍保留在结果与全部图片中', { kind: 'ok' });
          } catch (err) {
            toast(`取消定稿失败：${errorMessage(err)}`, { kind: 'danger' });
          }
          state.busy = false;
          refreshReviewCount();
          refreshAll();
        },
      }));
    } else {
      quickButtons.push(btn('定稿', {
        kind: 'primary', size: 'sm', ariaDisabled: !allowed.finalize || busy,
        onClick: async () => {
          if (!allowed.finalize || state.busy) return;
          state.busy = true;
          try {
            await finalizeImage(image);
            toast('已定稿', { kind: 'ok' });
          } catch (err) {
            toast(`定稿失败：${errorMessage(err)}`, { kind: 'danger' });
          }
          state.busy = false;
          refreshReviewCount();
          refreshAll();
        },
      }));
    }
    if (succeeded && image.review && image.review.state === 'pending_owner') {
      quickButtons.push(btn('标记已看', {
        kind: 'secondary', size: 'sm', ariaDisabled: busy,
        onClick: async () => {
          if (state.busy) return;
          state.busy = true;
          try {
            await markSeen(image);
            toast('已标记已看', { kind: 'ok' });
            refreshReviewCount();
          } catch (err) {
            toast(`操作失败：${errorMessage(err)}`, { kind: 'danger' });
          }
          state.busy = false;
          refreshAll();
        },
      }));
      quickButtons.push(btn('退回', {
        kind: 'secondary', size: 'sm', ariaDisabled: busy,
        onClick: async () => {
          if (state.busy) return;
          await openReturnDialog(image, () => { refreshReviewCount(); refreshAll(); });
        },
      }));
    }
    const canRegenerate = succeeded && !!image.folder;
    quickButtons.push(btn('基于此图再生成', {
      kind: 'secondary', size: 'sm',
      ariaDisabled: !canRegenerate || busy,
      title: !succeeded ? disabledTitle('基于再生成')
        : (!image.folder ? '未归类图片没有所属文件夹，无法基于它再生成' : ''),
      onClick: () => {
        if (!canRegenerate) return;
        openBasedOnPanel({
          folderId: image.folder.id, sourceImage: image, sourceImageId: image.id,
          onSubmitted: (group) => {
            const base = `/p/${image.project.id}/f/${image.folder.id}`;
            navigate(group && group.id ? `${base}#group-${group.id}` : base);
          },
        });
      },
    }));
    const compareBtn = btn(getCompareIds().includes(Number(image.id)) ? '已加入对比' : '加入对比', {
      kind: 'secondary', size: 'sm',
      ariaPressed: getCompareIds().includes(Number(image.id)),
      ariaDisabled: !allowed.good || busy,
      title: !succeeded ? disabledTitle('加入对比') : '',
      onClick: () => {
        if (!succeeded) return;
        const was = getCompareIds().includes(Number(image.id));
        const ids = toggleCompare(image.id);
        toast(was ? `已从对比移除（${ids.length}）` : `已加入对比（${ids.length}）`, { kind: 'ok' });
      },
    });
    quickButtons.push(compareBtn);
    compareBtnEl = compareBtn;
    syncCompareBtn();
    const downloadBtn = btn('下载', {
      kind: 'secondary', size: 'sm', ariaDisabled: !succeeded || busy,
      title: !succeeded ? disabledTitle('下载') : '',
      onClick: async () => {
        if (!succeeded) return;
        // F10：校验 HTTP 状态；失败给错误提示（不报成功）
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
    quickButtons.push(downloadBtn);
    quickButtons.push(btn('复制链接', {
      kind: 'secondary', size: 'sm',
      onClick: copyLink,
    }));
    quickBarEl.append(...quickButtons);
    if (!succeeded) {
      quickBarEl.append(h('div', { class: 'quick-reason' }, '仅成功生成的图片可以标记、定稿、批注或基于再生成。'));
    }
  }

  // ---------- 信息面板 ----------
  function row(label, value) {
    return h('div', { class: 'info-row' },
      h('span', { class: 'info-label' }, label),
      h('span', { class: 'info-value' }, value),
    );
  }

  function buildPromptSection() {
    const prompt = image.prompt || {};
    const sec = h('section', { class: 'info-section' });
    sec.append(h('h2', { class: 'info-section-title' }, '提示词'));
    const label = prompt.label || (prompt.version_no ? `v${prompt.version_no}` : '未记录');
    const chipRow = h('div', { class: 'chip-row' },
      chip(prompt.source === 'bot_draft' ? 'bot 草稿' : `敲定 ${label}`, prompt.source === 'bot_draft' ? 'warn' : 'accent'),
      prompt.source === 'bot_draft'
        ? chip('bot 草稿（未经主人敲定）', 'warn')
        : (prompt.owner_finalized === false ? chip('bot 草稿（未经主人敲定）', 'warn') : chip('主人已敲定', 'ok')),
    );
    sec.append(chipRow);
    const positive = prompt.positive || '';
    const copyBtn = btn('复制', {
      kind: 'ghost', size: 'sm',
      onClick: async () => {
        const ok = await copyText(positive + (prompt.negative ? `\n\n负向词：${prompt.negative}` : ''));
        if (ok) toast('已复制提示词', { kind: 'ok' });
        else toast('复制失败，请手动选择文本复制', { kind: 'danger' });
      },
    });
    sec.append(h('div', { class: 'prompt-block' },
      h('div', { class: 'prompt-block-head' }, h('span', {}, '提示词全文'), copyBtn),
      h('div', {}, positive || '未记录'),
    ));
    if (prompt.negative) {
      sec.append(h('div', { class: 'draft-block' },
        h('div', { class: 'draft-block-label' }, '负向词'),
        h('div', { class: 'draft-text' }, prompt.negative),
      ));
    }
    const cur = state.currentFolderVersion;
    if (cur && prompt.version_no && cur.version_no !== prompt.version_no) {
      sec.append(h('div', { class: 'info-desc' },
        `当前文件夹敲定版本是 ${cur.label || `v${cur.version_no}`}；本图使用的是当时的快照 ${label}，不会随之后修改变化。`));
    }
    return sec;
  }

  function buildParamsSection() {
    const sec = h('section', { class: 'info-section' });
    sec.append(h('h2', { class: 'info-section-title' }, 'API 调用参数'));
    sec.append(h('div', { class: 'info-desc' },
      '以下为该批次实际发送并记录的参数；未记录的项显示「未记录」，不显示默认值或猜测值。'));
    const items = buildParamItems(image.api_params);
    const table = h('div', { class: 'param-table' });
    for (const item of items) {
      const recorded = item.recorded !== false && item.value !== null && item.value !== undefined;
      const text = recorded ? stringifyValue(item.value) : (item.display || '未记录');
      table.append(h('div', { class: 'param-row' },
        h('span', { class: 'param-key' }, `${item.key}${item.label && item.label !== item.key ? `（${item.label}）` : ''}`),
        h('span', { class: `param-val${recorded ? '' : ' unrecorded'}` }, text),
      ));
    }
    sec.append(table);
    return sec;
  }

  function succeededCountInBatch() {
    const batch = state.batchDetail || image.batch || {};
    if (Array.isArray(batch.items) && batch.items.length) {
      return batch.items.filter((it) => it.status === 'succeeded').length;
    }
    if (typeof batch.succeeded_n === 'number') return batch.succeeded_n;
    if (batch.status === 'succeeded') return Number(batch.requested_n) || 1;
    return null;
  }

  function buildCostSection() {
    const sec = h('section', { class: 'info-section' });
    sec.append(h('h2', { class: 'info-section-title' }, '花费'));
    const unit = image.unit_price_cents;
    const batch = state.batchDetail || image.batch || {};
    const succ = succeededCountInBatch();
    let totalText;
    if (image.status === 'failed' || image.status === 'canceled') totalText = '¥0.00';
    else if (unit === null || unit === undefined) {
      totalText = (batch.amount_cents === null || batch.amount_cents === undefined) ? '—' : fmtYuan(batch.amount_cents);
    } else if (image.status === 'uncertain' || batch.uncertain_mark) {
      const est = batch.amount_cents ?? batch.est_amount_cents ?? image.amount_cents;
      totalText = est === null || est === undefined ? '—' : `预估 ${fmtYuan(est)} · 待核对`;
    } else if (batch.amount_cents !== null && batch.amount_cents !== undefined) totalText = fmtYuan(batch.amount_cents);
    else if (image.amount_cents !== null && image.amount_cents !== undefined) totalText = fmtYuan(image.amount_cents);
    else if (unit !== null && unit !== undefined && succ !== null) totalText = fmtYuan(unit * succ);
    else totalText = '—';

    sec.append(h('dl', { class: 'info-dl' },
      row('单张单价', priceText(unit)),
      row('本批次成功张数', succ === null ? '—' : `${succ} 张`),
      row('批次总花费', totalText),
    ));
    // F07：优先读批次详情 api_params.amount_formula（D9），回退 image.batch.amount_formula / image.api_params
    const formulaText = (batch.api_params && batch.api_params.amount_formula)
      || batch.amount_formula
      || (image.api_params && image.api_params.amount_formula);
    if (formulaText) {
      sec.append(h('div', { class: 'info-desc' }, formulaText));
    }
    let note;
    if (image.status === 'failed' || image.status === 'canceled') note = '失败：不计费。';
    else if (unit === null || unit === undefined) note = '无单价记录：金额不计入合计，仅计张数。';
    else if (image.status === 'uncertain' || batch.uncertain_mark) note = '不确定：按预估计入，标「待核对」，不自动重提。';
    else note = '口径：单张单价 × 成功张数；与使用历史中该批次的流水金额一致。';
    sec.append(h('div', { class: 'info-desc' }, note));
    sec.append(h('div', {}, h('a', { href: '/usage', 'data-link': '' }, '查看使用历史 →')));
    return sec;
  }

  function buildOriginSection() {
    const sec = h('section', { class: 'info-section' });
    const group = image.group || {};
    const seq = group.seq_in_folder;
    const originType = (image.origin && image.origin.type) || 'first';
    sec.append(h('h2', { class: 'info-section-title' }, '来源'));
    const content = h('div', { class: 'info-desc', style: { color: 'var(--ink-2)', fontSize: 'var(--fs-sm)', display: 'flex', flexDirection: 'column', gap: '5px' } });
    const folderBase = image.folder && image.project ? `/p/${image.project.id}/f/${image.folder.id}` : null;
    if (originType === 'first') {
      content.append(h('div', {}, `首次生成 · 本文件夹第 ${seq || '?'} 轮`));
    } else if (originType === 'regenerate') {
      content.append(h('div', {}, `重新生成 · 本文件夹第 ${seq || '?'} 轮`));
      if (seq && seq > 1 && folderBase) {
        content.append(h('div', {}, h('a', { href: `${folderBase}#round-${seq - 1}`, 'data-link': '' }, `上一轮：第 ${seq - 1} 轮 ↗`)));
      }
    } else if (originType === 'based_on_image') {
      const o = image.origin || {};
      const src = state.sourceImageDetail;
      const srcLabel = src ? `${src.model_display_name || (src.model && src.model.display_name) || '模型'} · 第 ${src.idx || 1} 张` : `图片 #${o.source_image_id}`;
      const srcLink = o.source_direct_url || (src && src.direct_url) || `/i/${o.source_image_id}`;
      const srcRow = h('div', { class: 'source-thumb-row' },
        o.source_image_url || (src && src.image_url)
          ? h('img', { class: 'source-thumb', src: o.source_image_url || src.image_url, alt: '来源图片缩略图' })
          : null,
        h('span', {}, '基于图片：', h('a', { href: srcLink, 'data-link': '' }, srcLabel)),
      );
      content.append(srcRow);
      let batchNode;
      if (state.sourceGeneration && state.sourceGroup && src && src.folder && src.project) {
        const srcModelName = state.sourceGeneration.model_display_name || '模型';
        batchNode = h('a', {
          href: `/p/${src.project.id}/f/${src.folder.id}#round-${state.sourceGroup.seq_in_folder}`,
          'data-link': '',
        }, `来源批次：第 ${state.sourceGroup.seq_in_folder} 轮 · ${srcModelName} 批次`);
      } else {
        batchNode = h('span', {}, `来源批次：${o.source_generation_id ? `#${o.source_generation_id}` : '未记录'}`);
      }
      content.append(h('div', {}, batchNode));
      const recorded = (image.api_params && image.api_params.recorded) || {};
      const reuseKeys = Object.keys(recorded).filter((k) => !['n', 'model', 'mode'].includes(k));
      content.append(h('div', {},
        o.reuse_recorded_params
          ? `沿用已记录参数：${reuseKeys.length ? reuseKeys.join('、') : '无'}（已记录项）`
          : '未沿用已记录参数'));
      content.append(h('div', {}, `引用参考图：${o.use_ref_image ? '是' : '否'}`));
    } else {
      content.append(h('div', {}, '来源未记录'));
    }
    sec.append(content);
    return sec;
  }

  function buildMarksSection() {
    const sec = h('section', { class: 'info-section' });
    sec.append(h('h2', { class: 'info-section-title' }, '标记与审阅'));
    const good = image.good || {};
    const review = image.review || {};
    const dl = h('dl', { class: 'info-dl' });
    dl.append(row('不错', h('span', { class: 'chip-row' },
      good.marked ? chip('不错', 'ok') : chip('未标', 'neutral'),
      good.marked && good.by ? h('span', { class: 'muted small' }, `${good.by}${good.at ? ` · ${fmtShort(good.at)}` : ''}`) : null,
    )));
    dl.append(row('备注', good.note ? h('div', { class: 'quote-block' }, good.note) : h('span', { class: 'muted' }, '无备注')));
    dl.append(row('审阅状态', h('span', { class: 'chip-row' }, reviewStateChip(review.state))));
    if (review.state === 'pending_owner') {
      dl.append(row('', h('div', {},
        h('div', { class: 'muted small' }, `由 ${review.requested_by || '对话助手'} 标记于 ${fmtShort(review.requested_at)}`),
        review.note ? h('div', { class: 'quote-block warn', style: { marginTop: '4px' } }, `说明：${review.note}`) : null,
      )));
    } else if (review.state === 'returned') {
      dl.append(row('', h('div', {},
        h('div', { class: 'muted small' }, `${review.decided_by || '主人'} 退回于 ${fmtShort(review.decided_at)}`),
        review.return_note ? h('div', { class: 'quote-block danger', style: { marginTop: '4px' } }, review.return_note) : null,
      )));
    } else if (review.state === 'seen' && review.decided_at) {
      dl.append(row('', h('div', { class: 'muted small' }, `${review.decided_by || '主人'} 已看于 ${fmtShort(review.decided_at)}`)));
    }
    const fin = image.finalized;
    dl.append(row('定稿', fin
      ? `定稿 · ${fin.by || '主人'}${fin.by_type === 'bot' ? '（经主人授权）' : ''} · ${fmtShort(fin.at)}`
      : h('span', { class: 'muted' }, '未定稿')));
    sec.append(dl);
    return sec;
  }

  function refreshInfoSelection() {
    const items = infoPanel.querySelectorAll('.annot-item');
    for (const el of items) el.classList.toggle('selected', Number(el.dataset.annId) === Number(state.selectedAnnId));
  }

  function sendBlockReason() {
    if (!succeeded) return '';
    if (state.annotations.length === 0) return '先添加至少 1 条批注';
    if (!image.folder) return '这张图片未归类，没有可发送的对话。请先把它归入文件夹。';
    if (!state.assistantSet) return '请先在本机设置中设定对话助手';
    return '';
  }

  function buildAnnotationsSection() {
    const list = [...state.annotations].sort((a, b) => (a.seq || 0) - (b.seq || 0));
    const sec = h('section', { class: 'info-section' });
    sec.append(h('h2', { class: 'info-section-title' }, `批注（${list.length}）`));
    sec.append(h('div', { class: 'info-desc-box' },
      '批注是告诉 bot 哪里有问题、希望怎么改，由 bot 修改提示词后重新生成——不是像素修图，原图不会被改动。保存批注不会自动发送；需要时点下方「交给 bot 优化提示词」。'));

    if (!succeeded) {
      sec.append(h('div', { class: 'info-desc' }, '未成功的图片不能添加批注'));
      return sec;
    }

    const annotBox = h('div', { class: 'annot-list' });
    if (!list.length) {
      annotBox.append(h('div', { class: 'info-desc' },
        '还没有批注。点图片下方的「框选」或「圈画」，在图上画出问题区域并写下「问题 + 期望」。'));
    }
    for (const ann of list) {
      const isSelected = Number(ann.id) === Number(state.selectedAnnId);
      const isEditing = Number(state.editingAnnId) === Number(ann.id);
      const isDeleting = Number(state.deletingAnnId) === Number(ann.id);
      const item = h('div', {
        class: `annot-item${isSelected ? ' selected' : ''}`, dataset: { annId: String(ann.id) },
        onclick: (e) => {
          if (e.target.closest('button, textarea, label')) return;
          state.selectedAnnId = ann.id;
          if (canvasController) canvasController.setSelected(ann.id);
          refreshInfoSelection();
        },
      });
      if (isEditing) {
        const editor = annotationTextEditor({
          initial: state.editText || ann.text || '',
          saveLabel: '保存',
          onSave: async (text) => {
            try {
              const res = await api.patch(`/api/wb/annotations/${ann.id}`, { text });
              if (res && res.annotation) {
                state.annotations = state.annotations.map((a) => (a.id === ann.id ? res.annotation : a));
              } else {
                ann.text = text;
              }
              state.editingAnnId = null;
              state.editText = '';
              toast('批注已更新', { kind: 'ok' });
              refreshAll();
            } catch (err) {
              throw new Error(errorMessage(err));
            }
          },
          onCancel: () => { state.editingAnnId = null; state.editText = ''; refreshAll(); },
          onInput: (val) => { state.editText = val; },
        });
        item.append(editor.el);
      } else {
        const metaParts = [`${ann.author || '主人'} · 创建 ${fmtShort(ann.created_at)}`];
        if (ann.updated_at && ann.updated_at !== ann.created_at) metaParts.push(`更新 ${fmtShort(ann.updated_at)}`);
        const actions = h('div', { class: 'annot-actions' },
          btn('编辑', {
            kind: 'ghost', size: 'sm',
            onClick: () => {
              state.editingAnnId = ann.id;
              state.editText = ann.text || '';
              state.deletingAnnId = null;
              refreshAll();
            },
          }),
          btn('删除', {
            kind: 'ghost', size: 'sm',
            onClick: () => { state.deletingAnnId = ann.id; refreshAll(); },
          }),
        );
        item.append(
          h('div', { class: 'annot-item-head' },
            h('span', { class: 'seq-badge sm' }, String(ann.seq)),
            h('span', { class: 'annot-text' }, ann.text || ''),
          ),
          h('div', { class: 'annot-meta' }, metaParts.join(' · ')),
          actions,
        );
        if (isDeleting) {
          const confirmBox = h('div', { class: 'inline-confirm' },
            h('span', {}, '删除这条批注？'),
            btn('取消', { kind: 'secondary', size: 'sm', onClick: () => { state.deletingAnnId = null; refreshAll(); } }),
            btn('删除', {
              kind: 'danger', size: 'sm',
              onClick: async (e) => {
                if (e) e.currentTarget.disabled = true;
                try {
                  if (ann.id !== undefined) await api.del(`/api/wb/annotations/${ann.id}`);
                  state.annotations = state.annotations.filter((a) => a.id !== ann.id);
                  if (Number(state.selectedAnnId) === Number(ann.id)) state.selectedAnnId = null;
                  state.deletingAnnId = null;
                  toast('批注已删除', { kind: 'ok' });
                  refreshAll();
                } catch (err) {
                  toast(`删除失败：${errorMessage(err)}`, { kind: 'danger' });
                  refreshAll();
                }
              },
            }),
          );
          item.append(confirmBox);
        }
      }
      annotBox.append(item);
    }
    sec.append(annotBox);

    const reason = sendBlockReason();
    const sendActions = h('div', { class: 'send-row-actions' });
    const sendBtn = btn('交给 bot 优化提示词', {
      kind: 'secondary', size: 'md', disabled: !!reason,
      onClick: () => {
        if (reason) return;
        openSingleSendDialog({
          image, annotations: state.annotations,
          assistantName: state.assistantName || '', folder: image.folder,
          onSent: (res) => {
            const mid = res && res.message && res.message.id;
            if (mid) {
              try { sessionStorage.setItem('wb.highlight_message', String(mid)); } catch { /* ignore */ }
            }
            navigate(`/p/${image.project.id}/f/${image.folder.id}`);
          },
        });
      },
    });
    sendActions.append(sendBtn);
    if (!state.assistantSet && image.folder) {
      sendActions.append(btn('去本机设置', { kind: 'ghost', size: 'sm', onClick: () => navigate('/settings/local') }));
    }
    sec.append(h('div', { class: 'send-row' },
      sendActions,
      reason ? h('div', { class: 'send-reason', role: 'status' }, reason) : null,
    ));
    return sec;
  }

  function renderInfo() {
    clear(infoPanel);
    infoPanel.append(
      h('section', { class: 'info-section' },
        h('h2', { class: 'info-section-title' }, '归属与基本信息'),
        h('dl', { class: 'info-dl' },
          row('所属项目', image.project
            ? h('a', { href: `/p/${image.project.id}`, 'data-link': '' }, image.project.name)
            : h('span', { class: 'chip-row' }, chip('未归类', 'warn'), h('span', { class: 'muted small' }, '所属项目或文件夹已删除'))),
          row('所属文件夹', image.folder
            ? h('a', {
              href: image.project ? `/p/${image.project.id}/f/${image.folder.id}` : (image.folder.direct_url || '/images?tag=unclassified'),
              'data-link': '',
            }, image.folder.name)
            : h('span', { class: 'chip-row' }, chip('未归类', 'warn'), h('span', { class: 'muted small' }, '所属项目或文件夹已删除'))),
          row('模型', h('span', { class: 'chip-row' },
            h('span', {}, (image.model && image.model.display_name) || modelName),
            image.model && image.model.provider_name ? h('span', { class: 'muted small' }, image.model.provider_name) : null,
            image.model && image.model.enabled === false ? chip('已停用', 'neutral') : null,
          )),
          row('批次与张序号', (() => {
            const group = image.group || {};
            const seq = group.seq_in_folder;
            const text = `第 ${seq || '?'} 轮 · ${modelName} 批次`;
            const linkNode = (image.folder && image.project)
              ? h('a', { href: `/p/${image.project.id}/f/${image.folder.id}#round-${seq}`, 'data-link': '' }, text)
              : h('span', {}, text);
            return h('span', {}, linkNode, ` · 第 ${idx} 张`);
          })()),
          row('生成时间', h('span', { title: image.generated_at || '' }, fmtFull(image.generated_at) || '未记录')),
          row('状态', (() => {
            const nodes = [itemStatusChip(image.status)];
            if (image.status === 'failed') nodes.push(h('div', { class: 'info-desc', style: { color: 'var(--danger-ink)' } }, `失败原因：${failureReason()}`));
            if (image.status === 'uncertain') nodes.push(h('div', { class: 'info-desc' }, `超时或结果不确定：${failureReason()}`));
            return h('span', { style: { display: 'flex', flexDirection: 'column', gap: '4px' } }, ...nodes);
          })()),
          row('发起方', initiatorIsBot(image.initiator) ? initiatorChip(image.initiator) : '主人'),
        ),
      ),
      buildPromptSection(),
      buildParamsSection(),
      buildCostSection(),
      buildOriginSection(),
      buildMarksSection(),
      buildAnnotationsSection(),
    );
    if (state.editingAnnId !== null) {
      setTimeout(() => {
        const ta = infoPanel.querySelector('.annot-editor textarea');
        if (ta) ta.focus();
      }, 0);
    }
  }

  function refreshAll() {
    renderHeader();
    renderBanners();
    renderStageCard();
    renderQuickBar();
    renderInfo();
  }

  // ---------- 非终态轮询 ----------
  function schedulePoll() {
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    if (!alive) return;
    if (image.status !== 'queued' && image.status !== 'running') return;
    pollTimer = setTimeout(async () => {
      if (!alive) return;
      if (document.hidden) { schedulePoll(); return; }
      try {
        const res = await api.get(`/api/wb/images/${image.id}`);
        if (!alive) return;
        if (res && res.image && res.image.status !== image.status) {
          ctx.reload();
          return;
        }
      } catch { /* 下一次继续 */ }
      schedulePoll();
    }, 2000);
  }

  refreshAll();
  schedulePoll();
  return null;
}
