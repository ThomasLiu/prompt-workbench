// 通用 DOM 构建、格式化、提示、模态、菜单与下载工具
import { api } from './api.js';

/* ------------------------------ DOM 构建 ------------------------------ */

export function appendChildren(parent, children) {
  for (const child of children) {
    if (child === null || child === undefined || child === false || child === true) continue;
    if (Array.isArray(child)) { appendChildren(parent, child); continue; }
    if (child instanceof Node) { parent.appendChild(child); continue; }
    parent.appendChild(document.createTextNode(String(child)));
  }
}

export function h(tag, props, ...children) {
  if (props === undefined || props === null || typeof props !== 'object' || Array.isArray(props) || props instanceof Node) {
    if (props !== undefined && props !== null) children.unshift(props);
    props = {};
  }
  const el = document.createElement(tag);
  for (const [key, val] of Object.entries(props)) {
    if (val === undefined || val === null) continue;
    if (key === 'class' || key === 'className') {
      el.className = Array.isArray(val) ? val.filter(Boolean).join(' ') : String(val);
    } else if (key === 'dataset') {
      Object.assign(el.dataset, val);
    } else if (key === 'style') {
      if (typeof val === 'string') el.style.cssText = val;
      else for (const [k, v] of Object.entries(val)) {
        if (v === null || v === undefined) continue;
        if (k.startsWith('--')) el.style.setProperty(k, String(v));
        else el.style[k] = v;
      }
    } else if (key === 'ref' && typeof val === 'function') {
      val(el);
    } else if (key.startsWith('on') && typeof val === 'function') {
      el.addEventListener(key.slice(2).toLowerCase(), val);
    } else if (val === false) {
      continue;
    } else if (key === 'value') {
      el.value = val;
    } else if (key === 'checked' || key === 'disabled' || key === 'selected' || key === 'readOnly' || key === 'required' || key === 'multiple' || key === 'hidden' || key === 'open') {
      el[key] = Boolean(val);
      if (val === true) el.setAttribute(key.toLowerCase(), '');
    } else if (val === true) {
      el.setAttribute(key, '');
    } else {
      el.setAttribute(key, String(val));
    }
  }
  appendChildren(el, children);
  return el;
}

export function clear(node) {
  while (node && node.firstChild) node.removeChild(node.firstChild);
  return node;
}

export function mount(node, ...children) {
  clear(node);
  appendChildren(node, children);
  return node;
}

/* ------------------------------ 图标 ------------------------------ */

const ICONS = {
  search: [['circle', { cx: 11, cy: 11, r: 7 }], ['line', { x1: 21, y1: 21, x2: 16.65, y2: 16.65 }]],
  warning: [['path', { d: 'M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z' }], ['line', { x1: 12, y1: 9, x2: 12, y2: 13 }], ['line', { x1: 12, y1: 17, x2: 12.01, y2: 17 }]],
  x: [['line', { x1: 18, y1: 6, x2: 6, y2: 18 }], ['line', { x1: 6, y1: 6, x2: 18, y2: 18 }]],
  plus: [['line', { x1: 12, y1: 5, x2: 12, y2: 19 }], ['line', { x1: 5, y1: 12, x2: 19, y2: 12 }]],
  minus: [['line', { x1: 5, y1: 12, x2: 19, y2: 12 }]],
  more: [['circle', { cx: 12, cy: 5, r: 1.6 }], ['circle', { cx: 12, cy: 12, r: 1.6 }], ['circle', { cx: 12, cy: 19, r: 1.6 }]],
  back: [['polyline', { points: '15 18 9 12 15 6' }]],
  'chevron-down': [['polyline', { points: '6 9 12 15 18 9' }]],
  'chevron-right': [['polyline', { points: '9 18 15 12 9 6' }]],
  copy: [['rect', { x: 9, y: 9, width: 13, height: 13, rx: 2 }], ['path', { d: 'M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1' }]],
  download: [['path', { d: 'M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4' }], ['polyline', { points: '7 10 12 15 17 10' }], ['line', { x1: 12, y1: 15, x2: 12, y2: 3 }]],
  image: [['rect', { x: 3, y: 3, width: 18, height: 18, rx: 2 }], ['circle', { cx: 8.5, cy: 8.5, r: 1.5 }], ['polyline', { points: '21 15 16 10 5 21' }]],
  folder: [['path', { d: 'M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z' }]],
  menu: [['line', { x1: 3, y1: 6, x2: 21, y2: 6 }], ['line', { x1: 3, y1: 12, x2: 21, y2: 12 }], ['line', { x1: 3, y1: 18, x2: 21, y2: 18 }]],
  check: [['polyline', { points: '20 6 9 17 4 12' }]],
  external: [['path', { d: 'M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6' }], ['polyline', { points: '15 3 21 3 21 9' }], ['line', { x1: 10, y1: 14, x2: 21, y2: 3 }]],
};

