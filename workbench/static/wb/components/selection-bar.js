// 吸底批量操作条：对比 / 定稿 / 取消选择
import { api, errorMessage } from '../api.js';
import { h, btn, toast, clear } from '../ui.js';
import { on, getCompareIds, clearCompare } from '../store.js';
import { navigate } from '../router.js';

export function compareUrl(ids) {
  return `/compare?images=${ids.join(',')}`;
}

export function renderSelectionBar({ onChanged, allowFinalize = true, ctx } = {}) {
  const el = h('div', {
    class: 'selection-bar', hidden: true, role: 'region', 'aria-label': '已选图片操作',
  });
  let finalizing = false;

  function render() {
    const ids = getCompareIds();
    el.hidden = ids.length === 0;
    if (!ids.length) { clear(el); return; }
    const count = ids.length;
    const compareDisabled = count < 2 || finalizing;
    const finalizeBtn = allowFinalize
      ? btn('定稿', {
        kind: 'secondary', size: 'sm', busy: finalizing, disabled: finalizing,
        onClick: async () => {
          if (finalizing) return;
          finalizing = true;
          render();
          try {
            const res = await api.post('/api/wb/images/finalize-batch', { image_ids: ids });
            const done = (res && Array.isArray(res.finalized)) ? res.finalized.length : 0;
            const skipped = (res && Array.isArray(res.skipped)) ? res.skipped.length : 0;
            if (done === 0) {
              toast(skipped ? `没有可定稿的成功图（另有 ${skipped} 张未成功，未定稿）` : '未定稿任何图片', { kind: 'warn' });
            } else if (skipped > 0) {
              toast(`已定稿 ${done} 张成功图（另有 ${skipped} 张未成功，未定稿）`, { kind: 'ok' });
            } else {
              toast(`已定稿 ${done} 张`, { kind: 'ok' });
            }
            if (onChanged) await onChanged(res);
          } catch (err) {
            toast(`定稿失败：${errorMessage(err)}`, { kind: 'danger' });
          } finally {
            finalizing = false;
            render();
          }
        },
      })
      : null;

    clear(el);
    el.append(
      h('div', { class: 'selection-info' },
        `已选 ${count} 张（图片，可跨项目/文件夹）`,
        count === 1 ? h('span', { class: 'selection-note', style: { marginLeft: '8px' } }, '再选 1 张即可对比') : null,
      ),
      h('div', { class: 'selection-actions' },
        btn(`对比（${count}）`, {
          kind: 'primary', size: 'sm', ariaDisabled: count < 2,
          title: count < 2 ? '至少选择 2 张才能对比' : '',
          onClick: () => {
            if (count < 2) return;
            navigate(compareUrl(getCompareIds()));
          },
        }),
        finalizeBtn,
        btn('取消选择', { kind: 'ghost', size: 'sm', disabled: finalizing, onClick: () => clearCompare() }),
      ),
    );
  }

  const off = on('compare', render);
  if (ctx && ctx.track) ctx.track(off);
  render();
  return el;
}
