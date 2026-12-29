// DOM 与通用交互工具（全程 textContent / createTextNode，避免 XSS）。
export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k in el && k !== "list" && k !== "form" && k !== "style") {
      try {
        el[k] = v;
      } catch (_e) {
        el.setAttribute(k, String(v));
      }
    } else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, String(v));
  }
  appendChildren(el, children);
  return el;
}

function appendChildren(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    if (typeof c === "string" || typeof c === "number") el.appendChild(document.createTextNode(String(c)));
    else el.appendChild(c);
  }
}

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

export function fmtTime(iso) {
  if (!iso) return "";
  const s = String(iso);
  return s.length >= 16 ? s.slice(0, 16).replace("T", " ") : s;
}

export function fmtCost(v) {
  const n = Number(v || 0);
  return "¥" + n.toFixed(4);
}

export function fmtYuan(v) {
  const n = Number(v || 0);
  return "¥" + n.toFixed(2);
}

// 限额预检辅助（与服务端 blocked_quota 口径一致：已用达到上限，或 est>0 时 已用+预估 > 上限；含在途预占）
function _num(v, fallback = 0) {
  const n = Number(v);
  return Number.isFinite(n) ? n : fallback;
}

export function quotaBlockForEstimate(quota, estTotal) {
  if (!quota || !quota.enabled) return null;
  let est = Number(estTotal);
  if (!Number.isFinite(est) || est < 0) est = 0;
  const pending = _num(quota.pending_cny, 0);
  function check(cap, baseUsed) {
    if (cap === null || cap === undefined) return null;
    const c = Number(cap);
    const used = _num(baseUsed, 0) + pending;
    if (used >= c - 1e-9 || (est > 0 && used + est > c + 1e-9)) return { used, cap: c };
    return null;
  }
  const d = check(quota.daily_cny, quota.today_used_cny);
  if (d) return { scope: "daily", title: "今日额度已用完", used: d.used, cap: d.cap, estimated: est, pending };
  const t = check(quota.total_cny, quota.total_used_cny);
  if (t) return { scope: "total", title: "总额度已用完", used: t.used, cap: t.cap, estimated: est, pending };
  return null;
}

export function quotaExceededInfo(quota) {
  if (!quota || !quota.enabled) return null;
  const pending = _num(quota.pending_cny, 0);
  const dailyCap = quota.daily_cny;
  const todayUsed = _num(quota.today_used_cny, 0) + pending;
  if (dailyCap !== null && dailyCap !== undefined && (todayUsed >= Number(dailyCap) - 1e-9 || quota.today_exceeded)) {
    return { scope: "daily", title: "今日额度已用完", used: todayUsed, cap: Number(dailyCap), pending };
  }
  const totalCap = quota.total_cny;
  const totalUsed = _num(quota.total_used_cny, 0) + pending;
  if (totalCap !== null && totalCap !== undefined && (totalUsed >= Number(totalCap) - 1e-9 || quota.total_exceeded)) {
    return { scope: "total", title: "总额度已用完", used: totalUsed, cap: Number(totalCap), pending };
  }
  return null;
}

export function quotaBlockFromError(details) {
  if (!details) return null;
  const scope = details.scope === "daily" ? "daily" : "total";
  return {
    scope,
    title: scope === "daily" ? "今日额度已用完" : "总额度已用完",
    used: Number(details.used || 0),
    cap: Number(details.cap || 0),
    pending: Number(details.pending_cny || 0),
    estimated: details.estimated_cny !== null && details.estimated_cny !== undefined ? Number(details.estimated_cny) : null,
  };
}

export function inlineQuotaAlert(info, onGoQuota) {
  const pendingNote = info.pending ? `（含在途预占 ${fmtYuan(info.pending)}）` : "";
  return h(
    "div",
    { class: "inline-alert", role: "alert" },
    h("div", { style: { fontWeight: 600 } }, info.title),
    h("div", {}, `已用 ${fmtYuan(info.used)}${pendingNote} / 额度 ${fmtYuan(info.cap)}。这次没有提交，也没有扣费。`),
    h("div", { class: "row" }, h("button", { class: "small", type: "button", onClick: onGoQuota }, "去调整额度 →"))
  );
}

let toastTimer = null;
export function toast(message, kind = "info") {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = String(message);
  el.className = "toast";
  if (kind === "error") el.style.borderColor = "#8a3034";
  else el.style.borderColor = "#3d6fbf";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), kind === "error" ? 6000 : 3200);
}

