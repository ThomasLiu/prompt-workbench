// 图片卡片（结果组 / 搜索 / 全部图片 / 对比加选器共用）
import {
  h, chip, icon, btn, toast, spinner, singleCostText, initiatorIsBot, finalizedChip,
} from '../ui.js';
import { openGoodNote, toggleGood } from './mark-controls.js';
import { getCompareIds, toggleCompare, on, refreshReviewCount } from '../store.js';
import { errorMessage } from '../api.js';
import { navigate } from '../router.js';

function statusCover(image) {
  const status = image.status;
  if (status === 'queued' || status === 'running') {
    return h('div', { class: 'status-cover' },
      spinner(),
      h('span', { class: 'status-cover-text' }, '生成中'),
    );
  }
  if (status === 'failed') {
    const reason = image.error_message || image.error || '';
    return h('div', { class: 'status-cover failed' },
      icon('warning', 22),
      h('span', { class: 'status-cover-text' }, '生成失败'),
      reason ? h('span', { class: 'status-cover-reason', title: reason }, reason) : null,
    );
  }
  if (status === 'uncertain') {
    return h('div', { class: 'status-cover uncertain' },
      icon('warning', 22),
      h('span', { class: 'status-cover-text' }, '不确定 · 待核对'),
    );
  }
  if (status === 'canceled') {
    return h('div', { class: 'status-cover' },
      h('span', { class: 'status-cover-text' }, '已取消'),
    );
  }
  return null;
}

export function imageChips(image, { includeInitiator = true, includeAnnot = true } = {}) {
  const chips = [];
  if (image.good && image.good.marked) chips.push(chip('不错', 'ok'));
  if (image.finalized) chips.push(finalizedChip(image.finalized));
  const review = image.review || {};
  if (review.state === 'pending_owner') chips.push(chip('待主人看', 'warn'));
  else if (review.state === 'seen') chips.push(chip('已看', 'neutral'));
  else if (review.state === 'returned') chips.push(chip('已退回', 'danger'));
  if (includeAnnot && image.annotation_count > 0) chips.push(chip(`批注 ${image.annotation_count}`, 'annot'));
  if (includeInitiator && image.initiator && initiatorIsBot(image.initiator)) {
    chips.push(chip(`发起方：${image.initiator.name}`, 'bot'));
  }
  return chips;
}

const FIELD_LABEL_MAP = {
  prompt_snapshot: '提示词',
  prompt: '提示词',
  annotation: '批注',
  good_note: '备注',
  review_note: '说明',
  return_note: '退回意见',
  model: '模型名',
  provider: '服务商',
  project_name: '项目名',
  folder_name: '文件夹名',
  finalized_version: '提示词',
  draft: '提示词',
  folder_message: '对话',
};

export function snippetLabel(snippet) {
  const field = snippet && snippet.field;
  return (snippet && (snippet.label || FIELD_LABEL_MAP[field])) || '命中';
}

