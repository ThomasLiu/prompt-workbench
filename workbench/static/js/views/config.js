// 系统配置页：模型管理（能力/密钥）｜能力指派｜额度与用量｜运行状态（四页签，零构建）。
import { api, fmtErr } from "../api.js";
import { h, clear, fmtTime, fmtYuan, fmtCost, toast, openModal, confirmDialog } from "../ui.js";

const KIND_LABELS = {
  http_json: "生图模型（HTTP 接口）",
  openai_compat: "对话与反推模型（OpenAI 兼容）",
  anthropic_proxy: "Anthropic 兼容代理（仅对话改写）",
  comfyui: "ComfyUI 生图",
  paid_imagegen: "可选付费后端（仅在你已有该脚本时选用）",
};

const KIND_SHORT = {
  http_json: "http 接口",
  openai_compat: "OpenAI 兼容",
  anthropic_proxy: "Anthropic 兼容",
  comfyui: "comfyui",
  paid_imagegen: "可选付费后端",
};

const CAP_CHIPS = [
  ["t2i", "生图", (c) => (c.modes || []).includes("t2i")],
  ["edit", "改图", (c) => (c.modes || []).includes("edit")],
  ["chat_rewrite", "对话改写", (c) => !!c.chat_rewrite],
  ["img2prompt", "反推提示词", (c) => !!c.img2prompt],
];

const TAB_LABELS = [
  ["models", "模型管理"],
  ["abilities", "能力指派"],
  ["quota", "额度与用量"],
  ["status", "运行状态"],
];

function httpJsonTemplate() {
  return {
    key: "my-http-model",
    display_name: "我的 HTTP 生图模型",
    backend_kind: "http_json",
    enabled: true,
    is_default: false,
    model_name: "my-image-model",
    capabilities: {
      modes: ["t2i"],
      max_n: 2,
      supports_negative: true,
      supports_seed: false,
      supports_refs: false,
      max_refs: 0,
      sizes: ["1K"],
    },
    params_schema: {
      version: 1,
      groups: [{ id: "basic", label: "基础", params: ["size", "n"] }],
      params: [
        { key: "size", label: "尺寸", type: "size", default: "1K", options: ["1K"] },
        { key: "n", label: "张数", type: "integer", min: 1, max: 2, default: 1 },
        { key: "negative_prompt", label: "负向提示", type: "textarea", default: "" },
      ],
      raw_passthrough: { enabled: false, label: "额外 JSON" },
    },
    default_params: { size: "1K", n: 1 },
    backend_config: {
      url: "https://example.invalid/generate",
      method: "POST",
      timeout_s: 120,
      headers: { Authorization: "Bearer {{secret:MY_API_KEY}}", "Content-Type": "application/json" },
      body_template: {
        model: "my-image-model",
        input: { prompt: "{{positive}}", negative_prompt: "{{param.negative_prompt}}" },
        parameters: { size: "{{param.size}}", n: "{{param.n}}" },
      },
      response: { images_path: "data[].b64_json" },
      pricing: { unit_cny: 0.1 },
    },
  };
}

function openaiTemplate() {
  return {
    key: "my-chat-model",
    display_name: "我的对话与反推模型（OpenAI 兼容）",
    backend_kind: "openai_compat",
    enabled: true,
    is_default: false,
    model_name: "your-model-name",
    capabilities: {
      modes: [],
      chat_rewrite: true,
      img2prompt: true,
      max_n: 1,
      supports_negative: false,
      supports_seed: false,
      supports_refs: false,
      max_refs: 0,
      sizes: [],
    },
    params_schema: { version: 1, params: [], groups: [] },
    default_params: {},
    backend_config: {
      base_url: "https://example.invalid/v1",
      max_tokens: 1200,
      timeout_s: 60,
      temperature: 0.1,
      cost_cny_per_1k_in: 0.01,
      cost_cny_per_1k_out: 0.03,
    },
  };
}

function anthropicTemplate() {
  return {
    key: "my-anthropic-proxy",
    display_name: "Anthropic 兼容代理（仅对话改写）",
    backend_kind: "anthropic_proxy",
    enabled: true,
    is_default: false,
    model_name: "your-chat-model",
    capabilities: {
      modes: [],
      chat_rewrite: true,
      img2prompt: false,
      max_n: 1,
      supports_negative: false,
      supports_seed: false,
      supports_refs: false,
      max_refs: 0,
      sizes: [],
    },
    params_schema: { version: 1, params: [], groups: [] },
    default_params: {},
    backend_config: {
      base_url: "http://127.0.0.1:15721",
      max_tokens: 1200,
      timeout_s: 60,
      cost_cny_per_1k_in: 0.002,
      cost_cny_per_1k_out: 0.008,
    },
  };
}

function defaultsForKind(kind) {
  if (kind === "openai_compat") return openaiTemplate();
  if (kind === "anthropic_proxy") return anthropicTemplate();
  if (kind === "http_json") return httpJsonTemplate();
  if (kind === "comfyui") {
    const base = httpJsonTemplate();
    base.key = "my-comfyui-model";
    base.display_name = "我的 ComfyUI 模型";
    base.backend_kind = "comfyui";
    base.backend_config = {
      kind: "comfyui",
      base_url: "http://127.0.0.1:8188",
      timeout_s: 30,
      poll_timeout_s: 120,
      workflow_template: { "6": { class_type: "CLIPTextEncode", inputs: { text: "" } } },
      node_map: { "6": { inputs: { text: "{{positive}}" } } },
    };
    return base;
  }
  const paid = httpJsonTemplate();
  paid.key = "my-paid-backend";
  paid.display_name = "我的可选付费后端";
  paid.backend_kind = "paid_imagegen";
  paid.backend_config = { kind: "paid_imagegen", paid_bot: "bot-12", provider: "auto", channel: "auto" };
  return paid;
}

function defaultCapsForKind(kind) {
  if (kind === "openai_compat") return { t2i: false, edit: false, chat_rewrite: true, img2prompt: false };
  if (kind === "anthropic_proxy") return { t2i: false, edit: false, chat_rewrite: true, img2prompt: false };
  return { t2i: true, edit: false, chat_rewrite: false, img2prompt: false };
}

function capsFromModel(c) {
  const caps = c || {};
  return {
    t2i: (caps.modes || []).includes("t2i"),
    edit: (caps.modes || []).includes("edit"),
    chat_rewrite: !!caps.chat_rewrite,
    img2prompt: !!caps.img2prompt,
  };
}

function capCheckboxesForKind(kind) {
  if (kind === "openai_compat") return ["chat_rewrite", "img2prompt"];
  if (kind === "anthropic_proxy") return ["chat_rewrite"];
  return ["t2i", "edit"];
}