export function openModal(title, bodyEl, actions = [], opts = {}) {
  const root = document.getElementById("modal-root");
  const prevFocus = document.activeElement;
  const close = () => {
    clear(root);
    document.removeEventListener("keydown", onKey);
    try {
      if (prevFocus && typeof prevFocus.focus === "function" && document.contains(prevFocus)) prevFocus.focus();
    } catch (_e) {
      /* ignore */
    }
    if (typeof opts.onClose === "function") {
      try {
        opts.onClose();
      } catch (_e) {
        /* ignore */
      }
    }
  };
  function focusables() {
    if (!modal) return [];
    return Array.from(
      modal.querySelectorAll('a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])')
    ).filter((el) => el.offsetParent !== null || el === document.activeElement);
  }
  function onKey(e) {
    if (e.key === "Escape") {
      close();
      return;
    }
    if (e.key === "Tab") {
      const els = focusables();
      if (!els.length) return;
      const first = els[0];
      const last = els[els.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    }
  }
  const footer = h("div", { class: "row", style: { justifyContent: "flex-end", marginTop: "12px" } });
  for (const act of actions) {
    const btn = h(
      "button",
      {
        class: act.primary ? "primary" : act.danger ? "danger" : "",
        type: "button",
        onClick: async () => {
          try {
            const keep = await act.onClick?.(close);
            if (keep !== false) close();
          } catch (err) {
            toast(err.message || String(err), "error");
          }
        },
      },
      act.label
    );
    footer.appendChild(btn);
  }
  const modal = h(
    "div",
    { class: "modal", role: "dialog", "aria-modal": "true" },
    h("h3", { style: { marginTop: 0 } }, title),
    bodyEl,
    footer
  );
  const backdrop = h(
    "div",
    { class: "modal-backdrop", onClick: (e) => { if (e.target === backdrop) close(); } },
    modal
  );
  clear(root).appendChild(backdrop);
  document.addEventListener("keydown", onKey);
  try {
    const firstInput = modal.querySelector("input, textarea, select");
    const target = firstInput || footer.querySelector("button");
    if (target) target.focus();
  } catch (_e) {
    /* ignore */
  }
  return close;
}

export function confirmDialog(title, message, opts = {}) {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (v) => {
      if (!settled) {
        settled = true;
        resolve(v);
      }
    };
    openModal(
      title,
      h("div", { class: "small" }, message),
      [
        { label: opts.cancelLabel || "取消", onClick: () => { finish(false); } },
        {
          label: opts.confirmLabel || "确认",
          danger: !!opts.danger,
          primary: !opts.danger,
          onClick: () => { finish(true); },
        },
      ],
      { onClose: () => finish(false) }
    );
  });
}

export function openLightbox(url, metaEl) {
  const root = document.getElementById("modal-root");
  const img = h("img", { src: url, alt: "大图" });
  const overlay = h(
    "div",
    { class: "lightbox", onClick: (e) => { if (e.target === overlay) root.replaceChildren(); } },
    img,
    metaEl || null,
    h("div", { class: "row" }, h("a", { href: url, download: "", class: "small" }, "下载原图"), h("button", { onClick: () => root.replaceChildren() }, "关闭"))
  );
  clear(root).appendChild(overlay);
}

// 渲染 diff opcodes：mode = "inline" | "split"
export function renderDiffOps(fields, mode = "inline") {
  const wrap = h("div", { class: "diff-box" });
  for (const [fieldName, label] of [["positive", "Positive"], ["negative", "Negative"]]) {
    const f = fields?.[fieldName];
    if (!f) continue;
    if (fieldName === "negative" && f.stats && f.stats.old_chars === 0 && f.stats.new_chars === 0) continue;
    wrap.appendChild(
      h(
        "div",
        { class: "small muted", style: { margin: "6px 0 2px" } },
        `${label}：+${f.stats.added_chars} 字 / -${f.stats.removed_chars} 字`
      )
    );
    if (mode === "split") {
      const left = h("div", { class: "diff-line" });
      const right = h("div", { class: "diff-line" });
      for (const op of f.opcodes || []) {
        if (op.tag === "equal") {
          left.appendChild(h("span", { class: "diff-eq" }, op.old_text));
          right.appendChild(h("span", { class: "diff-eq" }, op.new_text));
        } else {
          if (op.old_text) left.appendChild(h("span", { class: "diff-del" }, op.old_text));
          if (op.new_text) right.appendChild(h("span", { class: "diff-add" }, op.new_text));
        }
      }
      wrap.appendChild(h("div", { class: "two-col-diff" }, left, right));
    } else {
      const line = h("div", { class: "diff-line" });
      for (const op of f.opcodes || []) {
        if (op.tag === "equal") line.appendChild(h("span", { class: "diff-eq" }, op.old_text));
        else if (op.tag === "delete") line.appendChild(h("span", { class: "diff-del" }, op.old_text));
        else if (op.tag === "insert") line.appendChild(h("span", { class: "diff-add" }, op.new_text));
        else if (op.tag === "replace") {
          if (op.old_text) line.appendChild(h("span", { class: "diff-del" }, op.old_text));
          if (op.new_text) line.appendChild(h("span", { class: "diff-add" }, op.new_text));
        }
      }
      wrap.appendChild(line);
    }
  }
  if (!wrap.firstChild) wrap.appendChild(h("div", { class: "small muted" }, "无差异"));
  return wrap;
}

export const STATUS_LABELS = {
  queued: "排队中",
  running: "生成中",
  succeeded: "完成",
  partial: "部分完成",
  failed: "失败",
  uncertain: "不确定（可能已计费）",
  canceled: "已取消",
  blocked: "已拦截",
};

export const SOURCE_LABELS = {
  manual: "手工",
  chat_rewrite: "对话改写",
  img2prompt: "反推",
  rollback_copy: "回滚复制/分支",
  import: "导入",
};

export const STYLE_LABELS = {
  zh_natural: "中文自然语言",
  en_natural: "英文自然语言",
  en_tags: "英文 tag",
};

export function statusBadge(status) {
  const cls = status === "succeeded" ? "ok" : ["failed", "blocked"].includes(status) ? "danger" : status === "uncertain" || status === "partial" ? "warn" : "";
  return h("span", { class: `badge ${cls}` }, STATUS_LABELS[status] || status);
}
