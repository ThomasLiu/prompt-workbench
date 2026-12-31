// 提示词草稿卡：正文/负向词/说明、编辑、复制、敲定确认
import { api, errorMessage } from '../api.js';
import {
  h, btn, chip, toast, clear, openModal, confirmDialog, copyText, charLen,
  fmtShort, limitError,
} from '../ui.js';

function versionLabelOf(draft, versions, finalizedVersion) {
  if (finalizedVersion && finalizedVersion.version_no) return finalizedVersion.label || `v${finalizedVersion.version_no}`;
  const found = (versions || []).find((v) => v.id === draft.finalized_version_id);
  if (found) return found.label || `v${found.version_no}`;
  return '';
}

export function renderDraftCard({
  draft, folderId, versions = [], nextVersionNo = 1, annotationSeqMap = null,
  onDraftChange, onFinalized, onViewVersion,
}) {
  const root = h('div', { class: 'draft-card' });
  let editing = false;
  let expanded = false;
  let saving = false;
  let saveError = '';
  let finalizedVersion = null;
  let localDraft = draft;

  function statusChip() {
    if (localDraft.status === 'finalized') {
      const label = versionLabelOf(localDraft, versions, finalizedVersion);
      return chip(label ? `已敲定 → ${label}` : '已敲定', 'ok');
    }
    if (localDraft.status === 'discarded') return chip('已废弃', 'neutral');
    return chip('草稿 · 未生效', 'neutral');
  }

  function copyDraft() {
    let text = localDraft.positive || '';
    if (localDraft.negative) text += `\n\n负向词：${localDraft.negative}`;
    if (localDraft.note) text += `\n\n说明：${localDraft.note}`;
    copyText(text).then((ok) => {
      if (ok) toast('已复制提示词', { kind: 'ok' });
      else toast('复制失败，请手动选择文本复制', { kind: 'danger' });
    });
  }

  async function doFinalize() {
    const currentMax = Math.max(0, ...(versions || []).map((v) => Number(v.version_no) || 0), nextVersionNo - 1);
    const nextNo = currentMax + 1;
    const ok = await confirmDialog({
      title: `敲定为 v${nextNo}？`,
      body: '敲定后内容不可修改，成为本文件夹的「当前敲定提示词」，生成面板将默认使用它。历史敲定版本仍可查看。',
      confirmText: '敲定',
      cancelText: '取消',
    });
    if (!ok) return;
    try {
      const res = await api.post(`/api/wb/folders/${folderId}/finalize`, { draft_id: localDraft.id });
      const version = res && res.version;
      if (res && res.draft) localDraft = res.draft;
      else { localDraft.status = 'finalized'; }
      finalizedVersion = version || null;
      toast(`已敲定为 v${version && version.version_no ? version.version_no : nextNo}`, { kind: 'ok' });
      render();
      if (onFinalized) onFinalized(version, localDraft);
      else if (onDraftChange) onDraftChange(localDraft);
    } catch (err) {
      toast(`敲定失败：${errorMessage(err)}`, { kind: 'danger' });
    }
  }

  function renderView() {
    const posId = `draft-pos-${localDraft.id || Math.random()}`;
    const posEl = h('div', {
      class: `draft-positive${!expanded ? ' collapsed' : ''}`, id: posId,
    }, localDraft.positive || '');
    const longPos = charLen(localDraft.positive || '') > 160 || /\n/.test(localDraft.positive || '');
    const expandBtn = longPos ? h('button', {
      class: 'link-btn', type: 'button',
      onclick: () => { expanded = !expanded; posEl.classList.toggle('collapsed', !expanded); expandBtn.textContent = expanded ? '收起 ▴' : '展开全文 ▾'; },
    }, expanded ? '收起 ▴' : '展开全文 ▾') : null;

    const blocks = [
      h('div', { class: 'draft-block' },
        h('div', { class: 'draft-block-label' }, '正文'),
        posEl,
        expandBtn ? h('div', { style: { marginTop: '4px' } }, expandBtn) : null,
      ),
    ];
    if (localDraft.negative) {
      blocks.push(h('div', { class: 'draft-block' },
        h('div', { class: 'draft-block-label' }, '负向词'),
        h('div', { class: 'draft-text' }, localDraft.negative),
      ));
    }
    if (localDraft.note) {
      blocks.push(h('div', { class: 'draft-block' },
        h('div', { class: 'draft-block-label' }, '说明'),
        h('div', { class: 'draft-text' }, localDraft.note),
      ));
    }
    if (Array.isArray(localDraft.cited_annotation_ids) && localDraft.cited_annotation_ids.length) {
      blocks.push(h('div', { class: 'draft-cited' },
        h('span', {}, '对应批注：'),
        ...localDraft.cited_annotation_ids.map((id) => {
          const seq = annotationSeqMap && annotationSeqMap.get ? annotationSeqMap.get(id) : null;
          return chip(seq ? `第 ${seq} 处` : `批注 #${id}`, 'annot');
        }),
      ));
    }

    const actions = [];
    if (localDraft.status === 'draft') {
      actions.push(btn('编辑', { kind: 'secondary', size: 'sm', onClick: () => { editing = true; saveError = ''; render(); } }));
      actions.push(btn('复制', { kind: 'secondary', size: 'sm', onClick: copyDraft }));
      actions.push(btn('敲定', { kind: 'primary', size: 'sm', onClick: doFinalize }));
    } else if (localDraft.status === 'finalized') {
      actions.push(btn('复制', { kind: 'secondary', size: 'sm', onClick: copyDraft }));
      const label = versionLabelOf(localDraft, versions, finalizedVersion);
      actions.push(btn(label ? `查看 ${label}` : '查看版本', {
        kind: 'ghost', size: 'sm',
        onClick: () => { if (onViewVersion) onViewVersion(localDraft.finalized_version_id); },
      }));
    } else {
      actions.push(btn('复制', { kind: 'secondary', size: 'sm', onClick: copyDraft }));
    }

    clear(root);
    root.classList.toggle('finalized', localDraft.status === 'finalized');
    root.append(
      h('div', { class: 'draft-head' },
        h('span', { class: 'draft-title' }, '提示词草稿'),
        statusChip(),
      ),
      h('div', { class: 'draft-meta' },
        `起草：${localDraft.author || '对话助手'} · ${fmtShort(localDraft.created_at)}`,
        localDraft.edited_at ? ` · 主人已编辑 · ${fmtShort(localDraft.edited_at)}` : '',
      ),
      ...blocks,
      h('div', { class: 'draft-actions' }, ...actions),
    );
  }

  function renderEdit() {
    const posTa = h('textarea', { class: 'textarea', rows: 8, 'aria-label': '提示词正文' });
    posTa.value = localDraft.positive || '';
    const negTa = h('textarea', { class: 'textarea', rows: 2, 'aria-label': '负向词' });
    negTa.value = localDraft.negative || '';
    const noteTa = h('textarea', { class: 'textarea', rows: 2, 'aria-label': '说明' });
    noteTa.value = localDraft.note || '';
    const posCount = h('span', { class: 'char-count' });
    const negCount = h('span', { class: 'char-count' });
    const noteCount = h('span', { class: 'char-count' });
    const posErr = h('div', { class: 'field-error', role: 'alert' });
    const negErr = h('div', { class: 'field-error', role: 'alert' });
    const noteErr = h('div', { class: 'field-error', role: 'alert' });
    const serverErr = h('div', { class: 'field-error', role: 'alert' });
    const saveBtn = btn('保存', { kind: 'primary', size: 'sm', onClick: save });
    const cancelBtn = btn('取消', { kind: 'secondary', size: 'sm', onClick: () => { editing = false; saveError = ''; render(); } });
    let valid = true;

    function autoGrow(ta) {
      ta.style.height = 'auto';
      ta.style.height = `${Math.min(ta.scrollHeight || 0, 320)}px`;
    }
    function validate() {
      const pos = limitError(posTa.value, 4000, '请填写提示词正文');
      const neg = limitError(negTa.value, 1000);
      const note = limitError(noteTa.value, 1000);
      posCount.textContent = `${pos.len}/4000`;
      posCount.classList.toggle('over', pos.len > 4000);
      posErr.hidden = !pos.error;
      posErr.textContent = pos.error ? `⚠ ${pos.error}` : '';
      negCount.textContent = `${neg.len}/1000`;
      negCount.classList.toggle('over', neg.len > 1000);
      negErr.hidden = !neg.error;
      negErr.textContent = neg.error ? `⚠ ${neg.error}` : '';
      noteCount.textContent = `${note.len}/1000`;
      noteCount.classList.toggle('over', note.len > 1000);
      noteErr.hidden = !note.error;
      noteErr.textContent = note.error ? `⚠ ${note.error}` : '';
      posTa.setAttribute('aria-invalid', pos.error ? 'true' : 'false');
      negTa.setAttribute('aria-invalid', neg.error ? 'true' : 'false');
      noteTa.setAttribute('aria-invalid', note.error ? 'true' : 'false');
      valid = !pos.error && !neg.error && !note.error;
      saveBtn.disabled = !valid || saving;
      return valid;
    }
    async function save() {
      if (saving || !validate()) return;
      saving = true;
      saveError = '';
      serverErr.hidden = true;
      saveBtn.disabled = true;
      saveBtn.setAttribute('aria-busy', 'true');
      saveBtn.textContent = '保存中…';
      try {
        const res = await api.patch(`/api/wb/drafts/${localDraft.id}`, {
          positive: posTa.value.trim(), negative: negTa.value, note: noteTa.value,
        });
        if (res && res.draft) localDraft = res.draft;
        else {
          localDraft.positive = posTa.value.trim();
          localDraft.negative = negTa.value;
          localDraft.note = noteTa.value;
          localDraft.edited_at = new Date().toISOString();
          localDraft.editor_name = '主人';
        }
        saving = false;
        editing = false;
        toast('草稿已保存（仍为草稿，未生效）', { kind: 'ok' });
        if (onDraftChange) onDraftChange(localDraft);
        render();
      } catch (err) {
        saving = false;
        saveBtn.disabled = false;
        saveBtn.removeAttribute('aria-busy');
        saveBtn.textContent = '保存';
        saveError = `保存失败：${errorMessage(err)}`;
        serverErr.hidden = false;
        serverErr.textContent = `⚠ ${saveError}`;
      }
    }

    posTa.addEventListener('input', () => { autoGrow(posTa); validate(); });
    negTa.addEventListener('input', () => { autoGrow(negTa); validate(); });
    noteTa.addEventListener('input', () => { autoGrow(noteTa); validate(); });

    clear(root);
    root.append(
      h('div', { class: 'draft-head' },
        h('span', { class: 'draft-title' }, '编辑提示词草稿'),
        statusChip(),
      ),
      h('div', { class: 'draft-edit-field' },
        h('label', { class: 'field-label' }, '提示词正文（必填）'), posTa, posErr,
        h('div', { style: { alignSelf: 'flex-end' } }, posCount),
      ),
      h('div', { class: 'draft-edit-field' },
        h('label', { class: 'field-label' }, '负向词（选填）'), negTa, negErr,
        h('div', { style: { alignSelf: 'flex-end' } }, negCount),
      ),
      h('div', { class: 'draft-edit-field' },
        h('label', { class: 'field-label' }, '说明（选填）'), noteTa, noteErr,
        h('div', { style: { alignSelf: 'flex-end' } }, noteCount),
      ),
      serverErr,
      h('div', { class: 'draft-actions' }, saveBtn, cancelBtn),
    );
    validate();
    autoGrow(posTa);
    setTimeout(() => posTa.focus(), 0);
  }

  function render() {
    if (editing) renderEdit(); else renderView();
  }

  render();
  return root;
}
