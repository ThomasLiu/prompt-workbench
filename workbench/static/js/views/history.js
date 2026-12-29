// 生成历史与花费页。
import { api, fmtErr } from "../api.js";
import { h, clear, fmtTime, fmtCost, fmtYuan, toast, statusBadge, STATUS_LABELS } from "../ui.js";

export async function renderHistory(root, ctx) {
  const spendBox = h("div");
  const listBox = h("div");
  let statusFilter = "";
  let days = 30;

  async function loadSpend() {
    let data;
    try {
      data = await api("GET", `/api/reports/spend?days=${days}`);
    } catch (e) {
      clear(spendBox).appendChild(h("div", { class: "panel error-text" }, fmtErr(e)));
      return;
    }
    const q = data.quota || {};
    const u = data.workbench_usage || {};
    const tot = data.workbench_totals || {};
    const errors = data.errors || [];
    clear(spendBox).appendChild(
      h(
        "div",
        { class: "panel" },
        h(
          "div",
          { class: "row-between" },
          h("h2", { style: { margin: 0 } }, "花费与对账"),
          h(
            "div",
            { class: "row" },
            h(
              "select",
              { onChange: (e) => { days = Number(e.target.value); loadSpend(); } },
              [7, 30, 90].map((d) => h("option", { value: d, selected: d === days }, `最近 ${d} 天`))
            ),
            h("button", { onClick: () => { loadSpend(); loadGenerations(); } }, "刷新")
          )
        ),
        h(
          "div",
          { class: "grid-cards", style: { marginTop: "8px" } },
          h("div", { class: "card", style: { cursor: "default" } }, h("div", { class: "small muted" }, "今日已用（工作台账本）"), h("div", { class: "title" }, fmtYuan(q.today_used_cny))),
          h("div", { class: "card", style: { cursor: "default" } }, h("div", { class: "small muted" }, "累计已用（工作台账本）"), h("div", { class: "title" }, fmtYuan(q.total_used_cny))),
          h("div", { class: "card", style: { cursor: "default" } }, h("div", { class: "small muted" }, `工作台批次（${days} 天）`), h("div", { class: "title" }, `${tot.generations || 0} 批 / ${tot.items || 0} 张`)),
          h("div", { class: "card", style: { cursor: "default" } }, h("div", { class: "small muted" }, "工作台累计费用（生成）"), h("div", { class: "title" }, fmtCost(tot.cost_cny))),
          h("div", { class: "card", style: { cursor: "default" } }, h("div", { class: "small muted" }, "成功张数 / 缓存命中"), h("div", { class: "title" }, `${tot.succeeded_items || 0} / ${tot.cached_items || 0}`))
        ),
        h(
          "div",
          { class: "small muted", style: { marginTop: "8px" } },
          `按类型（今日 / 累计）：生图 ${fmtYuan(u.today?.generation)} / ${fmtYuan(u.all_time?.generation)} · 对话改写 ${fmtYuan(u.today?.chat_rewrite)} / ${fmtYuan(u.all_time?.chat_rewrite)} · 反推 ${fmtYuan(u.today?.img2prompt)} / ${fmtYuan(u.all_time?.img2prompt)}`
        ),
        errors.length ? h("div", { class: "error-text small", style: { marginTop: "6px" } }, errors.join("；")) : null,
        h("div", { class: "small muted", style: { marginTop: "8px" } }, "按模型（生成）"),
        h(
          "table",
          { class: "simple" },
          h("tr", {}, ["模型", "批次数", "成功张", "失败张", "缓存", "费用"].map((x) => h("th", {}, x))),
          (data.workbench_by_model || []).map((r) =>
            h("tr", {}, [r.model_key, r.generations, r.succeeded_items, r.failed_items, r.cached_items, fmtCost(r.cost_cny)].map((x) => h("td", {}, String(x))))
          )
        ),
        h("div", { class: "small muted", style: { marginTop: "8px" } }, "按提示词（Top 20）"),
        h(
          "table",
          { class: "simple" },
          h("tr", {}, ["提示词", "批次数", "费用"].map((x) => h("th", {}, x))),
          (data.workbench_by_prompt || []).map((r) => h("tr", {}, [r.title, r.generations, fmtCost(r.cost_cny)].map((x) => h("td", {}, String(x)))))
        )
      )
    );
  }

  async function loadGenerations() {
    const params = new URLSearchParams();
    params.set("limit", "50");
    if (statusFilter) params.set("status", statusFilter);
    let items;
    try {
      items = await api("GET", "/api/generations?" + params.toString());
    } catch (e) {
      toast(fmtErr(e), "error");
      return;
    }
    clear(listBox);
    if (!items.length) {
      listBox.appendChild(h("div", { class: "panel small muted" }, "暂无生成批次"));
      return;
    }
    for (const g of items) {
      listBox.appendChild(
        h(
          "div",
          { class: "panel" },
          h(
            "div",
            { class: "row-between" },
            h(
              "div",
              { class: "row" },
              h("strong", {}, `#${g.id}`),
              statusBadge(g.status),
              h("span", { class: "small muted" }, `${g.model_key} · ${g.requested_n} 张 · ${fmtCost(g.total_cost_cny)} · ${fmtTime(g.created_at)}`),
              h("a", { href: `#/prompt/${g.prompt_id}`, class: "small" }, `提示词 #${g.prompt_id} →`)
            ),
            g.retry_of_generation_id ? h("span", { class: "small muted" }, `retry of #${g.retry_of_generation_id}`) : null
          ),
          g.error_code ? h("div", { class: "error-text small" }, `${g.error_code}：${g.error_message || ""}`) : null,
          h(
            "div",
            { class: "thumb-grid", style: { marginTop: "6px" } },
            (g.items || []).map((it) =>
              h(
                "div",
                { class: "item" },
                it.output_url
                  ? h("img", { src: it.output_url, alt: `item ${it.idx}`, loading: "lazy", style: { height: "120px" }, onClick: () => window.open(it.output_url, "_blank") })
                  : h("div", { class: "small muted", style: { height: "60px", display: "flex", alignItems: "center", justifyContent: "center" } }, STATUS_LABELS[it.status] || it.status),
                h("div", { class: "small" }, `#${it.idx} ${it.status} · ${it.cached ? "缓存 ¥0" : fmtCost(it.cost_cny)}`),
                it.error_code ? h("div", { class: "small error-text" }, `${it.error_code}：${it.error_message || ""}`) : null
              )
            )
          )
        )
      );
    }
  }

  const filters = h(
    "div",
    { class: "panel row" },
    h("strong", {}, "全部批次"),
    h(
      "select",
      { onChange: (e) => { statusFilter = e.target.value; loadGenerations(); } },
      ["", "queued", "running", "succeeded", "partial", "failed", "canceled", "blocked"].map((s) => h("option", { value: s }, s ? STATUS_LABELS[s] || s : "全部状态"))
    ),
    h("button", { onClick: () => loadGenerations() }, "刷新列表")
  );

  clear(root).appendChild(spendBox);
  root.appendChild(filters);
  root.appendChild(listBox);
  await Promise.all([loadSpend(), loadGenerations()]);
}
