// 模型配置页：卡片列表 + JSON 编辑 + schema 表单预览 + 测试连通（¥0）。
import { api, fmtErr } from "../api.js";
import { h, clear, fmtTime, toast, openModal } from "../ui.js";

const TEMPLATE_HTTP_JSON = {
  key: "my-http-model",
  display_name: "我的 HTTP 模型",
  backend_kind: "http_json",
  enabled: true,
  is_default: false,
  capabilities: {
    modes: ["t2i"],
    max_n: 2,
    supports_negative: true,
    supports_seed: false,
    supports_refs: false,
    max_refs: 0,
    sizes: ["1K"],
    size_policy: "preset_or_ratio_or_wxh",
    language_hint: "zh_natural",
  },
  params_schema: {
    version: 1,
    groups: [{ id: "basic", label: "基础", params: ["size", "n"] }],
    params: [
      { key: "size", label: "尺寸", type: "size", default: "1K", options: ["1K"] },
      { key: "n", label: "张数", type: "integer", min: 1, max: 2, default: 1 },
      { key: "negative_prompt", label: "负向提示", type: "textarea", default: "" },
    ],
    raw_passthrough: { enabled: true, label: "额外 JSON" },
  },
  default_params: { size: "1K", n: 1 },
  backend_config: {
    url: "https://example.invalid/generate",
    method: "POST",
    timeout_s: 120,
    headers: { Authorization: "Bearer {{secret:MY_API_KEY}}", "Content-Type": "application/json" },
    body_template: {
      model: "my-model",
      input: { prompt: "{{positive}}", negative_prompt: "{{param.negative_prompt}}" },
      parameters: { size: "{{param.size}}", n: "{{param.n}}" },
    },
    passthrough_path: "parameters",
    response: { images_path: "data[].b64_json", error_path: "code", message_path: "message" },
    pricing: { unit_cny: 0.1 },
    daily_cap_cny: 2,
    total_cap_cny: 10,
  },
};

