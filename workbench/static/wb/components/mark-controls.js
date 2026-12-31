// 标记、备注、审阅与定稿的共用调用与对话框
import { api, errorMessage } from '../api.js';
import { h, btn, toast, openModal, charLen, REVIEW_STATE_TEXT } from '../ui.js';

export async function toggleGood(image) {
  const next = !(image.good && image.good.marked);
  const res = await api.put(`/api/wb/images/${image.id}/good`, { good: next });
  if (res && res.good) image.good = res.good;
  if (res && res.review) image.review = res.review;
  return next;
}

export async function markSeen(image) {
  const res = await api.post(`/api/wb/images/${image.id}/review/seen`, {});
  if (res && res.review) image.review = res.review;
  return res;
}

export async function finalizeImage(image) {
  const res = await api.post(`/api/wb/images/${image.id}/finalize`, {});
  if (res && res.finalized !== undefined) image.finalized = res.finalized;
  if (res && res.review) image.review = res.review;
  return res;
}

export async function unfinalizeImage(image) {
  const res = await api.del(`/api/wb/images/${image.id}/finalize`);
  image.finalized = null;
  if (res && res.review) image.review = res.review;
  return res;
}

export function openNoteModal({
  title, initial = '', max = 200, placeholder = '', helper = '', confirmText = '保存',
  required = false, requiredMessage = '请填写内容', errorPrefix = '保存失败', successToast = '',
  fieldLabel = '', onSubmit,
}) {
  return new Promise((resolve) => {
    let done = false;
    const ta = h('textarea', {
      class: 'textarea', rows: 3, placeholder, 'aria-label': fieldLabel || title,
      value: initial,
    });
    const count = h('span', { class: 'char-count' }, `${charLen(initial)}/${max}`);
    const errorEl = h('div', { class: 'field-error', role: 'alert', hidden: true });
    let busy = false;
    function validate() {
      const len = charLen(ta.value);
      count.textContent = `${len}/${max}`;
      count.classList.toggle('over', len > max);
      ta.setAttribute('aria-invalid', len > max ? 'true' : 'false');
      let msg = '';
      if (len > max) msg = `最多 ${max} 字（当前 ${len} 字）`;
      else if (required && ta.value.trim() === '') msg = requiredMessage;
      errorEl.hidden = !msg;
      errorEl.textContent = msg ? `⚠ ${msg}` : '';
      saveBtn.disabled = !!msg || busy;
      return !msg;
    }
    const saveBtn = btn(confirmText, { kind: 'primary', onClick: () => submit() });
    const cancelBtn = btn('取消', { kind: 'secondary', onClick: () => modal.close(null) });
    async function submit() {
      if (busy || !validate()) return;
      busy = true;
      saveBtn.disabled = true;
      saveBtn.setAttribute('aria-busy', 'true');
      saveBtn.textContent = '保存中…';
      errorEl.hidden = true;
      try {
        const result = await onSubmit(ta.value.trim());
        done = true;
        if (successToast) toast(successToast, { kind: 'ok' });
        modal.close(result);
        resolve(result);
      } catch (err) {
        busy = false;
        saveBtn.disabled = false;
        saveBtn.removeAttribute('aria-busy');
        saveBtn.textContent = confirmText;
        errorEl.hidden = false;
        errorEl.textContent = `⚠ ${errorPrefix}：${errorMessage(err)}`;
      }
    }
    ta.addEventListener('input', validate);
    const content = h('div', { class: 'form-grid' },
      fieldLabel ? h('label', { class: 'field-label' }, fieldLabel) : null,
      h('div', { class: 'field' }, ta,
        h('div', { class: 'field-help', style: { display: 'flex', justifyContent: 'space-between', gap: '8px' } },
          h('span', {}, helper || ''), count)),
      errorEl,
    );
    const modal = openModal({
      title, size: 'sm', content, footer: [cancelBtn, saveBtn],
      initialFocus: ta,
      onClose: (res) => { if (!done) resolve(null); else if (res !== undefined) resolve(res); },
    });
    validate();
    saveBtn.disabled = required ? ta.value.trim() === '' : false;
    setTimeout(() => ta.focus(), 0);
  });
}

export function openGoodNote(image, onSaved) {
  return openNoteModal({
    title: image.good && image.good.note ? '编辑备注' : '备注',
    fieldLabel: '备注（选填，最多 200 字）',
    initial: (image.good && image.good.note) || '',
    max: 200,
    placeholder: '写下为什么这张不错（选填，最多 200 字）',
    confirmText: '保存备注',
    errorPrefix: '保存失败',
    successToast: '备注已保存',
    onSubmit: async (note) => {
      const res = await api.put(`/api/wb/images/${image.id}/good`, { good: true, note });
      if (res && res.good) image.good = res.good;
      if (res && res.review) image.review = res.review;
      if (onSaved) onSaved(res);
      return res;
    },
  });
}

export function openReturnDialog(image, onDone) {
  return openNoteModal({
    title: '退回这张图片？',
    fieldLabel: '退回意见（选填，最多 200 字）',
    initial: (image.review && image.review.return_note) || '',
    max: 200,
    placeholder: '退回意见（选填，最多 200 字）——对话助手可读到',
    confirmText: '确认退回',
    errorPrefix: '退回失败',
    successToast: '',
    onSubmit: async (note) => {
      const res = await api.post(`/api/wb/images/${image.id}/review/return`, { note });
      if (res && res.review) image.review = res.review;
      toast('已退回', { kind: 'ok' });
      if (onDone) onDone(res);
      return res;
    },
  });
}

export function reviewStateLabel(state) {
  return REVIEW_STATE_TEXT[state] || '无';
}
