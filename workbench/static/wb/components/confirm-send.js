// 「交给 bot 优化提示词」确认框（单图版 + 对比多图版）
import { api, errorMessage } from '../api.js';
import { h, btn, toast, openModal, spinner } from '../ui.js';
import { renderOverlayPng } from './overlay-render.js';

function truncate(str, n) {
  const chars = Array.from(String(str || ''));
  return chars.length > n ? `${chars.slice(0, n).join('')}…` : chars.join('');
}

function deliveryToast(message, folderName) {
  const status = message && message.delivery_status;
  if (status === 'failed') {
    toast(`评审请求已保存，但投递失败：${(message && message.delivery_error) || '未知原因'}`, { kind: 'danger', duration: 6000 });
  } else if (status === 'not_applicable') {
    toast(`评审请求已保存到「${folderName}」的对话；尚未设置对话助手，未投递。`, { kind: 'warn', duration: 6000 });
  } else {
    toast(`评审请求已发送到「${folderName}」的对话`, { kind: 'ok' });
  }
}

export function openSingleSendDialog({ image, annotations, assistantName, folder, onSent }) {
  const sorted = [...annotations].sort((a, b) => (a.seq || 0) - (b.seq || 0));
  const selected = new Set(sorted.map((a) => a.id));
  let busy = false;
  let sendBtn = null;
  let countEl = null;
  let errorEl = null;
  let itemsBox = null;

  function refresh() {
    if (countEl) countEl.textContent = `已选 ${selected.size} / ${sorted.length} 条`;
    if (sendBtn) {
      sendBtn.textContent = busy ? '正在生成预览并发送…' : `发送评审请求（${selected.size} 条）`;
      sendBtn.disabled = busy || selected.size === 0;
      if (busy) sendBtn.setAttribute('aria-busy', 'true'); else sendBtn.removeAttribute('aria-busy');
    }
    if (itemsBox) {
      for (const ann of sorted) {
        const cb = itemsBox.querySelector(`input[data-ann-id="${ann.id}"]`);
        if (cb) cb.checked = selected.has(ann.id);
      }
    }
  }

  async function send() {
    if (busy || selected.size === 0) return;
    busy = true;
    if (errorEl) errorEl.hidden = true;
    refresh();
    try {
      const chosen = sorted.filter((a) => selected.has(a.id));
      const overlay = await renderOverlayPng(image.image_url, chosen);
      const res = await api.post('/api/wb/review-requests', {
        folder_id: folder.id,
        images: [{
          image_id: image.id,
          annotation_ids: chosen.map((a) => a.id),
          overlay_preview_png_base64: overlay.base64,
          overlay_width: overlay.width,
          overlay_height: overlay.height,
        }],
      });
      modal.close(res);
      deliveryToast(res && res.message, folder.name);
      if (onSent) onSent(res);
    } catch (err) {
      busy = false;
      refresh();
      if (errorEl) {
        errorEl.hidden = false;
        errorEl.textContent = `发送失败：${errorMessage(err)}`;
      }
    }
  }

  itemsBox = h('div', { class: 'send-list' },
    sorted.map((ann) => {
      const cb = h('input', {
        type: 'checkbox', checked: true, 'data-ann-id': ann.id,
        onchange: () => {
          if (cb.checked) selected.add(ann.id); else selected.delete(ann.id);
          refresh();
        },
      });
      const text = ann.text || '';
      return h('div', { class: 'send-item' },
        h('div', { class: 'send-item-body' },
          h('label', { class: 'send-annot', style: { cursor: 'pointer' } },
            cb,
            h('span', { class: 'seq-badge sm' }, String(ann.seq)),
            h('span', { class: 'send-annot-text', title: text }, truncate(text, 60)),
          ),
        ),
      );
    }),
  );
  countEl = h('div', { class: 'send-summary' }, '');
  errorEl = h('div', { class: 'danger-block', role: 'alert', hidden: true });
  sendBtn = btn('发送评审请求（0 条）', { kind: 'primary', onClick: send });
  const cancelBtn = btn('取消', { kind: 'secondary', onClick: () => modal.close(null) });

  const content = h('div', { class: 'form-grid' },
    h('div', {}, `助手「${assistantName}」将收到这张图片、带序号的叠加预览图、你选的批注，以及当时的提示词和参数，给出新的提示词草稿。不会直接修改图片或生成新图。`),
    h('div', { class: 'field-label' }, '将发送的批注'),
    itemsBox,
    countEl,
    h('div', { class: 'send-dest' }, `将发到：文件夹「${folder.name}」的对话`),
    errorEl,
    h('div', { class: 'modal-note' }, '批注交给 bot 改提示词，不是像素修图；发送不产生生图费用。'),
  );

  const modal = openModal({
    title: '交给 bot 优化提示词？', size: 'md', content,
    footer: [cancelBtn, sendBtn],
    initialFocus: sendBtn,
  });
  refresh();
  return modal;
}