export async function renderModels(root) {
  const listBox = h("div", { class: "grid-cards" });
  let models = [];

  async function reload() {
    try {
      models = await api("GET", "/api/models");
    } catch (e) {
      toast(fmtErr(e), "error");
      return;
    }
    clear(listBox);
    for (const m of models) listBox.appendChild(modelCard(m));
  }

  function modelCard(m) {
    const caps = m.capabilities || {};
    const capsText = [
      `模式：${(caps.modes || []).join("/")}`,
      `max_n：${caps.max_n}`,
      caps.supports_negative ? "negative ✓" : "negative ✗",
      caps.supports_seed ? "seed ✓" : "seed ✗",
      caps.supports_refs ? `refs≤${caps.max_refs}` : "refs ✗",
      caps.sizes && caps.sizes.length ? `尺寸：${caps.sizes.join(",")}` : null,
    ]
      .filter(Boolean)
      .join(" · ");
    return h(
      "div",
      { class: "card" },
      h(
        "div",
        { class: "row-between" },
        h("div", { class: "title" }, m.display_name),
        h(
          "div",
          { class: "row" },
          m.is_default ? h("span", { class: "badge warn" }, "默认") : null,
          h("span", { class: `badge ${m.enabled ? "ok" : "danger"}` }, m.enabled ? "启用" : "停用"),
          h("span", { class: "badge" }, m.backend_kind)
        )
      ),
      h("div", { class: "small muted mono" }, `key: ${m.key}`),
      h("div", { class: "small muted", style: { marginTop: "4px" } }, capsText),
      m.secret_names && m.secret_names.length
        ? h("div", { class: "small muted" }, "引用密钥：", m.secret_names.map((s) => h("span", { class: "chip" }, s)))
        : null,
      h("div", { class: "small muted" }, `更新：${fmtTime(m.updated_at)}`),
      h(
        "div",
        { class: "row", style: { marginTop: "8px" } },
        h("button", { onClick: () => openModelEditor(m) }, "编辑"),
        h("button", { onClick: () => openModelEditor(null, cloneForCopy(m)) }, "复制"),
        h(
          "button",
          {
            onClick: async () => {
              try {
                const r = await api("POST", `/api/models/${encodeURIComponent(m.key)}/test`);
                toast(r.ok ? `连通正常：${JSON.stringify(r.detail).slice(0, 160)}` : `连通失败：${typeof r.detail === "string" ? r.detail : JSON.stringify(r.detail)}`, r.ok ? "info" : "error");
              } catch (e) {
                toast(fmtErr(e), "error");
              }
            },
          },
          "测试连通（¥0）"
        ),
        !m.is_default
          ? h(
              "button",
              {
                disabled: !m.enabled,
                onClick: async () => {
                  try {
                    await api("POST", `/api/models/${encodeURIComponent(m.key)}/default`);
                    toast("已设为默认");
                    await reload();
                  } catch (e) {
                    toast(fmtErr(e), "error");
                  }
                },
              },
              "设为默认"
            )
          : null,
        h(
          "button",
          {
            onClick: async () => {
              try {
                await api("POST", `/api/models/${encodeURIComponent(m.key)}/disable`, { enabled: !m.enabled });
                toast(m.enabled ? "已停用（只影响新建批次）" : "已启用");
                await reload();
              } catch (e) {
                toast(fmtErr(e), "error");
              }
            },
          },
          m.enabled ? "停用" : "启用"
        )
      )
    );
  }

  function cloneForCopy(m) {
    const payload = {
      key: m.key + "-copy",
      display_name: m.display_name + "（副本）",
      backend_kind: m.backend_kind,
      enabled: true,
      is_default: false,
      capabilities: m.capabilities,
      params_schema: m.params_schema,
      default_params: m.default_params,
      backend_config: m.backend_config,
    };
    return payload;
  }

  function schemaPreview(schema, capabilities) {
    const box = h("div", { class: "panel", style: { margin: "6px 0", background: "#131720" } });
    try {
      const params = schema.params || [];
      box.appendChild(h("div", { class: "small muted" }, `参数 schema：${params.length} 项 / ${(schema.groups || []).length} 组`));
      for (const p of params) {
        const hidden = p.show_when?.capability && !capabilities?.[p.show_when.capability];
        box.appendChild(
          h(
            "div",
            { class: `small ${hidden ? "muted" : ""}` },
            `· ${p.key}（${p.type || "string"}）${p.label ? " - " + p.label : ""}${hidden ? "（当前能力隐藏）" : ""}${p.default !== undefined ? " 默认=" + JSON.stringify(p.default) : ""}`
          )
        );
      }
      if (schema.raw_passthrough?.enabled) box.appendChild(h("div", { class: "small warn-text" }, "已开启原始 JSON 透传"));
    } catch (_e) {
      box.appendChild(h("div", { class: "small muted" }, "schema 预览不可用"));
    }
    return box;
  }

  function openModelEditor(existing, prefill = null) {
    const src = prefill || existing || null;
    const isEdit = !!existing && !prefill;
    const keyIn = h("input", { value: src?.key || "", disabled: isEdit, placeholder: "小写字母/数字/_-" });
    const nameIn = h("input", { value: src?.display_name || "", placeholder: "显示名" });
    const kindSel = h(
      "select",
      { disabled: isEdit },
      ["paid_imagegen", "http_json", "comfyui"].map((k) => h("option", { value: k }, k))
    );
    kindSel.value = src?.backend_kind || "http_json";
    const enabledCb = h("input", { type: "checkbox" });
    enabledCb.checked = src ? !!src.enabled : true;
    const defaultCb = h("input", { type: "checkbox" });
    defaultCb.checked = src ? !!src.is_default : false;

    const capsTa = h("textarea", { rows: 5, value: JSON.stringify(src?.capabilities || { modes: ["t2i"], max_n: 1 }, null, 2) });
    const schemaTa = h("textarea", {
      rows: 8,
      value: JSON.stringify(
        src?.params_schema || { version: 1, params: [{ key: "size", type: "size", default: "1.5K" }, { key: "n", type: "integer", min: 1, max: 2, default: 1 }] },
        null,
        2
      ),
    });
    const defaultsTa = h("textarea", { rows: 3, value: JSON.stringify(src?.default_params || {}, null, 2) });
    const backendTa = h("textarea", {
      rows: 10,
      value: JSON.stringify(
        src?.backend_config || { kind: "paid_imagegen", paid_bot: "bot-12", provider: "auto", channel: "auto" },
        null,
        2
      ),
    });
    const previewBox = h("div");
    const errBox = h("div", { class: "error-text small" });
    function refreshPreview() {
      clear(previewBox);
      try {
        previewBox.appendChild(schemaPreview(JSON.parse(schemaTa.value), JSON.parse(capsTa.value)));
      } catch (_e) {
        previewBox.appendChild(h("div", { class: "small error-text" }, "JSON 尚未合法"));
      }
    }
    schemaTa.addEventListener("input", refreshPreview);
    capsTa.addEventListener("input", refreshPreview);
    refreshPreview();

    const form = h(
      "div",
      { class: "form-grid" },
      h("label", {}, "Key"), keyIn,
      h("label", {}, "显示名"), nameIn,
      h("label", {}, "后端种类"), kindSel,
      h("label", {}, "启用 / 默认"), h("span", { class: "row" }, h("label", { class: "small" }, enabledCb, " 启用"), h("label", { class: "small" }, defaultCb, " 默认")),
      h("div", { class: "full" }, h("div", { class: "small muted" }, "capabilities JSON"), capsTa),
      h("div", { class: "full" }, h("div", { class: "small muted" }, "params_schema JSON（表单/校验/高级分组/透传开关）"), schemaTa),
      h("div", { class: "full" }, previewBox),
      h("div", { class: "full" }, h("div", { class: "small muted" }, "default_params JSON"), defaultsTa),
      h("div", { class: "full" }, h("div", { class: "small muted" }, "backend_config JSON（密钥只写 {{secret:NAME}} 引用，绝不写明文）"), backendTa),
      h("div", { class: "full" }, errBox),
      h("div", { class: "full small muted" }, "paid_imagegen：backend_config 形如 {\"kind\":\"paid_imagegen\",\"paid_bot\":\"bot-12\",\"provider\":\"auto\",\"channel\":\"auto\"}；http_json 必填 url/response.images_path；comfyui 必填 base_url。")
    );

    openModal(isEdit ? `编辑模型：${existing.key}` : "新建模型", form, [
      { label: "取消" },
      {
        label: "保存",
        primary: true,
        onClick: async () => {
          let payload;
          try {
            payload = {
              key: keyIn.value.trim(),
              display_name: nameIn.value.trim(),
              backend_kind: kindSel.value,
              enabled: enabledCb.checked,
              is_default: defaultCb.checked,
              capabilities: JSON.parse(capsTa.value || "{}"),
              params_schema: JSON.parse(schemaTa.value || "{}"),
              default_params: JSON.parse(defaultsTa.value || "{}"),
              backend_config: JSON.parse(backendTa.value || "{}"),
            };
          } catch (e) {
            errBox.textContent = "JSON 解析失败：" + e.message;
            return false;
          }
          try {
            if (isEdit) {
              delete payload.key;
              delete payload.backend_kind;
              await api("PUT", `/api/models/${encodeURIComponent(existing.key)}`, payload);
              toast("已保存");
            } else {
              await api("POST", "/api/models", payload);
              toast("已创建模型");
            }
            await reload();
            return true;
          } catch (e) {
            errBox.textContent = fmtErr(e) + (e.details && Object.keys(e.details).length ? " · " + JSON.stringify(e.details) : "");
            return false;
          }
        },
      },
    ]);
  }

  const top = h(
    "div",
    { class: "panel" },
    h(
      "div",
      { class: "row-between" },
      h("div", {}, h("strong", {}, "模型配置"), h("div", { class: "small muted" }, "新增模型 = 新增一行配置，不改代码；密钥只在 backend_config 用 {{secret:NAME}} 引用（来自 $WB_HOME/secrets.env 0600 或 Keychain）")),
      h(
        "div",
        { class: "row" },
        h("button", { class: "primary", onClick: () => openModelEditor(null, null) }, "新建模型"),
        h("button", { onClick: () => openModelEditor(null, TEMPLATE_HTTP_JSON) }, "从 http_json 模板新建")
      )
    )
  );

  clear(root).appendChild(top);
  root.appendChild(listBox);
  await reload();
}
