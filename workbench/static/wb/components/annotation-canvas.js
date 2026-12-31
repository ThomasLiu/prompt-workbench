// 批注画布：图片 + SVG 叠加层 + HTML 序号徽章 + 框选/圈画绘制（0–1 归一化坐标）
import { h, charLen } from '../ui.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const MAX_PATH_POINTS = 200;
const MIN_PIXEL = 12;

function svgEl(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  return node;
}

function clamp01(v) {
  return Math.max(0, Math.min(1, v));
}

function round4(v) {
  return Math.round(clamp01(v) * 10000) / 10000;
}

export function annotationAnchor(ann) {
  const g = ann && ann.geometry;
  if (!g) return { x: 0, y: 0 };
  if (ann.shape === 'rect') return { x: g.x ?? 0, y: g.y ?? 0 };
  const pt = Array.isArray(g.points) && g.points.length ? g.points[0] : [0, 0];
  return { x: pt[0] ?? 0, y: pt[1] ?? 0 };
}

export function renderAnnotCanvas({
  image, annotations = [], interactive = true, mode = 'none', selectedId = null,
  onDrawEnd, onTooSmall, onSelect, compact = false, ariaLabel = '',
}) {
  const modelName = image && (image.model_display_name || image.model_key) || '图片';
  const idx = image && image.idx || 1;
  const el = h('div', { class: 'annot-canvas', dataset: { imageId: image && image.id ? String(image.id) : '' } });
  const img = h('img', {
    class: 'annot-img', src: image ? image.image_url : '', alt: `${modelName} 第 ${idx} 张`,
    draggable: 'false',
  });
  const svg = svgEl('svg', {
    class: 'annot-svg', viewBox: '0 0 1000 1000', preserveAspectRatio: 'none', 'aria-hidden': 'true',
  });
  const badges = h('div', {
    class: 'annot-badges', role: 'img',
    'aria-label': ariaLabel || `图片批注层，共 ${annotations.length} 条批注`,
  });
  el.append(img, svg, badges);

  let currentMode = mode;
  let currentSelected = selectedId;
  let list = Array.isArray(annotations) ? annotations.slice() : [];
  let drawing = null;

  function shapeNode(ann, isPreview = false) {
    const g = ann.geometry || {};
    const cls = isPreview ? 'annot-preview' : `annot-shape${ann.id === currentSelected ? ' selected' : ''}`;
    if (ann.shape === 'rect') {
      const x = (g.x ?? 0) * 1000;
      const y = (g.y ?? 0) * 1000;
      const w = Math.max(0, (g.w ?? 0) * 1000);
      const hgt = Math.max(0, (g.h ?? 0) * 1000);
      const rect = svgEl('rect', {
        x: x.toFixed(2), y: y.toFixed(2), width: w.toFixed(2), height: hgt.toFixed(2), rx: 2,
        class: cls, 'vector-effect': 'non-scaling-stroke',
      });
      return rect;
    }
    const pts = Array.isArray(g.points) ? g.points : [];
    if (!pts.length) return svgEl('g');
    if (isPreview) {
      const poly = svgEl('polyline', {
        points: pts.map((p) => `${(p[0] * 1000).toFixed(1)},${(p[1] * 1000).toFixed(1)}`).join(' '),
        class: 'annot-preview', fill: 'none', 'vector-effect': 'non-scaling-stroke',
      });
      return poly;
    }
    const polygon = svgEl('polygon', {
      points: pts.map((p) => `${(p[0] * 1000).toFixed(1)},${(p[1] * 1000).toFixed(1)}`).join(' '),
      class: cls, 'vector-effect': 'non-scaling-stroke', 'data-ann-id': String(ann.id),
    });
    return polygon;
  }

  function renderShapes() {
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    const group = svgEl('g');
    for (const ann of list) {
      const node = shapeNode(ann, false);
      if (interactive && currentMode === 'none') {
        node.addEventListener('click', (e) => {
          e.stopPropagation();
          if (onSelect) onSelect(ann);
        });
      }
      group.appendChild(node);
    }
    svg.appendChild(group);
  }

  function renderBadges() {
    while (badges.firstChild) badges.removeChild(badges.firstChild);
    badges.setAttribute('aria-label', ariaLabel || `图片批注层，共 ${list.length} 条批注`);
    for (const ann of list) {
      const anchor = annotationAnchor(ann);
      const badge = h('button', {
        type: 'button', class: `annot-badge${compact ? ' compact' : ''}`,
        style: { left: `${clamp01(anchor.x) * 100}%`, top: `${clamp01(anchor.y) * 100}%` },
        title: `第 ${ann.seq} 处批注`, 'aria-label': `第 ${ann.seq} 处批注`,
        tabindex: interactive ? '0' : '-1',
        onclick: (e) => { e.stopPropagation(); if (onSelect) onSelect(ann); },
      }, String(ann.seq));
      badges.appendChild(badge);
    }
  }

  function renderAll() {
    renderShapes();
    renderBadges();
  }

  function previewGeometry() {
    if (!drawing) return null;
    const { start, cur, pts } = drawing;
    if (currentMode === 'rect') {
      return {
        x: round4(Math.min(start[0], cur[0])), y: round4(Math.min(start[1], cur[1])),
        w: round4(Math.abs(cur[0] - start[0])), h: round4(Math.abs(cur[1] - start[1])),
      };
    }
    return { points: pts.map((p) => [round4(p[0]), round4(p[1])]) };
  }

  function drawPreview() {
    const existing = svg.querySelector('.annot-preview');
    if (existing) existing.remove();
    if (!drawing) return;
    const g = previewGeometry();
    if (!g) return;
    const preview = shapeNode({ shape: currentMode, geometry: g }, true);
    svg.appendChild(preview);
  }

  function relative(e) {
    const rect = el.getBoundingClientRect();
    if (!rect.width || !rect.height) return { x: 0, y: 0, rect };
    return {
      x: clamp01((e.clientX - rect.left) / rect.width),
      y: clamp01((e.clientY - rect.top) / rect.height),
      rect,
    };
  }

  function onPointerDown(e) {
    if (!interactive || currentMode === 'none') return;
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    e.preventDefault();
    const { x, y } = relative(e);
    drawing = { pointerId: e.pointerId, start: [x, y], cur: [x, y], pts: [[x, y]], rect: el.getBoundingClientRect() };
    try { el.setPointerCapture(e.pointerId); } catch { /* ignore */ }
    el.classList.add('is-drawing');
    drawPreview();
  }

  function onPointerMove(e) {
    if (!drawing || (e.pointerId !== undefined && e.pointerId !== drawing.pointerId)) return;
    e.preventDefault();
    const { x, y, rect } = relative(e);
    drawing.cur = [x, y];
    if (currentMode === 'path') {
      const last = drawing.pts[drawing.pts.length - 1];
      const px = Math.hypot((x - last[0]) * rect.width, (y - last[1]) * rect.height);
      const threshold = Math.max(2, 0.015 * Math.min(rect.width, rect.height));
      if (px >= threshold && drawing.pts.length < MAX_PATH_POINTS) drawing.pts.push([x, y]);
    }
    drawPreview();
  }

  function finishDrawing(e, canceled = false) {
    if (!drawing) return;
    const state = drawing;
    drawing = null;
    try { el.releasePointerCapture(state.pointerId); } catch { /* ignore */ }
    el.classList.remove('is-drawing');
    const existing = svg.querySelector('.annot-preview');
    if (existing) existing.remove();
    if (canceled || (e && e.pointerId !== undefined && e.pointerId !== state.pointerId)) return;
    const rect = state.rect;
    if (currentMode === 'rect') {
      const x1 = Math.min(state.start[0], state.cur[0]);
      const x2 = Math.max(state.start[0], state.cur[0]);
      const y1 = Math.min(state.start[1], state.cur[1]);
      const y2 = Math.max(state.start[1], state.cur[1]);
      const pxW = (x2 - x1) * rect.width;
      const pxH = (y2 - y1) * rect.height;
      if (pxW < MIN_PIXEL && pxH < MIN_PIXEL) {
        if (onTooSmall) onTooSmall();
        return;
      }
      const geometry = {
        x: round4(x1), y: round4(y1),
        w: round4(x2 - x1), h: round4(y2 - y1),
      };
      if (onDrawEnd) onDrawEnd('rect', geometry);
    } else if (currentMode === 'path') {
      const pts = state.pts.slice();
      const last = pts[pts.length - 1];
      const cur = state.cur;
      const distPx = Math.hypot((cur[0] - last[0]) * rect.width, (cur[1] - last[1]) * rect.height);
      if (pts.length < MAX_PATH_POINTS && distPx > 1) pts.push([cur[0], cur[1]]);
      let minX = 1; let maxX = 0; let minY = 1; let maxY = 0;
      for (const p of pts) {
        minX = Math.min(minX, p[0]); maxX = Math.max(maxX, p[0]);
        minY = Math.min(minY, p[1]); maxY = Math.max(maxY, p[1]);
      }
      const pxW = (maxX - minX) * rect.width;
      const pxH = (maxY - minY) * rect.height;
      if (pts.length < 2 || (pxW < MIN_PIXEL && pxH < MIN_PIXEL)) {
        if (onTooSmall) onTooSmall();
        return;
      }
      const geometry = { points: pts.slice(0, MAX_PATH_POINTS).map((p) => [round4(p[0]), round4(p[1])]) };
      if (onDrawEnd) onDrawEnd('path', geometry);
    }
  }

  el.addEventListener('pointerdown', onPointerDown);
  el.addEventListener('pointermove', onPointerMove);
  el.addEventListener('pointerup', (e) => finishDrawing(e, false));
  el.addEventListener('pointercancel', (e) => finishDrawing(e, true));
  el.addEventListener('dragstart', (e) => e.preventDefault());

  function applyMode() {
    el.classList.toggle('drawing-mode', interactive && currentMode !== 'none');
    renderShapes();
  }

  renderAll();
  applyMode();

  return {
    el,
    setAnnotations(next) { list = Array.isArray(next) ? next.slice() : []; renderAll(); },
    setMode(nextMode) {
      currentMode = nextMode || 'none';
      drawing = null;
      const existing = svg.querySelector('.annot-preview');
      if (existing) existing.remove();
      applyMode();
    },
    setSelected(id) { currentSelected = id; renderShapes(); },
    getMode() { return currentMode; },
    destroy() { el.remove(); },
  };
}

