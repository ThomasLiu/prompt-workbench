// 提示词工作台前端入口：侧栏路由（五/四分区）、系统配置页、底部常驻额度用量栏（零构建原生 ES modules）。
import { api, fmtErr } from "./js/api.js";
import { h, clear, fmtYuan, toast } from "./js/ui.js";
import { renderPromptList, renderPromptDetail } from "./js/views/prompts.js";
import { renderHistory } from "./js/views/history.js";
import { renderImg2Prompt } from "./js/views/img2prompt.js";
import { renderConfig } from "./js/views/config.js";

let cleanupFn = null;
let currentView = "prompts";

const main = document.getElementById("main");
const quotaStatusEl = document.getElementById("quota-status");
const quotaActionEl = document.getElementById("quota-action");
const navButtons = Array.from(document.querySelectorAll("#sidebar button"));

let quotaState = { loading: true, data: null, error: null };

function navigate(hash) {
  if (window.location.hash === hash) {
    route();
  } else {
    window.location.hash = hash;
  }
}

function parseHash() {
  const raw = window.location.hash.replace(/^#\/?/, "");
  if (raw === "models") return { view: "config", tab: "models", canonical: "#/config?tab=models" };
  if (raw === "settings") return { view: "config", tab: "status", canonical: "#/config?tab=status" };
  if (raw.startsWith("prompt/")) {
    const id = Number(raw.split("/")[1]);
    if (Number.isFinite(id) && id > 0) return { view: "prompt", id };
  }
  if (raw === "config" || raw.startsWith("config?")) {
    const qs = raw.includes("?") ? raw.slice(raw.indexOf("?") + 1) : "";
    const q = new URLSearchParams(qs);
    const tab = ["models", "abilities", "quota", "status"].includes(q.get("tab")) ? q.get("tab") : "models";
    return { view: "config", tab, secretKey: q.get("secret") || null, focus: q.get("focus") || null };
  }
  if (["prompts", "history", "img2prompt"].includes(raw)) return { view: raw };
  return { view: "prompts" };
}

function setActiveNav(view) {
  const navKey = view === "prompt" ? "prompts" : view;
  for (const btn of navButtons) {
    btn.classList.toggle("active", btn.dataset.view === navKey);
  }
}

function renderQuotaBar() {
  if (!quotaStatusEl || !quotaActionEl) return;
  const st = quotaState;
  if (st.loading && !st.data) {
    quotaStatusEl.textContent = "额度：读取中…";
    quotaStatusEl.className = "quota-status muted";
    quotaStatusEl.title = "额度：读取中…";
    quotaActionEl.hidden = true;
    quotaActionEl.disabled = true;
    return;
  }
  if (!st.data) {
    const msg = "额度信息暂时不可用，稍后自动重试";
    if (quotaStatusEl.textContent !== msg) quotaStatusEl.textContent = msg;
    quotaStatusEl.title = msg;
    quotaStatusEl.className = "quota-status muted";
    quotaActionEl.hidden = false;
    quotaActionEl.disabled = false;
    quotaActionEl.textContent = "去系统配置";
    quotaActionEl.dataset.kind = "config";
    return;
  }
  const d = st.data;
  let text;
  let cls = "quota-status";
  let action = "查看额度";
  let kind = "quota";
  if (!d.enabled) {
    action = "去设置限额";
    if (d.has_usage) {
      text = `限额未开启 · 今日已用 ${fmtYuan(d.today_used_cny)} · 总额已用 ${fmtYuan(d.total_used_cny)}`;
    } else {
      text = "限额未开启 · 今日还没有花费";
    }
    cls += " muted";
  } else {
    const parts = [];
    let exceeded = false;
    let near = false;
    if (d.daily_cny !== null && d.daily_cny !== undefined) {
      if (d.today_exceeded) {
        parts.push("今日额度已用完 · 新操作会被拦下");
        exceeded = true;
      } else if (d.near_daily) {
        parts.push(`今日剩余 ${fmtYuan(d.today_remaining_cny)} / ${fmtYuan(d.daily_cny)}（快用完了）`);
        near = true;
      } else {
        parts.push(`今日剩余 ${fmtYuan(d.today_remaining_cny)} / ${fmtYuan(d.daily_cny)}`);
      }
    }
    if (d.total_cny !== null && d.total_cny !== undefined) {
      if (d.total_exceeded) {
        parts.push("总额度已用完 · 新操作会被拦下");
        exceeded = true;
      } else if (d.near_total) {
        parts.push(`总额剩余 ${fmtYuan(d.total_remaining_cny)} / ${fmtYuan(d.total_cny)}（快用完了）`);
        near = true;
      } else {
        parts.push(`总额剩余 ${fmtYuan(d.total_remaining_cny)} / ${fmtYuan(d.total_cny)}`);
      }
    }
    if (!parts.length) {
      parts.push(`限额已开启（未设上限）· 今日已用 ${fmtYuan(d.today_used_cny)} · 总额已用 ${fmtYuan(d.total_used_cny)}`);
    }
    text = parts.join(" · ");
    if (exceeded) {
      cls += " danger";
      action = "查看原因";
    } else if (near) {
      cls += " warn";
    }
  }
  if (quotaStatusEl.textContent !== text) quotaStatusEl.textContent = text;
  quotaStatusEl.title = text;
  quotaStatusEl.className = cls;
  quotaActionEl.hidden = false;
  quotaActionEl.disabled = false;
  quotaActionEl.textContent = action;
  quotaActionEl.dataset.kind = kind;
}

async function refreshQuota() {
  try {
    const data = await api("GET", "/api/system/quota");
    quotaState = { loading: false, data, error: null };
  } catch (e) {
    quotaState = { loading: false, data: null, error: fmtErr(e) };
  }
  renderQuotaBar();
  return quotaState.data;
}

const ctx = {
  setCleanup(fn) {
    cleanupFn = fn;
  },
  navigate,
  refreshQuota,
  getQuota() {
    return quotaState.data;
  },
  getQuotaState() {
    return quotaState;
  },
  openSecretKey: null,
};

async function route() {
  if (cleanupFn) {
    try {
      cleanupFn();
    } catch (_e) {
      /* ignore */
    }
    cleanupFn = null;
  }
  const r = parseHash();
  if (r.canonical && window.location.hash !== r.canonical) {
    try {
      history.replaceState(null, "", r.canonical);
    } catch (_e) {
      /* ignore */
    }
  }
  currentView = r.view;
  setActiveNav(r.view);
  refreshQuota();
  try {
    if (r.view === "prompt") {
      await renderPromptDetail(main, r.id, ctx);
    } else if (r.view === "prompts") {
      await renderPromptList(main, ctx);
    } else if (r.view === "history") {
      await renderHistory(main, ctx);
    } else if (r.view === "img2prompt") {
      await renderImg2Prompt(main, ctx);
    } else if (r.view === "config") {
      await renderConfig(main, ctx, r);
    }
  } catch (e) {
    clear(main).appendChild(h("div", { class: "panel error-text" }, "页面渲染失败：" + fmtErr(e)));
  }
}

if (quotaActionEl) {
  quotaActionEl.addEventListener("click", () => {
    const kind = quotaActionEl.dataset.kind;
    if (kind === "config") navigate("#/config?tab=status");
    else navigate("#/config?tab=quota&focus=quota-heading");
  });
}

for (const btn of navButtons) {
  btn.addEventListener("click", () => navigate(`#/${btn.dataset.view}`));
}

window.addEventListener("hashchange", route);

(async function boot() {
  try {
    const health = await api("GET", "/api/health");
    const vEl = document.getElementById("app-version");
    if (vEl) vEl.textContent = "v" + (health.version || "");
  } catch (_e) {
    /* ignore */
  }
  renderQuotaBar();
  await refreshQuota();
  await route();
  setInterval(refreshQuota, 10000);
})();