const SVG_NS = 'http://www.w3.org/2000/svg';

export function icon(name, size = 16) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('width', String(size));
  svg.setAttribute('height', String(size));
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '2');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('focusable', 'false');
  svg.classList.add('icon');
  for (const [tag, attrs] of ICONS[name] || []) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    svg.appendChild(node);
  }
  return svg;
}

export function spinner() {
  return h('span', { class: 'spinner', 'aria-hidden': 'true' });
}

/* ------------------------------ 时间与金额 ------------------------------ */

const DTF = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
});

export function beijingParts(iso) {
  if (!iso) return null;
  const d = iso instanceof Date ? iso : new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  const out = {};
  for (const part of DTF.formatToParts(d)) {
    if (part.type !== 'literal') out[part.type] = part.value;
  }
  if (out.hour === '24') out.hour = '00';
  return out;
}

export function bjDayKey(iso) {
  const p = beijingParts(iso);
  return p ? `${p.year}-${p.month}-${p.day}` : '';
}

export function todayKey() {
  return bjDayKey(new Date());
}

export function yesterdayKey() {
  const d = new Date(Date.now() - 24 * 3600 * 1000);
  return bjDayKey(d);
}

const currentYear = () => (beijingParts(new Date()) || {}).year || '';

export function fmtShort(iso) {
  const p = beijingParts(iso);
  if (!p) return '';
  const datePart = p.year === currentYear() ? `${p.month}-${p.day}` : `${p.year}-${p.month}-${p.day}`;
  return `${datePart} ${p.hour}:${p.minute}`;
}

