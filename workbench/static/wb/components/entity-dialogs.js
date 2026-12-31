// 项目 / 文件夹 新建、重命名与删除二次确认（文案按 design-spec §6.14）
import { api, errorMessage } from '../api.js';
import { h, btn, toast, openModal, confirmDialog, charLen } from '../ui.js';
import { refreshNav, refreshReviewCount, clearRecentFolder, getRecentFolder } from '../store.js';

function nameError(kind, value) {
  const label = kind === 'project' ? '项目名称' : '文件夹名称';
  const trimmed = String(value || '').trim();
  const len = charLen(trimmed);
  if (!trimmed) return kind === 'project' ? '请输入项目名称' : '请输入文件夹名称';
  if (len > 50) return `${label}不能超过 50 个字符`;
  return '';
}

export function openNameDialog({
  kind = 'project', mode = 'create', initial = '', projectId = null, onDone,
}) {
  const isProject = kind === 'project';
  const title = `${mode === 'create' ? '新建' : '重命名'}${isProject ? '项目' : '文件夹'}`;
  const label = isProject ? '项目名称（必填）' : '文件夹名称（必填）';
  const input = h('input', {
    class: 'input', type: 'text', value: initial || '', 'aria-label': label,
    placeholder: isProject ? '例如：我的项目' : '例如：我的文件夹',
    autocomplete: 'off',
  });
  const errorEl = h('div', { class: 'field-error', role: 'alert', hidden: true });
  const saveBtn = btn(mode === 'create' ? '创建' : '保存', { kind: 'primary', onClick: () => submit() });
  const cancelBtn = btn('取消', { kind: 'secondary', onClick: () => modal.close(null) });
  let busy = false;

  function setError(msg) {
    errorEl.hidden = !msg;
    errorEl.textContent = msg ? `⚠ ${msg}` : '';
    input.setAttribute('aria-invalid', msg ? 'true' : 'false');
  }

  function validate() {
    const msg = nameError(kind, input.value);
    setError(msg);
    saveBtn.disabled = !!msg || busy;
    return !msg;
  }

  async function submit() {
    if (busy) return;
    if (!validate()) { input.focus(); return; }
    busy = true;
    saveBtn.disabled = true;
    saveBtn.setAttribute('aria-busy', 'true');
    saveBtn.textContent = '保存中…';
    const name = input.value.trim();
    try {
      let result;
      if (isProject && mode === 'create') {
        const res = await api.post('/api/wb/projects', { name });
        result = res.project || res;
        toast('已创建项目', { kind: 'ok' });
      } else if (isProject) {
        const res = await api.patch(`/api/wb/projects/${projectId}`, { name });
        result = res.project || res;
        toast('已重命名项目', { kind: 'ok' });
      } else if (mode === 'create') {
        const res = await api.post(`/api/wb/projects/${projectId}/folders`, { name });
        result = res.folder || res;
        toast('已创建文件夹', { kind: 'ok' });
      } else {
        const res = await api.patch(`/api/wb/folders/${projectId}`, { name });
        result = res.folder || res;
        toast('已重命名文件夹', { kind: 'ok' });
      }
      refreshNav();
      busy = false;
      modal.close(result);
      if (onDone) onDone(result);
    } catch (err) {
      busy = false;
      saveBtn.disabled = false;
      saveBtn.removeAttribute('aria-busy');
      saveBtn.textContent = mode === 'create' ? '创建' : '保存';
      if (err && err.status === 409) {
        setError(isProject ? '已存在同名项目，请换一个名称' : '同一项目下已有同名文件夹，请换一个名称');
      } else if (err && err.status === 422) {
        setError((err.message || '').trim() || nameError(kind, input.value));
      } else {
        setError(`保存失败：${errorMessage(err)}`);
      }
      input.focus();
    }
  }

  input.addEventListener('input', () => { if (!saveBtn.getAttribute('aria-busy')) validate(); });
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); submit(); } });

  const content = h('div', { class: 'form-grid' },
    h('div', { class: 'field' },
      h('label', { class: 'field-label' }, label),
      input,
      h('div', { class: 'field-help' }, '1–50 个字符'),
      errorEl,
    ),
  );
  const modal = openModal({
    title, size: 'sm', content, footer: [cancelBtn, saveBtn],
    initialFocus: input,
  });
  setTimeout(() => {
    input.focus();
    if (initial) input.select();
  }, 0);
  validate();
  return modal;
}

export async function deleteFolderFlow(folder, { onDone } = {}) {
  const name = folder.name || '文件夹';
  const body = h('div', { class: 'form-grid' },
    h('div', {}, '只删除文件夹归类，不删除图片与使用记录，文件夹内图片变为未归类。'),
    h('div', { class: 'modal-note' }, '该文件夹的对话与提示词版本将不再显示；已有图片仍可在「全部图片」、搜索与原链接中打开。'),
  );
  const ok = await confirmDialog({
    title: `删除文件夹「${name}」？`,
    body,
    confirmText: '删除文件夹',
    cancelText: '取消',
    danger: true,
    destructive: true,
  });
  if (!ok) return false;
  try {
    await api.del(`/api/wb/folders/${folder.id}`);
    toast('已删除文件夹', { kind: 'ok' });
    const recent = getRecentFolder();
    if (recent && recent.folderId === Number(folder.id)) clearRecentFolder();
    refreshNav();
    refreshReviewCount();
    if (onDone) onDone();
    return true;
  } catch (err) {
    toast(`删除文件夹失败：${errorMessage(err)}`, { kind: 'danger' });
    return false;
  }
}

export async function deleteProjectFlow(project, { folderCount = 0, onDone } = {}) {
  const name = project.name || '项目';
  const count = Number(folderCount) || 0;
  const body = h('div', { class: 'form-grid' },
    h('div', {}, '只删除项目与文件夹归类，不删除图片与使用记录，其中的图片变为未归类。'),
  );
  const ok = await confirmDialog({
    title: `删除项目「${name}」及其 ${count} 个文件夹？`,
    body,
    confirmText: '删除项目',
    cancelText: '取消',
    danger: true,
    destructive: true,
  });
  if (!ok) return false;
  try {
    await api.del(`/api/wb/projects/${project.id}`);
    toast('已删除项目', { kind: 'ok' });
    const recent = getRecentFolder();
    if (recent && recent.projectId === Number(project.id)) clearRecentFolder();
    refreshNav();
    refreshReviewCount();
    if (onDone) onDone();
    return true;
  } catch (err) {
    toast(`删除项目失败：${errorMessage(err)}`, { kind: 'danger' });
    return false;
  }
}