const CAP_CHECK_LABELS = {
  t2i: "生图（文生图）",
  edit: "改图（参考图编辑）",
  chat_rewrite: "对话改写",
  img2prompt: "反推提示词",
};

function hhmmNow() {
  const d = new Date();
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

export async function renderConfig(root, ctx, routeInfo = {}) {
  let activeTab = routeInfo.tab || "models";
  let pendingFocusQuota = routeInfo.focus === "quota-heading";
  const state = {
    models: [],
    capabilities: [],
    quota: null,
    info: null,
    secretSavedAt: {},
    capabilitySavedAt: {},
  };

  const tabsEl = h("div", { class: "tabs", role: "tablist", "aria-label": "系统配置页签" });
  const tabButtons = [];
  const contentEl = h("div", { role: "tabpanel" });

  function applyTabSelection(tab) {
    for (const b of tabButtons) {
      const sel = b.dataset.tab === tab;
      b.setAttribute("aria-selected", sel ? "true" : "false");
      b.tabIndex = sel ? 0 : -1;
    }
  }

  async function selectTab(tab, opts = {}) {
    const changed = tab !== activeTab;
    activeTab = tab;
    applyTabSelection(tab);
    if (!changed) {
      if (opts.focusTab) {
        const cur = tabButtons.find((b) => b.dataset.tab === tab);
        if (cur) cur.focus();
      }
      return;
    }
    // 页内切换页签（不重走 route()，避免重建页签 DOM 导致键盘焦点丢失）
    try {
      history.replaceState(null, "", `#/config?tab=${tab}`);
    } catch (_e) {
      /* ignore */
    }
    if (opts.focusTab) {
      const nb = tabButtons.find((b) => b.dataset.tab === tab);
      if (nb) nb.focus();
    }
    await renderActiveTab();
  }

  TAB_LABELS.forEach(([key, label], idx) => {
    const btn = h(
      "button",
      {
        type: "button",
        role: "tab",
        id: `cfg-tab-${key}`,
        "aria-controls": "cfg-panel",
        "aria-selected": key === activeTab ? "true" : "false",
        tabIndex: key === activeTab ? 0 : -1,
        dataset: { tab: key },
        onClick: () => selectTab(key),
        onKeydown: (e) => {
          if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
            e.preventDefault();
            const next = (idx + (e.key === "ArrowRight" ? 1 : TAB_LABELS.length - 1)) % TAB_LABELS.length;
            const nb = tabButtons[next];
            if (nb) selectTab(nb.dataset.tab, { focusTab: true });
          }
        },
      },
      label
    );
    tabButtons.push(btn);
    tabsEl.appendChild(btn);
  });
  contentEl.id = "cfg-panel";
  contentEl.setAttribute("aria-labelledby", `cfg-tab-${activeTab}`);

  const header = h(
    "div",
    { class: "panel" },
    h("h2", { style: { marginBottom: "2px" } }, "系统配置"),
    h("div", { class: "small muted" }, "模型、能力指派和额度都在这里")
  );

  clear(root).appendChild(header);
  root.appendChild(tabsEl);
  root.appendChild(contentEl);

  // ---------- 数据加载 ----------
  async function reloadModels() {
    const [models, caps] = await Promise.all([api("GET", "/api/models"), api("GET", "/api/capabilities")]);
    state.models = models || [];
    state.capabilities = (caps && caps.capabilities) || [];
  }

  async function reloadCapabilities() {
    const caps = await api("GET", "/api/capabilities");
    state.capabilities = (caps && caps.capabilities) || [];
  }

  async function reloadQuota() {
    const data = await ctx.refreshQuota();
    state.quota = data || (await api("GET", "/api/system/quota"));
    return state.quota;
  }

  async function reloadInfo() {
    state.info = await api("GET", "/api/system/info");
    return state.info;
  }

  // ---------- 密钥弹窗 ----------
  function sourceLabel(source) {
    if (source === "keychain") return "系统钥匙串";
    if (source === "external") return "由可选付费后端脚本自行管理";
    return "本机只读密钥文件（默认）";
  }

  function openSecretModal(model, mode = "set") {
    const changing = mode === "change" || (model.secret_configured && mode === "set");
    const input = h("input", {
      type: "password",
      autocomplete: "off",
      spellcheck: false,
      placeholder: "粘贴密钥，保存后不再显示",
      class: "secret-input",
    });
    const errBox = h("div", { class: "error-text small", style: { minHeight: "18px", marginTop: "6px" } });
    let closeFn = null;
    const saveBtn = h(
      "button",
      {
        class: "primary",
        type: "button",
        onClick: async () => {
          const val = input.value;
          if (!val.trim()) {
            errBox.textContent = "密钥不能为空";
            return;
          }
          saveBtn.disabled = true;
          saveBtn.textContent = "保存中…";
          try {
            const res = await api("PUT", `/api/models/${encodeURIComponent(model.key)}/secret`, { value: val });
            input.value = "";
            state.secretSavedAt[model.key] = hhmmNow();
            toast("密钥已保存");
            if (closeFn) closeFn();
            await reloadModels();
            renderModelsTab();
            if (res && res.masked_tail) {
              /* 脱敏尾号由服务端返回，界面只显示状态 */
            }
          } catch (e) {
            errBox.textContent = "保存失败：" + fmtErr(e);
            saveBtn.disabled = false;
            saveBtn.textContent = "保存密钥";
          }
        },
      },
      "保存密钥"
    );
    const cancelBtn = h("button", { type: "button", onClick: () => closeFn && closeFn() }, "取消");
    const body = h(
      "div",
      {},
      h("div", { class: "small muted", style: { marginBottom: "6px" } }, `模型：${model.display_name}（${model.secret_name || "—"}）`),
      h("div", { class: "small muted", style: { marginBottom: "6px" } }, `存放位置：${sourceLabel(model.secret_source)}`),
      input,
      errBox,
      h("div", { class: "row", style: { marginTop: "8px" } }, saveBtn, cancelBtn),
      h("div", { class: "small muted", style: { marginTop: "6px" } }, "保存后不再显示明文；页面只显示「已配置」与末 4 位尾号。")
    );
    closeFn = openModal(changing ? "更换密钥" : "填写密钥", body, []);
  }

  async function clearSecret(model) {
    const ok = await confirmDialog(
      "清除密钥",
      "清除后，用到这个密钥的模型将无法调用，直到重新填写。确认清除？",
      { danger: true, confirmLabel: "确认清除", cancelLabel: "取消" }
    );
    if (!ok) return;
    try {
      await api("DELETE", `/api/models/${encodeURIComponent(model.key)}/secret`);
      toast("密钥已清除");
      await reloadModels();
      renderModelsTab();
    } catch (e) {
      toast(fmtErr(e), "error");
    }
  }

  // ---------- 模型编辑弹窗 ----------
  function openModelEditor(existing, prefill = null, presetCapability = null) {
    const src = prefill || existing || null;
    const isEdit = !!existing && !prefill;
    let kind = src?.backend_kind || "http_json";
    if (!src && presetCapability && ["chat_rewrite", "img2prompt"].includes(presetCapability)) {
      kind = "openai_compat";
    }

    const keyIn = h("input", { value: src?.key || "", disabled: isEdit, placeholder: "小写字母/数字/_-" });
    const nameIn = h("input", { value: src?.display_name || "", placeholder: "显示名" });
    const kindSel = h(
      "select",
      {},
      Object.entries(KIND_LABELS).map(([k, label]) => h("option", { value: k }, label))
    );
    kindSel.value = kind;
    const enabledCb = h("input", { type: "checkbox" });
    enabledCb.checked = src ? !!src.enabled : true;
    const defaultCb = h("input", { type: "checkbox" });
    defaultCb.checked = src ? !!src.is_default : false;
    const secretSourceSel = h("select", {});
    function renderSecretSource(preferred) {
      clear(secretSourceSel);
      const paid = kind === "paid_imagegen";
      const choices = paid
        ? [["external", "由付费后端脚本管理（external）"]]
        : [
            ["file", "本机只读密钥文件（默认）"],
            ["keychain", "系统钥匙串"],
          ];
      for (const [v, label] of choices) secretSourceSel.appendChild(h("option", { value: v }, label));
      let desired = preferred;
      if (paid) desired = "external";
      else if (desired !== "file" && desired !== "keychain") {
        desired = src?.secret_source === "keychain" ? "keychain" : "file";
      }
      secretSourceSel.value = desired;
    }
    renderSecretSource(src?.secret_source);

    const urlIn = h("input", {
      value: "",
      placeholder: "https://…（HTTP 接口 / OpenAI 兼容 / Anthropic 兼容 / ComfyUI 必填）",
      style: { width: "100%" },
    });
    const modelNameIn = h("input", {
      value: src?.model_name || src?.backend_config?.model || "",
      placeholder: "模型名（对话与反推模型必填）",
      style: { width: "100%" },
    });

    let capsState = src ? capsFromModel(src.capabilities) : defaultCapsForKind(kind);
    if (presetCapability && CAP_CHECK_LABELS[presetCapability]) {
      capsState = { t2i: false, edit: false, chat_rewrite: false, img2prompt: false };
      capsState[presetCapability] = true;
    }

    const capsTa = h("textarea", { rows: 5 });
    const schemaTa = h("textarea", { rows: 6 });
    const defaultsTa = h("textarea", { rows: 3 });
    const backendTa = h("textarea", { rows: 8 });

    function loadJsonFromSrc(s) {
      const base = s || defaultsForKind(kind);
      capsTa.value = JSON.stringify(base.capabilities || {}, null, 2);
      schemaTa.value = JSON.stringify(base.params_schema || { version: 1, params: [] }, null, 2);
      defaultsTa.value = JSON.stringify(base.default_params || {}, null, 2);
      backendTa.value = JSON.stringify(base.backend_config || {}, null, 2);
      const be = base.backend_config || {};
      if (kind === "http_json") urlIn.value = be.url || "";
      else if (kind !== "paid_imagegen") urlIn.value = be.base_url || "";
      else urlIn.value = "";
    }
    loadJsonFromSrc(src);

    const checksBox = h("div", { class: "row" });
    const checkEls = {};
    function renderChecks() {
      clear(checksBox);
      const allowed = capCheckboxesForKind(kind);
      for (const capKey of Object.keys(CAP_CHECK_LABELS)) {
        if (!allowed.includes(capKey)) continue;
        if (capKey === "t2i" && !capsState.t2i && !capsState.edit) capsState.t2i = true;
        const cb = h("input", { type: "checkbox" });
        cb.checked = !!capsState[capKey];
        cb.addEventListener("change", () => {
          capsState[capKey] = cb.checked;
          syncCapsIntoJson();
        });
        checkEls[capKey] = cb;
        checksBox.appendChild(h("label", { class: "small" }, cb, " " + CAP_CHECK_LABELS[capKey]));
      }
    }

    function syncCapsIntoJson() {
      try {
        const obj = JSON.parse(capsTa.value || "{}");
        if (kind === "openai_compat" || kind === "anthropic_proxy") {
          obj.modes = [];
          obj.chat_rewrite = !!capsState.chat_rewrite;
          obj.img2prompt = kind === "openai_compat" ? !!capsState.img2prompt : false;
        } else {
          const modes = [];
          if (capsState.t2i) modes.push("t2i");
          if (capsState.edit) modes.push("edit");
          obj.modes = modes.length ? modes : ["t2i"];
          obj.chat_rewrite = false;
          obj.img2prompt = false;
        }
        capsTa.value = JSON.stringify(obj, null, 2);
      } catch (_e) {
        /* JSON 尚未合法：保存时再报错 */
      }
    }

    function resetForKind(newKind) {
      const prevKind = kind;
      kind = newKind;
      capsState = defaultCapsForKind(kind);
      loadJsonFromSrc(null);
      renderSecretSource(secretSourceSel.value);
      if (presetCapability && CAP_CHECK_LABELS[presetCapability] && capCheckboxesForKind(kind).includes(presetCapability)) {
        capsState[presetCapability] = true;
      }
      renderChecks();
      // 保留用户已填的显示名
      if (!nameIn.value && prevKind) nameIn.value = "";
    }

    kindSel.addEventListener("change", () => resetForKind(kindSel.value));
    renderChecks();
    syncCapsIntoJson();

    const errBox = h("div", { class: "error-text small" });
    const errDetails = h("span");

    const form = h(
      "div",
      { class: "form-grid" },
      h("label", {}, "Key"),
      keyIn,
      h("label", {}, "显示名"),
      nameIn,
      h("label", {}, "模型类型"),
      kindSel,
      h("div", { class: "full" }, h("div", { class: "small muted" }, "能力"), checksBox),
      h("label", {}, "接口地址"),
      h("div", { class: "full" }, urlIn),
      h("label", {}, "模型名"),
      h("div", { class: "full" }, modelNameIn),
      h("label", {}, "密钥来源"),
      h(
        "div",
        { class: "full" },
        secretSourceSel,
        h(
          "div",
          { class: "small muted", style: { marginTop: "4px" } },
          "默认存本机只读密钥文件（目录 0700 / 文件 0600 / 原子写）；逐条可选系统钥匙串；环境变量默认不读（仅 WB_ALLOW_ENV_KEYS=1 显式回退）。模型配置只存引用名与来源，不存密钥值。"
        )
      ),
      h(
        "label",
        {},
        "启用 / 默认"
      ),
      h(
        "span",
        { class: "row" },
        h("label", { class: "small" }, enabledCb, " 启用"),
        h("label", { class: "small" }, defaultCb, " 默认")
      ),
      h("div", { class: "full small muted" }, "密钥在保存模型后，从卡片上的「填写密钥」单独填写；这里不写明文。"),
      h(
        "details",
        { class: "full", style: { marginTop: "6px" } },
        h("summary", {}, "高级设置（JSON）"),
        h("div", { class: "small muted", style: { marginTop: "6px" } }, "capabilities JSON"),
        capsTa,
        h("div", { class: "small muted" }, "params_schema JSON"),
        schemaTa,
        h("div", { class: "small muted" }, "default_params JSON"),
        defaultsTa,
        h("div", { class: "small muted" }, "backend_config JSON（密钥只写 {{secret:NAME}} 引用，绝不写明文）"),
        backendTa
      ),
      h("div", { class: "full" }, errBox, errDetails)
    );

    openModal(isEdit ? `编辑模型：${existing.key}` : "添加模型", form, [
      { label: "取消" },
      {
        label: "保存",
        primary: true,
        onClick: async () => {
          let caps;
          let schema;
          let defaults;
          let backend;
          try {
            caps = JSON.parse(capsTa.value || "{}");
            schema = JSON.parse(schemaTa.value || "{}");
            defaults = JSON.parse(defaultsTa.value || "{}");
            backend = JSON.parse(backendTa.value || "{}");
          } catch (e) {
            errBox.textContent = "JSON 解析失败：" + e.message;
            return false;
          }
          if (kind === "openai_compat" || kind === "anthropic_proxy") {
            caps.modes = [];
            caps.chat_rewrite = !!capsState.chat_rewrite;
            caps.img2prompt = kind === "openai_compat" ? !!capsState.img2prompt : false;
          } else {
            const modes = [];
            if (capsState.t2i) modes.push("t2i");
            if (capsState.edit) modes.push("edit");
            caps.modes = modes.length ? modes : ["t2i"];
            caps.chat_rewrite = false;
            caps.img2prompt = false;
          }
          const url = urlIn.value.trim();
          if (kind === "http_json" && url) backend.url = url;
          if (["openai_compat", "anthropic_proxy", "comfyui"].includes(kind) && url) backend.base_url = url;
          const modelName = modelNameIn.value.trim();
          if ((kind === "openai_compat" || kind === "anthropic_proxy") && modelName) backend.model = modelName;
          const payload = {
            key: keyIn.value.trim(),
            display_name: nameIn.value.trim(),
            backend_kind: kind,
            enabled: enabledCb.checked,
            is_default: defaultCb.checked,
            model_name: modelName || null,
            capabilities: caps,
            params_schema: schema,
            default_params: defaults,
            backend_config: backend,
            secret_source: secretSourceSel.value,
          };
          try {
            if (isEdit) {
              delete payload.key;
              await api("PUT", `/api/models/${encodeURIComponent(existing.key)}`, payload);
              toast("已保存");
            } else {
              await api("POST", "/api/models", payload);
              toast("已添加模型");
            }
            await reloadModels();
            renderModelsTab();
            return true;
          } catch (e) {
            errBox.textContent = fmtErr(e);
            errDetails.textContent = e.details && Object.keys(e.details).length ? " · " + JSON.stringify(e.details) : "";
            return false;
          }
        },
      },
    ]);
  }

  // ---------- 页签：模型管理 ----------
  function secretRow(m) {
    if (m.backend_kind === "paid_imagegen") {
      return h("div", { class: "small muted" }, "密钥：由可选付费后端脚本自行管理");
    }
    if (!m.secret_name) {
      return h("div", { class: "small muted" }, "密钥：该模型未引用密钥");
    }
    const configured = !!m.secret_configured;
    const savedAt = state.secretSavedAt[m.key];
    const row = h(
      "div",
      { class: "row", style: { marginTop: "6px" } },
      configured
        ? h("span", { class: "small ok-text" }, `密钥：已配置（尾号 ${m.masked_tail || "—"}）`)
        : h("span", { class: "small warn-text" }, "密钥：未配置"),
      h("span", { class: "small muted" }, `来源：${sourceLabel(m.secret_source)}`),
      h(
        "button",
        { class: "small", type: "button", onClick: () => openSecretModal(m, configured ? "change" : "set") },
        configured ? "更换密钥" : "填写密钥"
      ),
      configured
        ? h("button", { class: "small danger", type: "button", onClick: () => clearSecret(m) }, "清除密钥")
        : null,
      savedAt ? h("span", { class: "small ok-text" }, `已保存 · ${savedAt}`) : null
    );
    return row;
  }

  function modelCard(m) {
    const caps = m.capabilities || {};
    const chips = CAP_CHIPS.filter(([, , fn]) => fn(caps)).map(([, label]) => h("span", { class: "chip" }, label));
    const lastTest = m.last_test;
    return h(
      "div",
      { class: "card", style: { cursor: "default" } },
      h(
        "div",
        { class: "row-between" },
        h("div", { class: "title" }, m.display_name),
        h(
          "div",
          { class: "row" },
          h("span", { class: `badge ${m.enabled ? "ok" : ""}` }, m.enabled ? "启用" : "已停用"),
          m.is_default ? h("span", { class: "badge warn" }, "默认") : null
        )
      ),
      h("div", { class: "small muted mono" }, `key: ${m.key}`),
      h(
        "div",
        { class: "row", style: { marginTop: "6px" } },
        chips.length ? h("div", { class: "chips" }, chips) : h("span", { class: "small muted" }, "未声明能力"),
        h("span", { class: "small muted" }, `类型：${KIND_SHORT[m.backend_kind] || m.backend_kind}`)
      ),
      secretRow(m),
      lastTest
        ? h(
            "div",
            { class: `small ${lastTest.ok ? "ok-text" : "error-text"}`, style: { marginTop: "4px" } },
            `最近连通测试：${lastTest.ok ? "正常" : "失败"} · ${typeof lastTest.detail === "string" ? lastTest.detail : JSON.stringify(lastTest.detail || {})} · ${fmtTime(lastTest.tested_at)}`
          )
        : h("div", { class: "small muted", style: { marginTop: "4px" } }, "最近连通测试：尚未测试"),
      h(
        "div",
        { class: "row", style: { marginTop: "8px" } },
        h("button", { class: "small", type: "button", onClick: () => openModelEditor(m) }, "编辑"),
        h("button", { class: "small", type: "button", onClick: () => openModelEditor(null, copyPayload(m)) }, "复制"),
        h(
          "button",
          {
            class: "small",
            type: "button",
            onClick: async () => {
              try {
                const r = await api("POST", `/api/models/${encodeURIComponent(m.key)}/test`);
                const detail = typeof r.detail === "string" ? r.detail : JSON.stringify(r.detail || {});
                toast(r.ok ? `连通正常：${detail}` : `连通失败：${detail}`, r.ok ? "info" : "error");
                await reloadModels();
                renderModelsTab();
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
                class: "small",
                type: "button",
                disabled: !m.enabled,
                onClick: async () => {
                  try {
                    await api("POST", `/api/models/${encodeURIComponent(m.key)}/default`);
                    toast("已设为默认");
                    await Promise.all([reloadModels(), reloadCapabilities()]);
                    renderModelsTab();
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
            class: `small ${m.enabled ? "danger" : ""}`,
            type: "button",
            onClick: async () => {
              if (m.enabled) {
                const impacted = state.capabilities.filter(
                  (c) =>
                    c.selected_model_key === m.key ||
                    (!c.selected_model_key && m.is_default && c.effective_model_key === m.key)
                );
                if (impacted.length) {
                  const labels = impacted.map((c) => `「${c.label}」`).join("、");
                  const ok = await confirmDialog(
                    "停用模型",
                    `停用后，${labels}会暂时没有可用模型。仍然停用？`,
                    { danger: true, confirmLabel: "仍然停用", cancelLabel: "取消" }
                  );
                  if (!ok) return;
                }
              }
              try {
                await api("POST", `/api/models/${encodeURIComponent(m.key)}/disable`, { enabled: !m.enabled });
                toast(m.enabled ? "已停用" : "已启用");
                await Promise.all([reloadModels(), reloadCapabilities()]);
                renderModelsTab();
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

  function copyPayload(m) {
    return {
      key: m.key + "-copy",
      display_name: m.display_name + "（副本）",
      backend_kind: m.backend_kind,
      enabled: true,
      is_default: false,
      model_name: m.model_name,
      capabilities: m.capabilities,
      params_schema: m.params_schema,
      default_params: m.default_params,
      backend_config: m.backend_config,
    };
  }

  async function renderModelsTab() {
    contentEl.setAttribute("aria-labelledby", "cfg-tab-models");
    try {
      await reloadModels();
    } catch (e) {
      clear(contentEl).appendChild(h("div", { class: "panel error-text" }, fmtErr(e)));
      return;
    }
    const templateSel = h(
      "select",
      {},
      h("option", { value: "http_json" }, "HTTP 生图模型模板"),
      h("option", { value: "openai_compat" }, "OpenAI 兼容（对话/反推）模板"),
      h("option", { value: "anthropic_proxy" }, "Anthropic 兼容代理（对话）模板")
    );
    const top = h(
      "div",
      { class: "panel row-between" },
      h(
        "div",
        {},
        h("strong", {}, "模型管理"),
        h("div", { class: "small muted" }, "添加模型并声明能力；密钥保存后只显示「已配置 + 尾号」，不回显明文。")
      ),
      h(
        "div",
        { class: "row" },
        h("button", { class: "primary", type: "button", onClick: () => openModelEditor(null, null) }, "＋ 添加模型"),
        templateSel,
        h(
          "button",
          {
            type: "button",
            onClick: () => {
              const tpl = templateSel.value === "openai_compat" ? openaiTemplate() : templateSel.value === "anthropic_proxy" ? anthropicTemplate() : httpJsonTemplate();
              openModelEditor(null, tpl);
            },
          },
          "从模板添加"
        )
      )
    );
    const listBox = h("div", { class: "grid-cards" });
    clear(contentEl).appendChild(top);
    if (!state.models.length) {
      contentEl.appendChild(
        h(
          "div",
          { class: "panel" },
          h("div", {}, "还没有模型。添加一个模型，再在『能力指派』里告诉系统每种用途用哪个。"),
          h("div", { class: "row", style: { marginTop: "8px" } }, h("button", { class: "primary", type: "button", onClick: () => openModelEditor(null, null) }, "添加第一个模型"))
        )
      );
    } else {
      for (const m of state.models) listBox.appendChild(modelCard(m));
      contentEl.appendChild(listBox);
    }
    if (ctx.pendingModelEditor) {
      const preset = ctx.pendingModelEditor.capability;
      ctx.pendingModelEditor = null;
      openModelEditor(null, null, preset);
    }
    if (ctx.openSecretKey) {
      const key = ctx.openSecretKey;
      ctx.openSecretKey = null;
      const m = state.models.find((x) => x.key === key);
      if (m) openSecretModal(m, "set");
    }
  }

  // ---------- 页签：能力指派 ----------
  async function renderAbilitiesTab() {
    contentEl.setAttribute("aria-labelledby", "cfg-tab-abilities");
    try {
      await reloadCapabilities();
    } catch (e) {
      clear(contentEl).appendChild(h("div", { class: "panel error-text" }, fmtErr(e)));
      return;
    }
    const savedAtMap = state.capabilitySavedAt;
    const box = h(
      "div",
      { class: "panel" },
      h("h2", {}, "能力指派"),
      h("div", { class: "small muted", style: { marginBottom: "8px" } }, "告诉系统：每种用途，用哪个模型。只列出已启用且具备该能力的模型；未单独指派时回退到「默认」且具备该能力的模型。")
    );
    for (const row of state.capabilities) {
      const emptyNoModels = !row.declared_models || row.declared_models.length === 0;
      if (emptyNoModels) {
        box.appendChild(
          h(
            "div",
            { class: "cap-row" },
            h(
              "div",
              {},
              h("div", { class: "small" }, h("strong", {}, row.label)),
              h("div", { class: "small muted" }, row.description)
            ),
            h(
              "div",
              { class: "panel", style: { margin: 0 } },
              h("div", { class: "small" }, `还没有支持「${row.label}」的模型。`),
              h(
                "button",
                {
                  class: "small",
                  type: "button",
                  style: { marginTop: "6px" },
                  onClick: () => {
                    ctx.pendingModelEditor = { capability: row.capability };
                    ctx.navigate("#/config?tab=models");
                  },
                },
                "去添加模型 →"
              )
            )
          )
        );
        continue;
      }
      const sel = h(
        "select",
        {},
        h("option", { value: "" }, "请选择模型…"),
        (row.options || []).map((o) =>
          h("option", { value: o.key, selected: o.key === (row.selected_model_key || "") }, `${o.display_name}${o.is_default ? "（默认）" : ""}`)
        )
      );
      sel.value = row.selected_model_key || "";
      const saveMsg = h("div", { class: "small ok-text" }, savedAtMap[row.capability] ? `已保存 ${savedAtMap[row.capability]}` : "");
      const errMsg = h("div", { class: "small error-text" });
      const prevValue = row.selected_model_key || "";
      sel.addEventListener("change", async () => {
        sel.disabled = true;
        errMsg.textContent = "";
        saveMsg.textContent = "";
        try {
          const updated = await api("PUT", `/api/capabilities/${encodeURIComponent(row.capability)}`, {
            model_key: sel.value || null,
          });
          const idx = state.capabilities.findIndex((c) => c.capability === row.capability);
          if (idx >= 0) state.capabilities[idx] = updated;
          savedAtMap[row.capability] = hhmmNow();
          await renderAbilitiesTab();
        } catch (e) {
          sel.value = prevValue;
          errMsg.textContent = "没保存上：" + fmtErr(e);
        } finally {
          sel.disabled = false;
        }
      });
      const infoLines = [];
      if (row.warning) infoLines.push(h("div", { class: `small ${row.status === "assigned" || row.status === "default" ? "muted" : "warn-text"}` }, row.warning));
      if (row.secret_warning) {
        infoLines.push(
          h(
            "button",
            {
              class: "small warn-text",
              type: "button",
              style: { background: "transparent", border: "none", padding: 0, textDecoration: "underline", cursor: "pointer" },
              onClick: () => {
                ctx.openSecretKey = row.effective_model_key;
                ctx.navigate("#/config?tab=models");
              },
            },
            row.secret_warning
          )
        );
      }
      if (row.status === "default" && row.effective_model_key) {
        infoLines.push(h("div", { class: "small muted" }, `未单独指派，当前回退到默认模型『${(row.effective_model && row.effective_model.display_name) || row.effective_model_key}』`));
      }
      const optionNames = (row.options || []).map((o) => o.display_name).join("、");
      box.appendChild(
        h(
          "div",
          { class: "cap-row" },
          h(
            "div",
            {},
            h("div", { class: "small" }, h("strong", {}, row.label)),
            h("div", { class: "small muted" }, row.description)
          ),
          h(
            "div",
            {},
            h("div", { class: "row", style: { alignItems: "stretch" } }, sel),
            h("div", { class: "row", style: { marginTop: "4px" } }, saveMsg, errMsg),
            ...infoLines,
            h("div", { class: "small muted", style: { marginTop: "4px" } }, optionNames ? `可选：${optionNames}` : "可选：无（没有已启用且具备该能力的模型）")
          )
        )
      );
    }
    clear(contentEl).appendChild(box);
  }

  // ---------- 页签：额度与用量 ----------
  async function renderQuotaTab(shouldFocusHeading = false) {
    contentEl.setAttribute("aria-labelledby", "cfg-tab-quota");
    let d;
    try {
      d = await reloadQuota();
    } catch (e) {
      clear(contentEl).appendChild(h("div", { class: "panel error-text" }, fmtErr(e)));
      return;
    }
    const form = {
      enabled: !!d.enabled,
      daily: d.daily_cny === null || d.daily_cny === undefined ? "" : String(d.daily_cny),
      total: d.total_cny === null || d.total_cny === undefined ? "" : String(d.total_cny),
    };
    let dirty = false;
    let detailsOpen = false;

    const heading = h("h2", { tabindex: "-1", id: "quota-heading", style: { marginBottom: "4px" } }, "额度与用量");
    const dirtyEl = h("span", { class: "small warn-text" });
    const saveMsg = h("div", { class: "small ok-text" });
    const saveErr = h("div", { class: "small error-text" });
    const formErr = h("div", { class: "small error-text" });
    const warningEl = h("div", { class: "small warn-text" });
    const disabledNote = h("div", { class: "small muted" }, "限额未开启：只统计用量，不拦截（下面仍会记录每一笔花费）。");
    const fieldsBox = h("div", { class: "quota-form" });
    const statusText = h("span", { class: "small muted" });
    const switchBtn = h("button", {
      type: "button",
      role: "switch",
      "aria-checked": "false",
      style: { minWidth: "72px" },
    });

    function readCap(raw) {
      const s = String(raw ?? "").trim();
      if (!s) return { ok: true, value: null };
      if (!/^\d+(\.\d{1,2})?$/.test(s)) return { ok: false, value: null };
      const n = Number(s);
      if (!Number.isFinite(n) || n <= 0) return { ok: false, value: null };
      return { ok: true, value: n };
    }

    function updateDirty() {
      dirtyEl.textContent = dirty ? "有未保存的修改" : "";
    }

    function updateWarnings() {
      const daily = readCap(form.daily);
      const total = readCap(form.total);
      formErr.textContent = "";
      if (form.enabled) {
        if (!daily.ok || !total.ok) {
          formErr.textContent = "请输入大于 0 的数字（最多两位小数）";
        } else if (daily.value !== null && total.value !== null && daily.value > total.value) {
          warningEl.textContent = "每日额度高于总额度，实际会先撞到总额度。";
        } else {
          warningEl.textContent = "";
        }
      } else {
        warningEl.textContent = "";
      }
    }

    function renderQuotaForm() {
      const on = form.enabled;
      switchBtn.textContent = on ? "开启限额" : "开启限额";
      switchBtn.setAttribute("aria-checked", on ? "true" : "false");
      switchBtn.style.background = on ? "#274b86" : "";
      switchBtn.style.borderColor = on ? "#3d6fbf" : "";
      statusText.textContent = on ? "已开启" : "未开启";
      statusText.className = `small ${on ? "ok-text" : "muted"}`;
      clear(fieldsBox);
      if (!on) {
        clear(contentEl).appendChild(
          h(
            "div",
            { class: "panel" },
            heading,
            h("div", { class: "row-between" }, h("div", { class: "row" }, switchBtn, statusText, dirtyEl), null),
            disabledNote,
            h("div", { style: { marginTop: "8px" } }, h("button", { class: "primary", type: "button", onClick: saveQuota }, "保存额度")),
            saveMsg,
            saveErr,
            formErr
          )
        );
        appendUsageSections();
        return;
      }
      const dailyInput = h("input", {
        type: "text",
        inputmode: "decimal",
        value: form.daily,
        placeholder: "例如 20",
        onInput: (e) => {
          form.daily = e.target.value;
          dirty = true;
          updateDirty();
          updateWarnings();
        },
      });
      const totalInput = h("input", {
        type: "text",
        inputmode: "decimal",
        value: form.total,
        placeholder: "例如 100",
        onInput: (e) => {
          form.total = e.target.value;
          dirty = true;
          updateDirty();
          updateWarnings();
        },
      });
      fieldsBox.appendChild(h("label", {}, "每日额度（¥）"));
      fieldsBox.appendChild(h("div", { class: "row" }, h("span", { class: "muted" }, "¥"), dailyInput, h("span", { class: "small muted" }, "每天 0 点清零")));
      fieldsBox.appendChild(h("label", {}, "总额度（¥）"));
      fieldsBox.appendChild(h("div", { class: "row" }, h("span", { class: "muted" }, "¥"), totalInput, h("span", { class: "small muted" }, "从开始使用累计")));
      fieldsBox.appendChild(h("div", { class: "small muted", style: { gridColumn: "1 / -1" } }, "留空表示这一项不设上限"));
      clear(contentEl).appendChild(
        h(
          "div",
          { class: "panel" },
          heading,
          h("div", { class: "row-between" }, h("div", { class: "row" }, switchBtn, statusText, dirtyEl), null),
          fieldsBox,
          warningEl,
          formErr,
          h("div", { class: "row", style: { marginTop: "10px" } }, h("button", { class: "primary", type: "button", onClick: saveQuota }, "保存额度")),
          saveMsg,
          saveErr
        )
      );
      appendUsageSections();
    }

    function appendUsageSections() {
      const cur = state.quota || d;
      const usage = cur.usage || { today: {}, all_time: {} };
      const usageCards = h(
        "div",
        { class: "grid-cards", style: { marginTop: "8px" } },
        usageCard("今日已用", fmtYuan(cur.today_used_cny)),
        usageCard("今日剩余", cur.daily_cny === null || cur.daily_cny === undefined ? "未设上限" : fmtYuan(cur.today_remaining_cny)),
        usageCard("总额已用", fmtYuan(cur.total_used_cny)),
        usageCard("总额剩余", cur.total_cny === null || cur.total_cny === undefined ? "未设上限" : fmtYuan(cur.total_remaining_cny))
      );
      const detailRows = [
        ["生图", fmtYuan(usage.today?.generation), fmtYuan(usage.all_time?.generation)],
        ["对话改写", fmtYuan(usage.today?.chat_rewrite), fmtYuan(usage.all_time?.chat_rewrite)],
        ["反推", fmtYuan(usage.today?.img2prompt), fmtYuan(usage.all_time?.img2prompt)],
      ];
      const detailBox = h("div");
      const detailBtn = h(
        "button",
        {
          class: "small",
          type: "button",
          style: { marginTop: "8px" },
          onClick: () => {
            detailsOpen = !detailsOpen;
            renderDetails();
          },
        },
        "查看明细"
      );
      function renderDetails() {
        clear(detailBox);
        if (!detailsOpen) return;
        detailBox.appendChild(
          h(
            "table",
            { class: "simple", style: { marginTop: "6px" } },
            h("tr", {}, ["类型", "今日", "累计"].map((x) => h("th", {}, x))),
            detailRows.map((r) => h("tr", {}, r.map((x) => h("td", {}, x))))
          )
        );
      }
      const usagePanel = h(
        "div",
        { class: "panel" },
        h("h2", {}, "当前用量"),
        h("div", { class: "small muted" }, "与底部额度栏同源（只统计工作台自己记录的每次调用花费）。"),
        usageCards,
        h("div", { class: "small muted", style: { marginTop: "6px" } }, `更新时间：${fmtTime(cur.updated_at)}`),
        detailBtn,
        detailBox
      );
      const rules = h(
        "div",
        { class: "panel small muted" },
        h("h2", { style: { color: "var(--text)" } }, "限额规则说明"),
        h("div", {}, "账本怎么记：每次生图、对话改写、反推花了多少，工作台都记在自己的记录里；『今日已用』是今天 0 点起的合计，『总额已用』是开始使用以来的合计。这里不读取外部脚本的额度或状态。"),
        h("div", { style: { marginTop: "4px" } }, "限额怎么拦：开启后，每次花钱的操作提交前先看账本：『已用 ＋ 这次预估』超过每日或总额度，就当场拦下并告诉你原因——不会提交，也不会扣费。"),
        h("div", { style: { marginTop: "4px" } }, "关闭限额：只统计、不拦截，底部栏和本页仍显示已用金额。"),
        h("div", { style: { marginTop: "4px" } }, "额度是这块工作台的全局设置（单个使用者）。")
      );
      contentEl.appendChild(usagePanel);
      contentEl.appendChild(rules);
    }

    function usageCard(label, value) {
      return h("div", { class: "card", style: { cursor: "default" } }, h("div", { class: "small muted" }, label), h("div", { class: "title tabular" }, value));
    }

    async function saveQuota() {
      saveMsg.textContent = "";
      saveErr.textContent = "";
      const daily = readCap(form.daily);
      const total = readCap(form.total);
      if (!daily.ok || !total.ok) {
        formErr.textContent = "请输入大于 0 的数字（最多两位小数）";
        return;
      }
      formErr.textContent = "";
      const cur = state.quota || d;
      if (form.enabled) {
        let risk = null;
        if (daily.value !== null && daily.value < cur.today_used_cny) {
          risk = { label: "今日已用", used: cur.today_used_cny, value: daily.value };
        } else if (total.value !== null && total.value < cur.total_used_cny) {
          risk = { label: "累计已用", used: cur.total_used_cny, value: total.value };
        }
        if (risk) {
          const ok = await confirmDialog(
            "确认保存额度",
            `${risk.label} ${fmtYuan(risk.used)}，新额度 ${fmtYuan(risk.value)} 低于已用金额，保存后新的操作会被拦下。仍然保存？`,
            { confirmLabel: "仍然保存", cancelLabel: "取消" }
          );
          if (!ok) return;
        }
      }
      try {
        const payload = {
          enabled: !!form.enabled,
          daily_cny: form.enabled ? daily.value : null,
          total_cny: form.enabled ? total.value : null,
        };
        // 关闭限额也保留已填的额度值，方便下次开启
        if (!form.enabled) {
          payload.daily_cny = daily.value;
          payload.total_cny = total.value;
        }
        const updated = await api("PUT", "/api/system/quota", payload);
        state.quota = updated;
        await ctx.refreshQuota();
        dirty = false;
        updateDirty();
        saveMsg.textContent = "已保存，新的额度立即生效";
        toast("额度已保存");
        form.daily = updated.daily_cny === null || updated.daily_cny === undefined ? "" : String(updated.daily_cny);
        form.total = updated.total_cny === null || updated.total_cny === undefined ? "" : String(updated.total_cny);
        form.enabled = !!updated.enabled;
        renderQuotaForm();
      } catch (e) {
        saveErr.textContent = "保存失败：" + fmtErr(e);
      }
    }

    switchBtn.addEventListener("click", () => {
      form.enabled = !form.enabled;
      dirty = true;
      updateDirty();
      updateWarnings();
      renderQuotaForm();
    });
    renderQuotaForm();
    updateWarnings();
    if (shouldFocusHeading) {
      try {
        heading.focus();
      } catch (_e) {
        /* ignore */
      }
    }
  }

  // ---------- 页签：运行状态 ----------
  async function renderStatusTab() {
    contentEl.setAttribute("aria-labelledby", "cfg-tab-status");
    let info;
    try {
      info = await reloadInfo();
    } catch (e) {
      clear(contentEl).appendChild(h("div", { class: "panel error-text" }, fmtErr(e)));
      return;
    }
    const defs = info.definitions || {};
    const dirs = info.dirs || {};
    const gc = info.gc_preview || {};
    const optional = defs.optional_paid_backend || {};
    const card = (title, rows) =>
      h(
        "div",
        { class: "card", style: { cursor: "default" } },
        h("div", { class: "title" }, title),
        h(
          "table",
          { class: "simple" },
          rows.map(([k, v]) => h("tr", {}, h("td", { class: "muted", style: { width: "42%" } }, String(k)), h("td", { class: "mono" }, String(v ?? ""))))
        )
      );
    const modelRows = (info.models || []).map((m) => {
      const lt = m.last_test;
      const testText = lt ? `${lt.ok ? "正常" : "失败"} · ${typeof lt.detail === "string" ? lt.detail : JSON.stringify(lt.detail || {})} · ${fmtTime(lt.tested_at)}` : "尚未测试";
      const secretText = m.secret_name ? (m.secret_configured ? `已配置（尾号 ${m.masked_tail || "—"}）` : "未配置") : "未使用密钥";
      return [m.display_name, `${m.backend_kind} · ${m.enabled ? "启用" : "停用"} · 密钥：${secretText} · 最近连通：${testText}`];
    });
    const capRows = (info.capabilities || []).map((c) => [c.label, c.warning || (c.effective_model_key ? `当前：${c.effective_model_key}` : "—")]);
    clear(contentEl).appendChild(
      h(
        "div",
        {},
        h(
          "div",
          { class: "panel row-between" },
          h("div", {}, h("strong", {}, "运行状态"), h("div", { class: "small muted" }, "只读信息；密钥只显示「是否已配置」与尾号，绝不显示明文。")),
          h(
            "button",
            {
              class: "small",
              type: "button",
              onClick: async () => {
                await reloadInfo();
                renderStatusTab();
              },
            },
            "刷新"
          )
        ),
        h(
          "div",
          { class: "grid-cards" },
          card("运行目录", [
            ["WB_HOME", info.wb_home],
            ["数据库", info.db_path],
            ["数据库大小", bytes(dirs.db_bytes)],
            ["上传目录", bytes(dirs.uploads_bytes)],
            ["产物目录", bytes(dirs.outputs_bytes)],
            ["版本", defs.version],
            ["上限", `N≤${defs.max_n_per_generation} · 上下文 ${defs.context_turns} 轮`],
          ]),
          card("计数", Object.entries(info.counts || {}).map(([k, v]) => [k, String(v)])),
          card("上传 gc 预览（默认只预览）", [
            ["上传总数", String(gc.uploads_total ?? "?")],
            ["30 天未引用可清理", `${gc.orphan_count ?? "?"} 个 / ${bytes(gc.orphan_bytes)}`],
            ["最小年龄（天）", String(gc.min_age_days ?? "?")],
            ["同意声明时间", info.consent?.img2prompt_at || "未同意"],
          ]),
          card("可选付费后端", [
            ["状态", optional.used ? "已启用为可选后端（非必需）" : "未使用"],
            ["模型", (optional.models || []).map((m) => `${m.display_name}${m.enabled ? "" : "（停用）"}`).join("、") || "—"],
          ])
        ),
        h("div", { class: "panel" }, h("h2", {}, "模型与最近连通测试"), modelRows.length ? h("table", { class: "simple" }, modelRows.map(([k, v]) => h("tr", {}, h("td", { class: "muted" }, k), h("td", {}, v)))) : h("div", { class: "small muted" }, "还没有模型")),
        h("div", { class: "panel" }, h("h2", {}, "能力指派现状"), h("table", { class: "simple" }, capRows.map(([k, v]) => h("tr", {}, h("td", { class: "muted", style: { width: "120px" } }, k), h("td", {}, v))))),
        h(
          "div",
          { class: "panel small muted" },
          h("h2", { style: { color: "var(--text)" } }, "边界与安全"),
          h("div", {}, "· 默认只监听 127.0.0.1；非回环绑定必须 --token；Host/Origin 校验 + X-WB-Request + CSP。"),
          h("div", {}, "· 模型密钥只经工作台密钥接口读写，界面/日志/审计/导出不回显明文（最多显示已配置状态与末 4 位尾号）。"),
          h("div", {}, "· 上传/产物在 WB_HOME 下；不自动写入仓库目录，不自动发布。"),
          h("div", {}, "· 日志/审计只记元数据，不记 prompt 正文、token、密钥、图片 base64。"),
          h("div", {}, "· 反推会把图片 base64 发给你在系统配置里选定的模型端点；请确认已同意用途与版权提示。")
        )
      )
    );
  }

  function bytes(n) {
    const v = Number(n || 0);
    if (v >= 1024 * 1024) return (v / 1024 / 1024).toFixed(2) + " MB";
    if (v >= 1024) return (v / 1024).toFixed(1) + " KB";
    return v + " B";
  }

  // ---------- 路由（页签） ----------
  async function renderActiveTab() {
    applyTabSelection(activeTab);
    contentEl.setAttribute("aria-labelledby", `cfg-tab-${activeTab}`);
    clear(contentEl).appendChild(h("div", { class: "loading" }, "加载中…"));
    if (activeTab === "models") await renderModelsTab();
    else if (activeTab === "abilities") await renderAbilitiesTab();
    else if (activeTab === "quota") {
      const focusHeading = pendingFocusQuota;
      pendingFocusQuota = false;
      await renderQuotaTab(focusHeading);
    } else await renderStatusTab();
  }

  ctx.setCleanup(() => {});
  await renderActiveTab();
}