function highlightText(text, snippet, query) {
  const value = String(text || '');
  const ranges = [];
  const pushRange = (start, end) => {
    const s = Math.max(0, start);
    const e = Math.min(value.length, end);
    if (e > s) ranges.push([s, e]);
  };
  const hl = snippet && snippet.highlights;
  if (Array.isArray(hl) && hl.length) {
    if (Array.isArray(hl[0]) && hl[0].length === 2 && typeof hl[0][0] === 'number') {
      for (const pair of hl) pushRange(pair[0], pair[1]);
    } else if (typeof hl[0] === 'string') {
      const lower = value.toLowerCase();
      for (const term of hl) {
        if (!term) continue;
        const t = String(term).toLowerCase();
        let idx = 0;
        while ((idx = lower.indexOf(t, idx)) !== -1) {
          pushRange(idx, idx + t.length);
          idx += t.length;
        }
      }
    }
  } else if (typeof hl === 'string' && hl) {
    const idx = value.toLowerCase().indexOf(hl.toLowerCase());
    if (idx >= 0) pushRange(idx, idx + hl.length);
  }
  if (!ranges.length && query) {
    const lower = value.toLowerCase();
    const t = String(query).toLowerCase();
    let idx = 0;
    if (t) {
      while ((idx = lower.indexOf(t, idx)) !== -1) {
        pushRange(idx, idx + t.length);
        idx += t.length;
      }
    }
  }
  if (!ranges.length) return [document.createTextNode(value)];
  ranges.sort((a, b) => a[0] - b[0]);
  const merged = [];
  for (const r of ranges) {
    if (merged.length && r[0] <= merged[merged.length - 1][1]) {
      merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], r[1]);
    } else merged.push([...r]);
  }
  const nodes = [];
  let cursor = 0;
  for (const [s, e] of merged) {
    if (s > cursor) nodes.push(document.createTextNode(value.slice(cursor, s)));
    nodes.push(h('mark', {}, value.slice(s, e)));
    cursor = e;
  }
  if (cursor < value.length) nodes.push(document.createTextNode(value.slice(cursor)));
  return nodes;
}

export function renderSnippet(snippet, query) {
  if (!snippet) return null;
  return h('div', { class: 'image-card-snippet' },
    h('span', { class: 'snippet-label' }, `命中：${snippetLabel(snippet)} · `),
    highlightText(snippet.text || '', snippet, query),
  );
}

export function renderImageCard(image, opts = {}) {
  const {
    ctx, onGoodChanged, snippet = null, query = '', showCheckbox = true,
    hideDetailLink = false, extraActions = null, mediaHref = null, extraBody = null,
  } = opts;
  const modelName = image.model_display_name || image.model_key || '模型';
  const idx = image.idx || 1;
  const succeeded = image.status === 'succeeded';
  const card = h('article', { class: 'image-card', dataset: { imageId: String(image.id) } });

  let checkWrap = null;
  let checkInput = null;
  function syncCompare() {
    if (!checkInput) return;
    const selected = getCompareIds().includes(Number(image.id));
    checkInput.checked = selected;
    if (checkWrap) checkWrap.classList.toggle('checked', selected);
    card.classList.toggle('selected', selected);
  }
  if (showCheckbox && succeeded) {
    checkInput = h('input', {
      type: 'checkbox', 'aria-label': `加入对比：${modelName} 第 ${idx} 张`,
      onchange: (e) => { toggleCompare(image.id); e.stopPropagation(); },
      onclick: (e) => e.stopPropagation(),
    });
    checkWrap = h('label', { class: 'image-card-check', title: '加入对比', onclick: (e) => e.stopPropagation() }, checkInput);
    const off = on('compare', syncCompare);
    if (ctx && ctx.track) ctx.track(off);
    syncCompare();
  }

  const mediaChildren = [];
  if (succeeded && image.image_url) {
    mediaChildren.push(h('img', {
      class: 'image-card-img', src: image.image_url,
      alt: `${modelName} 第 ${idx} 张`, loading: 'lazy', decoding: 'async',
    }));
  }
  const cover = statusCover(image);
  if (cover) mediaChildren.push(cover);

  const media = h('a', {
    class: 'image-card-media', href: mediaHref || image.direct_url || `/i/${image.id}`, 'data-link': '',
    'aria-label': `查看图片详情：${modelName} 第 ${idx} 张`,
  }, ...mediaChildren);

  card.append(
    media,
    h('div', { class: 'image-card-top' },
      checkWrap || h('span'),
      h('span', { class: 'image-card-model', title: modelName }, modelName),
    ),
  );

  const chipsBox = h('div', { class: 'chip-row' }, imageChips(image));
  function refreshChips() {
    chipsBox.replaceChildren(...imageChips(image));
  }

  let goodBtn = null;
  if (succeeded) {
    goodBtn = btn('不错', {
      kind: 'ghost', size: 'sm', ariaPressed: !!(image.good && image.good.marked),
      title: '标记或取消不错',
      className: 'good-btn',
      onClick: async (e) => {
        e.stopPropagation();
        const prev = !!(image.good && image.good.marked);
        goodBtn.disabled = true;
        try {
          const next = await toggleGood(image);
          toast(next ? '已标记不错' : '已取消不错', { kind: 'ok' });
          goodBtn.setAttribute('aria-pressed', next ? 'true' : 'false');
          refreshChips();
          refreshReviewCount();
          if (onGoodChanged) onGoodChanged(image);
        } catch (err) {
          goodBtn.setAttribute('aria-pressed', prev ? 'true' : 'false');
          toast(`操作失败：${errorMessage(err)}`, { kind: 'danger' });
        } finally {
          goodBtn.disabled = false;
        }
      },
    });
  }

  const body = h('div', { class: 'image-card-body' },
    h('div', { class: 'image-card-meta tabular' }, `第 ${idx} 张 · ${singleCostText(image)}`),
    chipsBox,
    h('div', { class: 'image-card-actions' },
      goodBtn || h('span'),
      !hideDetailLink ? h('a', {
        href: image.direct_url || `/i/${image.id}`, 'data-link': '',
        class: 'btn btn-ghost btn-sm',
      }, '详情') : h('span'),
      extraActions || null,
    ),
    extraBody || null,
    snippet ? renderSnippet(snippet, query) : null,
  );
  card.append(body);

  // 点击卡片空白区也打开详情（交互元素除外）
  card.addEventListener('click', (e) => {
    if (e.defaultPrevented) return;
    if (e.target.closest('a, button, input, label, select, textarea')) return;
    if (opts.onCardClick) { opts.onCardClick(image, e); return; }
    if (!opts.disableCardClick) {
      navigate(mediaHref || image.direct_url || `/i/${image.id}`);
    }
  });

  return card;
}