export function validateAnnotationText(value) {
  const raw = String(value === null || value === undefined ? '' : value);
  const len = charLen(raw);
  if (raw.trim() === '') {
    return { len, valid: false, error: '请填写「问题 + 期望」' };
  }
  if (len > 500) {
    return { len, valid: false, error: `最多 500 字（当前 ${len} 字）` };
  }
  return { len, valid: true, error: '' };
}

export function annotationTextEditor({
  initial = '', saveLabel = '保存批注', onSave, onCancel, onInput, autoFocus = true,
}) {
  let busy = false;
  const ta = h('textarea', {
    class: 'textarea', rows: 3, placeholder: '问题 + 期望：描述这里哪里不对、希望怎么改（必填，1–500 字）',
    'aria-label': '批注文字（问题 + 期望）', value: initial,
  });
  const count = h('span', { class: 'char-count' }, `${charLen(initial)}/500`);
  const errorEl = h('div', { class: 'field-error', role: 'alert' });
  const saveBtn = h('button', { class: 'btn btn-primary btn-sm', type: 'button' }, saveLabel);
  const cancelBtn = h('button', { class: 'btn btn-secondary btn-sm', type: 'button' }, '取消');

  function validate() {
    const res = validateAnnotationText(ta.value);
    count.textContent = `${res.len}/500`;
    count.classList.toggle('over', res.len > 500);
    errorEl.hidden = !res.error;
    errorEl.textContent = res.error ? `⚠ ${res.error}` : '';
    ta.setAttribute('aria-invalid', res.error ? 'true' : 'false');
    saveBtn.disabled = !res.valid || busy;
    return res;
  }

  async function save() {
    if (busy) return;
    const res = validate();
    if (!res.valid) { ta.focus(); return; }
    busy = true;
    saveBtn.disabled = true;
    saveBtn.setAttribute('aria-busy', 'true');
    saveBtn.textContent = '保存中…';
    errorEl.hidden = true;
    try {
      await onSave(ta.value.trim());
      busy = false;
    } catch (err) {
      busy = false;
      saveBtn.removeAttribute('aria-busy');
      saveBtn.textContent = saveLabel;
      errorEl.hidden = false;
      errorEl.textContent = `⚠ 保存失败：${err && err.message ? err.message : '未知错误'}`;
      validate();
      saveBtn.disabled = false;
    }
  }

  ta.addEventListener('input', () => {
    validate();
    if (onInput) onInput(ta.value);
  });
  saveBtn.addEventListener('click', save);
  cancelBtn.addEventListener('click', () => { if (!busy && onCancel) onCancel(); });

  const el = h('div', { class: 'annot-editor' },
    h('label', { class: 'annot-editor-label' }, '批注文字（问题 + 期望）'),
    ta,
    h('div', { class: 'annot-editor-foot' },
      h('div', { style: { display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' } }, count),
      h('div', { class: 'annot-editor-actions' }, cancelBtn, saveBtn),
    ),
    errorEl,
  );
  validate();
  if (autoFocus) setTimeout(() => ta.focus(), 0);
  return { el, focus: () => ta.focus(), value: () => ta.value };
}
