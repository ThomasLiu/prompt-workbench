// 提示词工作台前端入口：顶栏预算/状态条、侧栏路由、六分区视图（零构建原生 ES modules）。
import { api, fmtErr } from "./js/api.js";
import { h, clear, fmtCost, toast } from "./js/ui.js";
import { renderPromptList, renderPromptDetail } from "./js/views/prompts.js";
import { renderHistory } from "./js/views/history.js";
import { renderImg2Prompt } from "./js/views/img2prompt.js";
import { renderModels } from "./js/views/models.js";
import { renderSettings } from "./js/views/settings.js";

let cleanupFn = null;
let currentView = "prompts";

const main = document.getElementById("main");
const budgetBar = document.getElementById("budget-bar");
const badgesEl = document.getElementById("status-badges");
const bannerEl = document.getElementById("banner");
const navButtons = Array.from(document.querySelectorAll("#sidebar button"));

function navigate(hash) {
  window.location.hash = hash;
}

function parseHash() {
  const raw = window.location.hash.replace(/^#\/?/, "");
  if (raw.startsWith("prompt/")) {
    const id = Number(raw.split("/")[1]);
    if (Number.isFinite(id) && id > 0) return { view: "prompt", id };
  }
  if (["prompts", "history", "img2prompt", "models", "settings"].includes(raw)) return { view: raw };
  return { view: "prompts" };
}

function setActiveNav(view) {
  const navKey = view === "prompt" ? "prompts" : view;
  for (const btn of navButtons) {
    btn.classList.toggle("active", btn.dataset.view === navKey);
  }
}

const ctx = {
  setCleanup(fn) {
    cleanupFn = fn;
  },
  navigate,
  refreshStatus,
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
  currentView = r.view;
  setActiveNav(r.view);
  try {
    if (r.view === "prompt") {
      await renderPromptDetail(main, r.id, ctx);
    } else if (r.view === "prompts") {
      await renderPromptList(main, ctx);
    } else if (r.view === "history") {
      await renderHistory(main, ctx);
    } else if (r.view === "img2prompt") {
      await renderImg2Prompt(main, ctx);
    } else if (r.view === "models") {
      await renderModels(main, ctx);
    } else if (r.view === "settings") {
      await renderSettings(main, ctx);
    }
  } catch (e) {
    clear(main).appendChild(h("div", { class: "panel error-text" }, "页面渲染失败：" + fmtErr(e)));
  }
}

function badge(kind, text) {
  return h("span", { class: `badge ${kind}` }, text);
}

async function refreshStatus() {
  try {
    const snap = await api("GET", "/api/system/paid-status");
    const bs = snap.budget_summary || {};
    if (snap.error) {
      budgetBar.textContent = `付费状态获取失败（显示缓存）：${snap.error}`;
    } else {
      const botText = Object.entries(bs.per_bot || {})
        .map(([bot, info]) => `${bot} 日 ${fmtCost(info.daily_used)}/${fmtCost(info.daily_cap)} · 总 ${fmtCost(info.total_used)}/${fmtCost(info.total_cap)}`)
        .join(" · ");
      budgetBar.textContent = `今日 ${fmtCost(bs.daily_used)}/${fmtCost(bs.daily_cap)} · 总额 ${fmtCost(bs.total_used)}/${fmtCost(bs.total_cap)}${botText ? " · " + botText : ""}${snap.stale ? "（缓存）" : ""}`;
    }
    const badges = [];
    if (snap.kill_active) badges.push(badge("danger", `KILL：${snap.kill_reason || "已启用"}`));
    for (const [prov, info] of Object.entries(snap.hard_stops || {})) {
      badges.push(badge("warn", `硬停 ${prov}：${(info && (info.reason || info.code)) || ""}`));
    }
    for (const [prov, b] of Object.entries(snap.breakers || {})) {
      if (b && b.state && b.state !== "closed") badges.push(badge("warn", `断路器 ${prov}：${b.state}`));
      else if (b && b.state) badges.push(badge("ok", `断路器 ${prov}：closed`));
    }
    if (!snap.kill_active && Object.keys(snap.hard_stops || {}).length === 0) badges.push(badge("ok", "正常"));
    clear(badgesEl);
    for (const b of badges) badgesEl.appendChild(b);

    const msgs = [];
    if (snap.kill_active) msgs.push(`KILL 已启用（${snap.kill_reason || ""}）：生成提交会被拦截；解除需 owner 在终端执行 paid_guard.py unkill --as-owner`);
    for (const [prov, info] of Object.entries(snap.hard_stops || {})) {
      msgs.push(`硬停 ${prov}：${JSON.stringify(info)} → 仅 owner 可清（paid_guard.py clear-hardstop --provider ${prov} --as-owner）；seedream 硬停期间自动路由仅 MiniMax 可用，失败≥3次后无法兜底`);
    }
    if (msgs.length) {
      bannerEl.textContent = msgs.join(" ｜ ");
      bannerEl.classList.remove("hidden");
    } else {
      bannerEl.textContent = "";
      bannerEl.classList.add("hidden");
    }
  } catch (e) {
    budgetBar.textContent = "付费状态不可用：" + fmtErr(e);
  }
}

document.getElementById("kill-btn").addEventListener("click", async () => {
  if (!window.confirm("确认触发付费生图紧急停用（KILL）？将调用 paid_guard.py kill。")) return;
  try {
    await api("POST", "/api/system/kill", { reason: "workbench kill" });
    toast("已写入 KILL（紧急停用）");
  } catch (e) {
    toast(fmtErr(e), "error");
  }
  await refreshStatus();
});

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
  await refreshStatus();
  await route();
  setInterval(refreshStatus, 10000);
})();
