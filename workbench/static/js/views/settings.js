// 系统设置 / 状态页（只读展示）。
import { api, fmtErr } from "../api.js";
import { h, clear, fmtTime, toast } from "../ui.js";

function bytes(n) {
  const v = Number(n || 0);
  if (v >= 1024 * 1024) return (v / 1024 / 1024).toFixed(2) + " MB";
  if (v >= 1024) return (v / 1024).toFixed(1) + " KB";
  return v + " B";
}

export async function renderSettings(root) {
  const box = h("div");
  clear(root).appendChild(box);
  const refreshBtn = h("button", { onClick: () => load() }, "刷新");
  box.appendChild(h("div", { class: "panel row-between" }, h("div", {}, h("strong", {}, "系统设置与状态"), h("div", { class: "small muted" }, "只读信息；密钥只显示「是否已配置」，绝不显示值")), refreshBtn));

  async function load() {
    while (box.children.length > 1) box.removeChild(box.lastChild);
    let info;
    let paid;
    try {
      [info, paid] = await Promise.all([api("GET", "/api/system/info"), api("GET", "/api/system/paid-status?force=true")]);
    } catch (e) {
      box.appendChild(h("div", { class: "panel error-text" }, fmtErr(e)));
      return;
    }
    const d = info.definitions || {};
    const llm = d.llm || {};
    const vlm = d.vlm || {};
    const dirs = info.dirs || {};
    const gc = info.gc_preview || {};
    box.appendChild(
      h(
        "div",
        { class: "grid-cards" },
        card("运行目录", [
          ["WB_HOME", info.wb_home],
          ["数据库", info.db_path],
          ["数据库大小", bytes(dirs.db_bytes)],
          ["上传目录", bytes(dirs.uploads_bytes)],
          ["产物目录", bytes(dirs.outputs_bytes)],
          ["版本", d.version],
          ["上限", `N≤${d.max_n_per_generation} · aux 日上限 ¥${d.aux_daily_cap_cny}`],
        ]),
        card("计数", Object.entries(info.counts || {}).map(([k, v]) => [k, String(v)])),
        card("LLM 通道（对话改写）", [
          ["kind", llm.kind],
          ["base_url", llm.base_url],
          ["model", llm.model],
          ["token 已配置", llm.token_configured ? "是（仅内存，不落库/日志）" : "否"],
          ["超时/上下文", `${llm.timeout_s}s / ${llm.context_turns} 轮`],
        ]),
        card("VLM 通道（反推）", [
          ["kind", vlm.kind],
          ["base_url", vlm.base_url],
          ["model", vlm.model],
          ["密钥名", vlm.secret_name],
          ["密钥已配置", vlm.key_configured ? "是（secrets.env 0600 / Keychain）" : "否"],
        ]),
        card("上传 gc 预览（默认只预览）", [
          ["上传总数", String(gc.uploads_total ?? "?")],
          ["30 天未引用可清理", `${gc.orphan_count ?? "?"} 个 / ${bytes(gc.orphan_bytes)}`],
          ["最小年龄（天）", String(gc.min_age_days ?? "?")],
          ["同意声明时间", info.consent?.img2prompt_at || "未同意"],
        ])
      )
    );

    const st = paid.status || {};
    const bs = paid.budget_summary || {};
    box.appendChild(
      h(
        "div",
        { class: "panel" },
        h("h2", {}, "付费通道状态（imagegen.py 只读代理，缓存 10s）"),
        h(
          "div",
          { class: "row small" },
          badge(paid.kill_active ? "danger" : "ok", paid.kill_active ? `KILL：${paid.kill_reason || ""}` : "KILL：无"),
          Object.keys(paid.hard_stops || {}).length
            ? Object.entries(paid.hard_stops || {}).map(([p, v]) => badge("warn", `硬停 ${p}：${v.reason || v.code || ""}`))
            : badge("ok", "硬停：无"),
          Object.entries(paid.breakers || {}).map(([p, b]) => badge(b.state === "closed" ? "ok" : "warn", `断路器 ${p}：${b.state}`)),
          badge("", `inflight：${paid.inflight_pending ?? 0}`)
        ),
        h("div", { class: "small", style: { marginTop: "6px" } }, `预算：今日 ${bs.daily_used ?? "?"} / ${bs.daily_cap ?? "?"} · 总额 ${bs.total_used ?? "?"} / ${bs.total_cap ?? "?"} · day=${bs.day || ""}`),
        paid.error ? h("div", { class: "error-text small" }, paid.error) : null,
        h("details", { style: { marginTop: "6px" } }, h("summary", {}, "原始 status / budget JSON"), h("pre", { class: "mono", style: { maxHeight: "260px", overflow: "auto" } }, JSON.stringify({ status: paid.status, budget: paid.budget }, null, 2)))
      )
    );

    box.appendChild(
      h(
        "div",
        { class: "panel small muted" },
        h("h2", { style: { color: "var(--text)" } }, "边界与安全"),
        h("div", {}, "· 默认只监听 127.0.0.1；非回环绑定必须 --token；Host/Origin 校验 + X-WB-Request + CSP。"),
        h("div", {}, "· 生图 key 不进工作台（交给 imagegen.py / Keychain / 0600 文件）；工作台新 key 存 $WB_HOME/secrets.env（0600）或 Keychain，默认不读环境变量；ANTHROPIC_AUTH_TOKEN 仅从进程 env 读、仅内存。"),
        h("div", {}, "· 上传/产物在 WB_HOME 下；不自动写入仓库 art/final/reports，不自动发布。"),
        h("div", {}, "· 日志/审计只记元数据，不记 prompt 正文、token、密钥、图片 base64。"),
        h("div", {}, "· 反推会把图片 base64 发给百炼；界面已做用途/版权提示。")
      )
    );
  }

  function card(title, rows) {
    return h(
      "div",
      { class: "card", style: { cursor: "default" } },
      h("div", { class: "title" }, title),
      h(
        "table",
        { class: "simple" },
        rows.map(([k, v]) => h("tr", {}, h("td", { class: "muted", style: { width: "42%" } }, String(k)), h("td", { class: "mono" }, String(v ?? ""))))
      )
    );
  }
  function badge(kind, text) {
    return h("span", { class: `badge ${kind}` }, text);
  }

  await load();
}