export function fmtFull(iso) {
  const p = beijingParts(iso);
  if (!p) return '';
  return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}:${p.second}`;
}

export function fmtDate(iso) {
  const p = beijingParts(iso);
  return p ? `${p.year}-${p.month}-${p.day}` : '';
}

export function dayLabel(dayKey) {
  if (dayKey === todayKey()) return '今天';
  if (dayKey === yesterdayKey()) return '昨天';
  return dayKey ? dayKey.slice(5) : '';
}

export function fmtYuan(cents) {
  if (cents === null || cents === undefined || Number.isNaN(Number(cents))) return '—';
  const n = Number(cents);
  const sign = n < 0 ? '-' : '';
  return `${sign}¥${(Math.abs(n) / 100).toFixed(2)}`;
}

export function priceText(cents) {
  if (cents === null || cents === undefined) return '无单价记录';
  return `${fmtYuan(cents)}/张`;
}

export function priceTextFromModal(model) {
  if (!model) return '无单价记录';
  if (typeof model.unit_price_cents === 'number') return priceText(model.unit_price_cents);
  return '无单价记录';
}

export function singleCostText(image) {
  if (!image) return '';
  const status = image.status;
  if (status === 'failed' || status === 'canceled') return '¥0.00';
  if (image.unit_price_cents === null || image.unit_price_cents === undefined) return '无单价记录';
  if (status === 'uncertain') return `${fmtYuan(image.unit_price_cents)} · 待核对`;
  return fmtYuan(image.unit_price_cents);
}

export function charLen(str) {
  return Array.from(String(str === null || str === undefined ? '' : str)).length;
}

export function limitError(value, max, emptyMessage = '') {
  const len = charLen(value);
  const trimmedLen = charLen(String(value || '').trim());
  if (emptyMessage && trimmedLen === 0) return { len, error: emptyMessage };
  if (len > max) return { len, error: `最多 ${max} 字（当前 ${len} 字）` };
  return { len, error: '' };
}

/* ------------------------------ 语义徽章 ------------------------------ */

export function chip(text, kind = 'neutral', attrs = {}) {
  return h('span', { class: `chip chip-${kind}`, ...attrs }, text);
}

export function itemStatusText(status) {
  switch (status) {
    case 'queued': return '排队中';
    case 'running': return '生成中';
    case 'succeeded': return '成功';
    case 'failed': return '生成失败';
    case 'uncertain': return '不确定 · 待核对';
    case 'canceled': return '已取消';
    default: return status || '';
  }
}

export function itemStatusChip(status) {
  const kind = status === 'succeeded' ? 'ok'
    : status === 'failed' ? 'danger'
      : status === 'uncertain' ? 'warn'
        : status === 'queued' || status === 'running' ? 'accent' : 'neutral';
  const text = status === 'queued' || status === 'running' ? '生成中' : itemStatusText(status);
  return chip(text, kind);
}

export function batchStatusText(status) {
  switch (status) {
    case 'queued': return '排队中';
    case 'running': return '生成中';
    case 'succeeded': return '成功';
    case 'partial': return '部分成功';
    case 'failed': return '失败';
    case 'uncertain': return '不确定';
    case 'canceled': return '已取消';
    default: return status || '';
  }
}

export function batchStatusChip(status) {
  const kind = status === 'succeeded' ? 'ok'
    : status === 'failed' ? 'danger'
      : status === 'uncertain' || status === 'partial' ? 'warn'
        : status === 'queued' || status === 'running' ? 'accent' : 'neutral';
  return chip(batchStatusText(status), kind);
}

export const REVIEW_STATE_TEXT = {
  none: '无',
  pending_owner: '待主人看',
  seen: '已看',
  returned: '已退回',
};

export function reviewStateChip(state) {
  switch (state) {
    case 'pending_owner': return chip('待主人看', 'warn');
    case 'seen': return chip('已看', 'neutral');
    case 'returned': return chip('已退回', 'danger');
    case 'none': return chip('无', 'neutral');
    default: return state ? chip(String(state), 'neutral') : null;
  }
}

export function originText(type) {
  switch (type) {
    case 'first': return '首次生成';
    case 'regenerate': return '重新生成';
    case 'based_on_image': return '基于某图';
    case 'library': return '旧提示词';
    default: return type || '';
  }
}

export function originChip(type) {
  const kind = type === 'based_on_image' ? 'accent' : 'neutral';
  return chip(originText(type), kind);
}

export function initiatorIsBot(initiator) {
  return !!initiator && initiator.type === 'bot';
}

export function initiatorChip(initiator) {
  if (!initiator) return null;
  if (initiator.type === 'bot') return chip(`发起方：${initiator.name}`, 'bot');
  return chip(`发起方：${initiator.name || '主人'}`, 'neutral');
}

export function finalizedChip(finalized) {
  if (!finalized) return null;
  if (finalized.by_type === 'bot') return chip(`已定稿（${finalized.by}）`, 'accent');
  return chip('定稿', 'accent');
}

/* ------------------------------ 通用控件 ------------------------------ */

export function link(href, text, opts = {}) {
  const { class: cls = '', external = false, title, ariaLabel, dataset } = opts;
  const attrs = { href, class: cls || undefined, title, 'aria-label': ariaLabel, dataset };
  if (external) {
    attrs.target = '_blank';
    attrs.rel = 'noopener noreferrer';
  } else {
    attrs['data-link'] = '';
  }
  return h('a', attrs, text);
}

export function btn(label, opts = {}) {
  const {
    kind = 'secondary', size = '', onClick, disabled = false, ariaDisabled = false,
    title, type = 'button', ariaLabel, ariaPressed, busy = false, id, block = false,
    iconName, iconSize = 14, dataset, className = '',
  } = opts;
  const classes = ['btn', `btn-${kind}`];
  if (size === 'sm') classes.push('btn-sm');
  if (block) classes.push('btn-block');
  if (kind === 'ghost' && !label && iconName) classes.push('btn-icon');
  if (className) classes.push(className);
  const attrs = {
    class: classes.join(' '),
    type,
    title,
    'aria-label': ariaLabel || (iconName && !label ? title : undefined),
    'aria-pressed': ariaPressed === undefined ? undefined : String(!!ariaPressed),
    'aria-disabled': ariaDisabled ? 'true' : undefined,
    // F-05：aria-disabled 的按钮移出 Tab 序（键盘不可聚焦；点击由各 handler 的 allowed 判定兜底）
    tabindex: ariaDisabled ? '-1' : undefined,
    'aria-busy': busy ? 'true' : undefined,
    disabled: disabled || busy ? true : undefined,
    id,
    dataset,
    onclick: onClick,
  };
  const children = [];
  if (busy) children.push(spinner());
  if (iconName) children.push(icon(iconName, iconSize));
  if (label) children.push(label);
  return h('button', attrs, ...children);
}

export function checkbox(props = {}) {
  const { checked = false, onChange, ariaLabel, disabled = false, title, id, name, value } = props;
  return h('input', {
    type: 'checkbox', checked, disabled, 'aria-label': ariaLabel, title, id, name, value,
    onchange: onChange,
  });
}

export function banner(opts) {
  const {
    kind = 'info', text, children, actions = [], dismissible = false, onDismiss, iconName,
  } = opts;
  const iconFor = { info: null, ok: 'check', warn: 'warning', danger: 'warning' };
  const ic = iconName === undefined ? iconFor[kind] : iconName;
  const el = h('div', { class: `banner banner-${kind}`, role: kind === 'danger' ? 'alert' : 'status' },
    ic ? h('span', { class: 'banner-icon' }, icon(ic, 16)) : null,
    h('div', { class: 'banner-body' },
      text ? h('div', {}, text) : null,
      children || null,
      actions.length ? h('div', { class: 'banner-actions' },
        actions.map((a) => (a.href
          ? link(a.href, a.label, { class: 'btn btn-sm btn-secondary' })
          : btn(a.label, { kind: a.kind || 'secondary', size: 'sm', onClick: a.onClick })))) : null,
    ),
    dismissible ? h('button', {
      class: 'banner-close', type: 'button', 'aria-label': '关闭提示',
      onclick: () => { el.remove(); if (onDismiss) onDismiss(); },
    }, icon('x', 14)) : null,
  );
  return el;
}

export function emptyState({ title, desc, actions = [], iconName = 'image' }) {
  return h('div', { class: 'empty-state' },
    h('span', { class: 'empty-icon' }, icon(iconName, 28)),
    h('div', { class: 'empty-title' }, title),
    desc ? h('div', { class: 'empty-desc' }, desc) : null,
    actions.length ? h('div', { class: 'empty-actions' },
      actions.map((a) => (a.href
        ? link(a.href, a.label, { class: `btn ${a.primary ? 'btn-primary' : 'btn-secondary'}` })
        : btn(a.label, { kind: a.primary ? 'primary' : 'secondary', onClick: a.onClick })))) : null,
  );
}

export function errorState({ title = '加载失败', message = '', onRetry, retryLabel = '重试' }) {
  return h('div', { class: 'error-state', role: 'alert' },
    h('span', { class: 'icon' }, icon('warning', 26)),
    h('div', { class: 'error-title' }, title),
    message ? h('div', { class: 'error-desc' }, message) : null,
    onRetry ? btn(retryLabel, { kind: 'secondary', size: 'sm', onClick: onRetry }) : null,
  );
}

export function skeletonLines(count = 3) {
  const box = h('div', { 'aria-hidden': 'true' });
  for (let i = 0; i < count; i += 1) box.append(h('div', { class: 'skeleton skeleton-line' }));
  return box;
}

export function skeletonCards(count = 6) {
  const box = h('div', { class: 'skeleton-grid', 'aria-busy': 'true', 'aria-label': '加载中' });
  for (let i = 0; i < count; i += 1) box.append(h('div', { class: 'skeleton skeleton-card-img' }));
  return box;
}

export function loadingBlock(label = '加载中…') {
  return h('div', { class: 'empty-state', 'aria-busy': 'true' },
    spinner(), h('div', { class: 'empty-desc' }, label));
}

/* ------------------------------ Toast ------------------------------ */

let toastTimer = null;

export function toast(message, opts = {}) {
  const root = document.getElementById('toast-root');
  if (!root) return;
  clearTimeout(toastTimer);
  const { kind = 'info', link: linkOpt, duration = 4200 } = opts;
  const el = h('div', { class: `toast toast-${kind}`, role: 'status', 'aria-live': 'polite' },
    h('div', { class: 'toast-body' },
      typeof message === 'string' ? message : null,
      linkOpt ? link(linkOpt.href, linkOpt.label, { class: 'toast-link' }) : null,
    ),
    h('button', {
      class: 'toast-close', type: 'button', 'aria-label': '关闭提示',
      onclick: () => el.remove(),
    }, icon('x', 14)),
  );
  if (typeof message !== 'string' && message instanceof Node) el.querySelector('.toast-body').prepend(message);
  clear(root);
  root.append(el);
  toastTimer = setTimeout(() => el.remove(), duration);
}

/* ------------------------------ 模态 ------------------------------ */

let modalSeq = 0;
const modalStack = [];

function focusables(root) {
  return Array.from(root.querySelectorAll(
    'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
  )).filter((el) => el.offsetParent !== null || el === document.activeElement);
}

export function openModal({
  title, size = 'md', content, footer, destructive = false, dismissOnScrim = !destructive,
  onClose, initialFocus, ariaLabel,
}) {
  const root = document.getElementById('modal-root');
  const prevFocus = document.activeElement;
  const titleId = `modal-title-${++modalSeq}`;
  const scrim = h('div', { class: 'modal-scrim' });
  const dialog = h('div', {
    class: `modal modal-${size}`, role: 'dialog', 'aria-modal': 'true',
    'aria-labelledby': title ? titleId : undefined, 'aria-label': title ? undefined : (ariaLabel || '对话框'),
  });
  const closeBtn = h('button', {
    class: 'btn btn-ghost btn-icon modal-close', type: 'button', 'aria-label': '关闭对话框',
    onclick: () => close('dismiss'),
  }, icon('x', 16));
  const head = h('div', { class: 'modal-head' },
    title ? h('div', { class: 'modal-title', id: titleId }, title) : h('div'),
    closeBtn,
  );
  const body = h('div', { class: 'modal-body' });
  if (content instanceof Node) body.append(content);
  else if (typeof content === 'string') body.append(h('div', {}, content));
  else if (Array.isArray(content)) body.append(...content.filter(Boolean));
  dialog.append(head, body);
  if (footer) dialog.append(h('div', { class: 'modal-foot' }, footer));
  scrim.append(dialog);
  root.append(scrim);

  let closed = false;
  function onKeydown(e) {
    if (modalStack[modalStack.length - 1] !== entry) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      close('dismiss');
      return;
    }
    if (e.key === 'Tab') {
      const list = focusables(dialog);
      if (!list.length) { e.preventDefault(); return; }
      const first = list[0];
      const last = list[list.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  }

  function close(result) {
    if (closed) return;
    closed = true;
    document.removeEventListener('keydown', onKeydown, true);
    const idx = modalStack.indexOf(entry);
    if (idx >= 0) modalStack.splice(idx, 1);
    scrim.remove();
    if (prevFocus && typeof prevFocus.focus === 'function' && document.contains(prevFocus)) {
      try { prevFocus.focus(); } catch { /* ignore */ }
    }
    if (typeof onClose === 'function') onClose(result);
  }

  const entry = { close, el: dialog, body };
  modalStack.push(entry);
  scrim.addEventListener('mousedown', (e) => {
    if (e.target === scrim && dismissOnScrim) close('dismiss');
  });
  document.addEventListener('keydown', onKeydown, true);

  setTimeout(() => {
    let target = null;
    if (typeof initialFocus === 'function') target = initialFocus(dialog);
    else if (initialFocus instanceof Node && dialog.contains(initialFocus)) target = initialFocus;
    else if (typeof initialFocus === 'string') target = dialog.querySelector(initialFocus);
    if (!target) target = focusables(body)[0] || focusables(dialog)[0] || dialog;
    if (target && typeof target.focus === 'function') {
      if (target === dialog) dialog.setAttribute('tabindex', '-1');
      target.focus();
    }
  }, 0);

  return entry;
}

export function confirmDialog({
  title, body, confirmText = '确认', cancelText = '取消', danger = false,
  destructive = danger, extra, size = 'sm', confirmDisabled = false,
}) {
  return new Promise((resolve) => {
    let result = false;
    const cancelBtn = btn(cancelText, { kind: 'secondary', onClick: () => modal.close(false) });
    const confirmBtn = btn(confirmText, {
      kind: danger ? 'danger-solid' : 'primary', disabled: confirmDisabled,
      onClick: () => { result = true; modal.close(true); },
    });
    const content = h('div', { class: 'form-grid' },
      typeof body === 'string' ? h('div', {}, body) : (body instanceof Node ? body : null),
      extra || null,
    );
    const modal = openModal({
      title, size, content,
      footer: [cancelBtn, confirmBtn],
      destructive,
      initialFocus: cancelBtn,
      onClose: () => resolve(result),
    });
    if (confirmBtn.disabled) confirmBtn.disabled = confirmDisabled;
  });
}

/* ------------------------------ 弹出菜单 ------------------------------ */

let activeMenu = null;

export function closeMenu() {
  if (activeMenu) {
    activeMenu.remove();
    document.removeEventListener('mousedown', activeMenu._outside, true);
    document.removeEventListener('keydown', activeMenu._key, true);
    activeMenu = null;
  }
}

export function openMenu(anchor, items, opts = {}) {
  closeMenu();
  const menu = h('div', { class: 'menu', role: 'menu', 'aria-label': opts.label || '菜单' });
  const buttons = [];
  for (const item of items) {
    if (!item) continue;
    const b = h('button', {
      class: `menu-item${item.danger ? ' danger' : ''}`, type: 'button', role: 'menuitem',
      disabled: item.disabled ? true : undefined,
      onclick: (e) => { e.stopPropagation(); closeMenu(); item.onClick(); },
    }, item.label);
    buttons.push(b);
    menu.append(b);
  }
  document.body.append(menu);
  const rect = anchor.getBoundingClientRect();
  const mw = menu.offsetWidth || 160;
  const mh = menu.offsetHeight || 120;
  let left = rect.left;
  if (left + mw > window.innerWidth - 8) left = window.innerWidth - mw - 8;
  let top = rect.bottom + 4;
  if (top + mh > window.innerHeight - 8) top = Math.max(8, rect.top - mh - 4);
  menu.style.left = `${Math.max(8, left)}px`;
  menu.style.top = `${top}px`;
  const outside = (e) => { if (!menu.contains(e.target) && e.target !== anchor && !anchor.contains(e.target)) closeMenu(); };
  const onKey = (e) => {
    if (e.key === 'Escape') { closeMenu(); anchor.focus(); return; }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const list = buttons.filter((b) => !b.disabled);
      if (!list.length) return;
      const idx = list.indexOf(document.activeElement);
      const next = e.key === 'ArrowDown' ? (idx + 1) % list.length : (idx - 1 + list.length) % list.length;
      list[next].focus();
    }
  };
  document.addEventListener('mousedown', outside, true);
  document.addEventListener('keydown', onKey, true);
  menu._outside = outside;
  menu._key = onKey;
  activeMenu = menu;
  (buttons.find((b) => !b.disabled) || menu).focus?.();
  return menu;
}

/* ------------------------------ 剪贴板与下载 ------------------------------ */

export async function copyText(text) {
  const value = String(text === null || text === undefined ? '' : text);
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch { /* 继续尝试备用方式 */ }
  try {
    const ta = document.createElement('textarea');
    ta.value = value;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.left = '-9999px';
    document.body.append(ta);
    ta.select();
    const ok = document.execCommand('copy');
    ta.remove();
    return ok;
  } catch {
    return false;
  }
}

export function absUrl(path) {
  try { return new URL(path, window.location.origin).href; } catch { return path; }
}

export function triggerDownload(url) {
  const a = h('a', { href: url, 'data-native': '', download: '', class: 'visually-hidden' });
  document.body.append(a);
  a.click();
  setTimeout(() => a.remove(), 500);
}

export function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = h('a', { href: url, download: filename || 'download', 'data-native': '', class: 'visually-hidden' });
  document.body.append(a);
  a.click();
  setTimeout(() => { a.remove(); URL.revokeObjectURL(url); }, 2000);
}

/* ------------------------------ 其他 ------------------------------ */

export function setPageTitle(name) {
  document.title = name ? `${name} · 提示词工作台` : '提示词工作台';
}

export function isTypingTarget(el) {
  if (!el) return false;
  const tag = el.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable;
}

export function debounce(fn, wait = 200) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), wait);
  };
}

export function makeClientToken(prefix = 'ct') {
  try {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') return `${prefix}-${window.crypto.randomUUID()}`;
  } catch { /* ignore */ }
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

export function safeFilename(name) {
  return String(name || '未命名').replace(/[\\/:*?"<>|\r\n]+/g, '_').trim() || '未命名';
}

export function apiErrorMessage(err, fallback = '操作失败') {
  if (err && typeof err.message === 'string' && err.message) return err.message;
  return fallback;
}
