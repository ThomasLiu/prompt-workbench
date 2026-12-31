// 对话中的评审请求卡：图片缩略图、批注序号与文字、当时提示词/参数、投递状态
import { api, errorMessage } from '../api.js';
import {
  h, chip, btn, spinner, link, fmtShort, fmtFull, initiatorIsBot,
} from '../ui.js';

const detailCache = new Map();

async function loadDetail(rrid, force = false) {
  if (!force && detailCache.has(rrid)) return detailCache.get(rrid);
  const data = await api.get(`/api/wb/review-requests/${rrid}`);
  detailCache.set(rrid, data);
  return data;
}

const PARAM_ROWS = [
  ['size', '尺寸'], ['n', '张数'], ['seed', '随机种子'], ['negative_prompt', '负向词'], ['ref_image', '参考图来源'],
];

function stringifyValue(v) {
  if (v === null || v === undefined) return '';
  if (typeof v === 'object') return JSON.stringify(v);
  return String(v);
}

function paramItems(apiParams) {
  const recorded = (apiParams && apiParams.recorded) || {};
  const items = [];
  const used = new Set();
  for (const [key, label] of PARAM_ROWS) {
    if (Object.prototype.hasOwnProperty.call(recorded, key)) {
      used.add(key);
      items.push({ key, label, value: stringifyValue(recorded[key]), recorded: true });
    } else {
      items.push({ key, label, value: '未记录', recorded: false });
    }
  }
  for (const [key, val] of Object.entries(recorded)) {
    if (used.has(key)) continue;
    items.push({ key, label: key, value: stringifyValue(val), recorded: true });
  }
  return items;
}

