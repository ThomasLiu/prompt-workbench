// 浏览器端 canvas 合成「原图 + 序号标记」PNG（评审请求上传用，不修改原图）
const MAX_OVERLAY_SIDE = 1600;

function loadImage(src) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.decoding = 'async';
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error('图片加载失败，无法生成叠加预览图'));
    img.src = src;
  });
}

function roundRectPath(ctx, x, y, w, h, r) {
  const rad = Math.min(r, Math.abs(w) / 2, Math.abs(h) / 2);
  ctx.moveTo(x + rad, y);
  ctx.lineTo(x + w - rad, y);
  ctx.quadraticCurveTo(x + w, y, x + w, y + rad);
  ctx.lineTo(x + w, y + h - rad);
  ctx.quadraticCurveTo(x + w, y + h, x + w - rad, y + h);
  ctx.lineTo(x + rad, y + h);
  ctx.quadraticCurveTo(x, y + h, x, y + h - rad);
  ctx.lineTo(x, y + rad);
  ctx.quadraticCurveTo(x, y, x + rad, y);
  ctx.closePath();
}

export async function renderOverlayPng(imageUrl, annotations) {
  const img = await loadImage(imageUrl);
  const natW = img.naturalWidth || img.width || 1024;
  const natH = img.naturalHeight || img.height || 1024;
  const scale = Math.min(1, MAX_OVERLAY_SIDE / Math.max(natW, natH));
  const cw = Math.max(1, Math.round(natW * scale));
  const ch = Math.max(1, Math.round(natH * scale));
  const canvas = document.createElement('canvas');
  canvas.width = cw;
  canvas.height = ch;
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('浏览器不支持画布合成');
  ctx.drawImage(img, 0, 0, cw, ch);

  const lineW = Math.max(2, Math.round(Math.min(cw, ch) * 0.005));
  const badgeR = Math.max(12, Math.round(Math.min(cw, ch) * 0.022));
  const fontSize = Math.max(12, Math.round(badgeR * 1.05));
  const sorted = [...(annotations || [])].sort((a, b) => (a.seq || 0) - (b.seq || 0));

  for (const ann of sorted) {
    const g = ann.geometry || {};
    ctx.save();
    ctx.fillStyle = 'rgba(220, 38, 38, .14)';
    ctx.strokeStyle = '#dc2626';
    ctx.lineWidth = lineW;
    ctx.lineJoin = 'round';
    let anchor = { x: 0, y: 0 };
    if (ann.shape === 'rect') {
      const x = (g.x || 0) * cw;
      const y = (g.y || 0) * ch;
      const w = (g.w || 0) * cw;
      const h = (g.h || 0) * ch;
      ctx.beginPath();
      roundRectPath(ctx, x, y, w, h, 4);
      ctx.fill();
      ctx.stroke();
      anchor = { x, y };
    } else {
      const pts = Array.isArray(g.points) ? g.points : [];
      if (!pts.length) { ctx.restore(); continue; }
      ctx.beginPath();
      pts.forEach((p, i) => {
        const X = (p[0] || 0) * cw;
        const Y = (p[1] || 0) * ch;
        if (i === 0) ctx.moveTo(X, Y);
        else ctx.lineTo(X, Y);
      });
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
      anchor = { x: (pts[0][0] || 0) * cw, y: (pts[0][1] || 0) * ch };
    }
    ctx.beginPath();
    ctx.arc(anchor.x, anchor.y, badgeR, 0, Math.PI * 2);
    ctx.fillStyle = '#dc2626';
    ctx.fill();
    ctx.lineWidth = Math.max(2, lineW);
    ctx.strokeStyle = '#ffffff';
    ctx.stroke();
    ctx.fillStyle = '#ffffff';
    ctx.font = `700 ${fontSize}px -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(String(ann.seq), anchor.x, anchor.y + 1);
    ctx.restore();
  }

  const dataUrl = canvas.toDataURL('image/png');
  const base64 = dataUrl.includes(',') ? dataUrl.split(',')[1] : dataUrl;
  return { base64, width: cw, height: ch };
}