export function openCompareSendDialog({ cards, assistantName, onSent }) {
  // cards: [{ image, annotations, included, folder }]
  const state = cards.map((card) => ({
    card,
    annotations: [...(card.annotations || [])].sort((a, b) => (a.seq || 0) - (b.seq || 0)),
    selected: new Set((card.annotations || []).map((a) => a.id)),
  }));
  let busy = false;
  let sendBtn = null;
  let summaryEl = null;
  let destEl = null;
  let reasonEl = null;
  let errorEl = null;
  let listBox = null;

  function sendableEntries() {
    return state.filter((entry) => entry.card.included
      && entry.annotations.length > 0
      && entry.selected.size > 0);
  }

  function computeBlockReason() {
    const included = state.filter((entry) => entry.card.included);
    if (!included.length) return '请先勾选要包含的图片';
    if (!assistantName) return '请先在本机设置中设定对话助手。';
    const sendable = sendableEntries();
    if (!sendable.length) return '所选图片还没有可发送的批注。批注后才能交给 bot 优化提示词。';
    if (!sendable.some((entry) => entry.card.folder)) return '这些图片都未归类，没有可发送的对话。请先把图片归入文件夹。';
    return '';
  }

  function destFolder() {
    const entry = sendableEntries().find((e) => e.card.folder);
    return entry ? entry.card.folder : null;
  }

  function refresh() {
    const sendable = sendableEntries();
    const annCount = sendable.reduce((sum, entry) => sum + entry.selected.size, 0);
    const reason = computeBlockReason();
    if (summaryEl) summaryEl.textContent = `将发送 ${sendable.length} 张图片 · ${annCount} 条批注`;
    if (destEl) {
      const folder = destFolder();
      destEl.textContent = folder
        ? `将发到：文件夹「${folder.name}」的对话（按第 1 张包含且已归类的图片）`
        : '将发到：没有可发送的对话（所选图片未归类）';
    }
    if (reasonEl) {
      reasonEl.hidden = !reason;
      reasonEl.textContent = reason ? `⚠ ${reason}` : '';
    }
    if (sendBtn) {
      sendBtn.textContent = busy ? '正在生成预览并发送…' : `发送评审请求（${sendable.length} 张 · ${annCount} 条）`;
      sendBtn.disabled = busy || !!reason;
      if (busy) sendBtn.setAttribute('aria-busy', 'true'); else sendBtn.removeAttribute('aria-busy');
    }
    if (listBox) {
      for (const entry of state) {
        for (const ann of entry.annotations) {
          const cb = listBox.querySelector(`input[data-ann-id="${ann.id}"][data-image-id="${entry.card.image.id}"]`);
          if (cb) cb.checked = entry.selected.has(ann.id);
        }
      }
    }
  }

  async function send() {
    if (busy) return;
    const reason = computeBlockReason();
    if (reason) return;
    busy = true;
    if (errorEl) errorEl.hidden = true;
    refresh();
    try {
      const sendable = sendableEntries();
      const payloadImages = [];
      for (const entry of sendable) {
        const chosen = entry.annotations.filter((a) => entry.selected.has(a.id));
        const overlay = await renderOverlayPng(entry.card.image.image_url, chosen);
        payloadImages.push({
          image_id: entry.card.image.id,
          annotation_ids: chosen.map((a) => a.id),
          overlay_preview_png_base64: overlay.base64,
          overlay_width: overlay.width,
          overlay_height: overlay.height,
        });
      }
      const res = await api.post('/api/wb/review-requests', { images: payloadImages });
      const folder = destFolder();
      modal.close(res);
      if (res && res.message && res.message.id) {
        try { sessionStorage.setItem('wb.highlight_message', String(res.message.id)); } catch { /* ignore */ }
      }
      deliveryToast(res && res.message, folder ? folder.name : '文件夹');
      if (onSent) onSent(res, folder);
    } catch (err) {
      busy = false;
      refresh();
      if (errorEl) {
        errorEl.hidden = false;
        errorEl.textContent = `发送失败：${errorMessage(err)}`;
      }
    }
  }

  listBox = h('div', { class: 'send-list' });
  for (const entry of state) {
    if (!entry.card.included) continue;
    const img = entry.card.image;
    const modelName = img.model_display_name || img.model_key || '模型';
    const idx = img.idx || 1;
    const annNodes = entry.annotations.length
      ? entry.annotations.map((ann) => {
        const cb = h('input', {
          type: 'checkbox', checked: true, 'data-ann-id': ann.id, 'data-image-id': img.id,
          onchange: () => {
            if (cb.checked) entry.selected.add(ann.id); else entry.selected.delete(ann.id);
            refresh();
          },
        });
        const text = ann.text || '';
        return h('label', { class: 'send-annot', style: { cursor: 'pointer' } },
          cb,
          h('span', { class: 'seq-badge sm' }, String(ann.seq)),
          h('span', { class: 'send-annot-text', title: text }, truncate(text, 60)),
        );
      })
      : [h('div', { class: 'muted small' }, '（无批注）')];
    listBox.append(h('div', { class: 'send-item' },
      h('div', { class: 'send-item-thumb' },
        img.image_url ? h('img', { src: img.image_url, alt: `${modelName} 第 ${idx} 张` }) : null),
      h('div', { class: 'send-item-body' },
        h('div', { class: 'send-item-title' }, `${modelName} · 第 ${idx} 张`),
        ...annNodes,
      ),
    ));
  }

  sendBtn = btn('发送评审请求', { kind: 'primary', onClick: send });
  const cancelBtn = btn('取消', { kind: 'secondary', onClick: () => modal.close(null) });
  summaryEl = h('div', { class: 'send-summary' });
  destEl = h('div', { class: 'send-dest' });
  reasonEl = h('div', { class: 'send-reason', role: 'alert', hidden: true });
  errorEl = h('div', { class: 'danger-block', role: 'alert', hidden: true });

  const content = h('div', { class: 'form-grid' },
    h('div', {}, `助手「${assistantName || '未设置'}」将收到以下图片、带序号的叠加预览图、所选批注，以及各自的提示词与参数，给出新的提示词草稿。不会直接生成新图。`),
    listBox,
    summaryEl,
    destEl,
    reasonEl,
    errorEl,
    h('div', { class: 'modal-note' }, '批注交给 bot 改提示词，不是像素修图；发送不产生生图费用。'),
  );

  const modal = openModal({
    title: '交给 bot 优化提示词？', size: 'lg', content,
    footer: [cancelBtn, sendBtn],
    initialFocus: sendBtn,
  });
  refresh();
  return modal;
}