export function renderReviewRequestCard({ message, hasAssistantReply = false, ageSeconds = 0, onRetry }) {
  const rrRef = message.review_request || {};
  const rrid = rrRef.id || message.review_request_id;
  const root = h('div', { class: 'rr-card' });
  const head = h('div', { class: 'rr-head' },
    h('span', { class: 'rr-title' }, '评审请求'),
    h('span', { class: 'muted' }, fmtShort(message.created_at)),
    h('span', { class: 'muted' }, `${rrRef.image_count ?? '…'} 张图片 · ${rrRef.annotation_count ?? '…'} 条批注`),
  );
  const statusBox = h('div', {});
  root.append(head, statusBox);
  const bodyBox = h('div', {});
  root.append(bodyBox);

  function renderStatus() {
    while (statusBox.firstChild) statusBox.removeChild(statusBox.firstChild);
    const status = message.delivery_status;
    if (status === 'pending') {
      statusBox.append(h('div', { class: 'rr-status' }, spinner(), h('span', {}, '已发送 · 等待助手回复…')));
    } else if (status === 'failed') {
      statusBox.append(h('div', { class: 'rr-status failed' },
        h('span', {}, `投递失败：${message.delivery_error || '未知原因'}`),
        onRetry ? btn('重试', { kind: 'secondary', size: 'sm', onClick: () => onRetry(message) }) : null,
      ));
    } else if (status === 'not_applicable') {
      statusBox.append(h('div', { class: 'rr-status' },
        h('span', {}, message.delivery_error || '尚未设置对话助手，消息未投递。'),
      ));
    } else if (status === 'delivered' && !hasAssistantReply) {
      const stale = ageSeconds > 60;
      statusBox.append(h('div', { class: 'rr-status' },
        spinner(),
        h('span', {}, stale
          ? '助手暂未回复。你可以继续等待。'
          : '已发送 · 等待助手回复…'),
        stale ? link('/settings/local', '去本机设置') : null,
      ));
    }
  }

  function renderBody() {
    while (bodyBox.firstChild) bodyBox.removeChild(bodyBox.firstChild);
    if (!rrid) {
      bodyBox.append(h('div', { class: 'rr-status failed' }, '评审请求信息缺失'));
      return;
    }
    bodyBox.append(h('div', { class: 'muted small' }, '正在加载评审请求…'));
    loadDetail(rrid).then(async (data) => {
      const rr = (data && data.review_request) || data || {};
      const images = Array.isArray(rr.images) ? rr.images : [];
      const headSummary = head.querySelectorAll('.muted')[1];
      if (headSummary) {
        const annCount = rr.annotation_count ?? images.reduce((s, im) => s + ((im.annotations || []).length), 0);
        headSummary.textContent = `${rr.image_count ?? images.length} 张图片 · ${annCount} 条批注`;
      }
      // 补全每张图的张序号（ReviewImage 可能不含 idx）
      const extras = await Promise.all(images.map(async (im) => {
        if (im.idx || im.annotation_count !== undefined) return im;
        try {
          const d = await api.get(`/api/wb/images/${im.image_id}`);
          const detail = d && d.image;
          return { ...im, idx: detail ? detail.idx : undefined };
        } catch {
          return im;
        }
      }));
      while (bodyBox.firstChild) bodyBox.removeChild(bodyBox.firstChild);
      if (!extras.length) {
        bodyBox.append(h('div', { class: 'muted small' }, '（没有图片）'));
        return;
      }
      for (const im of extras) {
        const modelName = (im.model && (im.model.display_name || im.model.model_name)) || '模型';
        const imgTitle = im.idx ? `${modelName} · 第 ${im.idx} 张` : modelName;
        const thumbSrc = im.overlay_url || im.image_url;
        const thumb = h('a', {
          class: 'rr-thumb', href: im.direct_url || `/i/${im.image_id}`, 'data-link': '',
          'aria-label': `打开图片：${imgTitle}`,
        }, thumbSrc ? h('img', { src: thumbSrc, alt: `${imgTitle} 预览`, loading: 'lazy' }) : null);
        const anns = Array.isArray(im.annotations) ? im.annotations : [];
        const annNodes = anns.length
          ? anns.map((ann) => h('div', { class: 'rr-annot' },
            h('span', { class: 'seq-badge sm' }, String(ann.seq)),
            h('span', { class: 'rr-annot-text' }, ann.text || ''),
            h('span', { class: 'muted small' }, ann.author ? ` · ${ann.author}` : ''),
          ))
          : [h('div', { class: 'muted small' }, '（无批注）')];
        const crossFolder = im.folder && rr.folder_id && im.folder.id !== rr.folder_id;
        const folderNode = !im.folder
          ? chip('未归类', 'warn')
          : crossFolder ? h('span', { class: 'muted small' }, `所属：${im.folder.name}`) : null;

        const prompt = im.prompt || {};
        const promptLabel = prompt.source === 'finalized'
          ? `敲定 ${prompt.label || (prompt.version_no ? `v${prompt.version_no}` : '')}`.trim()
          : 'bot 草稿';
        const promptText = h('div', { class: 'prompt-block collapsed', style: { display: '-webkit-box', WebkitLineClamp: '6', WebkitBoxOrient: 'vertical', overflow: 'hidden' } }, prompt.positive || '');
        let promptExpanded = false;
        const expandBtn = btn('展开', {
          kind: 'ghost', size: 'sm',
          onClick: () => {
            promptExpanded = !promptExpanded;
            promptText.style.display = promptExpanded ? 'block' : '-webkit-box';
            promptText.style.webkitLineClamp = promptExpanded ? 'unset' : '6';
            promptText.style.overflow = promptExpanded ? 'visible' : 'hidden';
            expandBtn.textContent = promptExpanded ? '收起' : '展开';
          },
        });
        const paramRows = paramItems(im.api_params).map((item) => h('div', { class: 'param-row' },
          h('span', { class: 'param-key mono' }, item.key),
          h('span', { class: `param-val${item.recorded ? '' : ' unrecorded'}` }, item.value),
        ));
        const details = h('details', { class: 'rr-details' },
          h('summary', {}, '当时的信息（提示词与参数）'),
          h('div', { class: 'rr-details-body' },
            h('div', { class: 'chip-row' }, chip(promptLabel, prompt.source === 'finalized' ? 'accent' : 'warn'),
              prompt.owner_finalized === false && prompt.source === 'finalized' ? chip('bot 草稿（未经主人敲定）', 'warn') : null),
            promptText,
            expandBtn,
            prompt.negative ? h('div', { class: 'quote-block' }, `负向词：${prompt.negative}`) : null,
            h('div', { class: 'info-desc' }, 'API 调用参数（未记录的项显示「未记录」）'),
            h('div', { class: 'param-table' }, paramRows),
            im.overlay_url ? h('a', { href: im.overlay_url, target: '_blank', rel: 'noopener noreferrer' }, '叠加预览图') : h('span', { class: 'muted small' }, '叠加预览图：无'),
          ),
        );
        bodyBox.append(h('div', { class: 'rr-item' },
          thumb,
          h('div', { class: 'rr-body' },
            h('div', { class: 'rr-item-title' },
              h('span', {}, imgTitle),
              im.direct_url ? link(im.direct_url, '打开图片') : null,
              folderNode,
            ),
            ...annNodes,
            details,
          ),
        ));
      }
    }).catch((err) => {
      while (bodyBox.firstChild) bodyBox.removeChild(bodyBox.firstChild);
      bodyBox.append(h('div', { class: 'rr-status failed' },
        h('span', {}, `评审请求加载失败：${errorMessage(err)}`),
        btn('重试', { kind: 'secondary', size: 'sm', onClick: () => { detailCache.delete(rrid); renderBody(); } }),
      ));
    });
  }

  renderStatus();
  renderBody();
  return root;
}

export function clearReviewRequestCache() {
  detailCache.clear();
}