export function renderPickCard(image, { selected = false, onToggle, disabled = false, disabledText = '', ctx } = {}) {
  const modelName = image.model_display_name || image.model_key || '模型';
  const idx = image.idx || 1;
  const input = h('input', {
    type: 'checkbox', checked: selected, disabled,
    'aria-label': `选择：${modelName} 第 ${idx} 张`,
    onchange: () => { if (onToggle) onToggle(image, input.checked); },
    onclick: (e) => e.stopPropagation(),
  });
  const card = h('label', {
    class: `based-on-pick${selected ? ' selected' : ''}${disabled ? ' disabled' : ''}`,
    style: { cursor: disabled ? 'not-allowed' : 'pointer', opacity: disabled ? '.65' : '1' },
  },
  image.image_url ? h('img', { src: image.image_url, alt: `${modelName} 第 ${idx} 张`, loading: 'lazy' }) : h('div', { class: 'skeleton', style: { aspectRatio: '1 / 1' } }),
  h('span', { style: { display: 'flex', alignItems: 'center', gap: '5px' } }, input, `${modelName} · 第 ${idx} 张`),
  disabled && disabledText ? h('span', { class: 'muted small' }, disabledText) : null,
  );
  return card;
}

export { openGoodNote };

export function createCompareCheckbox(image, ctx, { label = '' } = {}) {
  const modelName = image.model_display_name || image.model_key || '模型';
  const idx = image.idx || 1;
  const input = h('input', {
    type: 'checkbox',
    'aria-label': `加入对比：${modelName} 第 ${idx} 张`,
    onchange: () => toggleCompare(image.id),
  });
  const wrap = h('label', { class: 'checkbox-row', style: { minHeight: 'auto' }, title: '加入对比', onclick: (e) => e.stopPropagation() },
    input, label ? h('span', { class: 'small muted' }, label) : null);
  const sync = () => { input.checked = getCompareIds().includes(Number(image.id)); };
  const off = on('compare', sync);
  if (ctx && ctx.track) ctx.track(off);
  sync();
  return wrap;
}
