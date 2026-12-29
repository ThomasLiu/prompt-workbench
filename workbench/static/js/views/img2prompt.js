// 反推提示词页：上传（隐私声明）→ 三档风格 → 异步 run 轮询 → 草稿编辑 → adopt 新提示词/追加版本 → 历史。
import { api, fmtErr } from "../api.js";
import {
  h,
  clear,
  fmtTime,
  fmtCost,
  fmtYuan,
  toast,
  openModal,
  STYLE_LABELS,
  quotaExceededInfo,
  quotaBlockFromError,
  inlineQuotaAlert,
} from "../ui.js";

export async function renderImg2Prompt(root, ctx) {
  const state = {
    consentAt: null,
    upload: null,
    previewUrl: null,
    style: "zh_natural",
    run: null,
    pollTimer: null,
    busy: false,
    unmounted: false,
    cap: null,
    quota: null,
    error: null,
  };
  ctx.setCleanup(() => {
    state.unmounted = true;
    if (state.pollTimer) clearTimeout(state.pollTimer);
    if (state.previewUrl) URL.revokeObjectURL(state.previewUrl);
  });

  async function refreshCapability() {
    try {
      const resp = await api("GET", "/api/capabilities");
      const list = (resp && resp.capabilities) || [];
      state.cap = list.find((c) => c.capability === "img2prompt") || null;
    } catch (_e) {
      state.cap = null;
    }
  }
  async function refreshQuotaState() {
    try {
      if (ctx.refreshQuota) await ctx.refreshQuota();
      state.quota = ctx.getQuota ? ctx.getQuota() : state.quota;
    } catch (_e) {
      /* ignore */
    }
  }

  try {
    const info = await api("GET", "/api/system/info");
    state.consentAt = info.consent?.img2prompt_at || null;
  } catch (_e) {
    /* ignore */
  }
  await Promise.all([refreshCapability(), refreshQuotaState()]);

  function modelReady() {
    const c = state.cap;
    if (!c) return false;
    return !!c.effective_model_key && !c.secret_warning && !["disabled", "missing", "incompatible"].includes(c.status);
  }

  const consentBox = h("div");
  const uploadBox = h("div", { class: "panel" });
  const resultBox = h("div");
  const historyBox = h("div");

  const layout = h(
    "div",
    {},
    h("div", { class: "panel" }, h("h2", {}, "反推提示词"), h("div", { class: "small muted" }, "上传一张参考画面，由你在「系统配置」里选定的反推模型生成可编辑提示词草稿；仅用于学习/构图/配色参考，不得复刻受版权保护的角色或冒用他人作品。")),
    consentBox,
    uploadBox,
    resultBox,
    historyBox
  );
  clear(root).appendChild(layout);

  function renderConsent() {
    clear(consentBox);
    if (state.consentAt) return;
    const cb = h("input", { type: "checkbox" });
    consentBox.appendChild(
      h(
        "div",
        { class: "panel", style: { borderColor: "#6d5415" } },
        h("div", { class: "small warn-text" }, "首次使用声明：图片将以 base64 发送至你在系统配置中选定并启用的反推模型接口进行反推；仅用于学习参考，请勿用于复刻受版权保护的角色/作品。"),
        h(
          "div",
          { class: "row", style: { marginTop: "6px" } },
          h("label", { class: "small" }, cb, " 我已阅读并同意"),
          h(
            "button",
            {
              class: "primary",
              onClick: async () => {
                if (!cb.checked) {
                  toast("请先勾选同意", "error");
                  return;
                }
                try {
                  await api("POST", "/api/system/consent", { kind: "img2prompt", accepted: true });
                  state.consentAt = new Date().toISOString();
                  renderConsent();
                  toast("已记录同意时间");
                } catch (e) {
                  toast(fmtErr(e), "error");
                }
              },
            },
            "同意并继续"
          )
        )
      )
    );
  }

  function renderUploadBox() {
    const fileInput = h("input", { type: "file", accept: "image/png,image/jpeg,image/webp" });
    fileInput.addEventListener("change", async () => {
      const f = (fileInput.files || [])[0];
      if (!f) return;
      if (state.previewUrl) URL.revokeObjectURL(state.previewUrl);
      state.previewUrl = URL.createObjectURL(f);
      renderUploadBox();
      try {
        const fd = new FormData();
        fd.append("file", f);
        fd.append("purpose", "img2prompt");
        const up = await api("POST", "/api/uploads", fd);
        state.upload = up;
        toast(up.deduplicated ? "图片已存在（去重复用）" : "上传成功");
      } catch (e) {
        state.upload = null;
        toast(fmtErr(e), "error");
      }
      renderUploadBox();
    });
    const styleSel = h(
      "div",
      { class: "row" },
      [
        ["zh_natural", "中文自然语言（适合自然语言生图模型）"],
        ["en_natural", "英文自然语言（适合英文自然语言生图模型）"],
        ["en_tags", "英文 tag（适合 SDXL/LoRA）"],
      ].map(([val, label]) =>
        h(
          "label",
          { class: "small" },
          h("input", {
            type: "radio",
            name: "i2p-style",
            value: val,
            checked: state.style === val,
            onChange: () => { state.style = val; },
          }),
          " " + label
        )
      )
    );
    const extra = h("input", { placeholder: "可选补充指令，如：保留角色名以外的全部视觉细节", style: { width: "100%" } });
    const ready = modelReady();
    const quotaInfo = quotaExceededInfo(state.quota);
    const alerts = h("div");
    if (!ready) {
      const cap = state.cap;
      const msg = cap
        ? cap.warning || cap.secret_warning || "还没有可用的『反推提示词』模型，请先到 系统配置 → 能力指派 选择模型。"
        : "还没有可用的『反推提示词』模型，请先到 系统配置 → 能力指派 选择模型。";
      const extraMsg = cap && cap.secret_warning && cap.warning ? cap.secret_warning : null;
      alerts.appendChild(
        h(
          "div",
          { class: "inline-alert" },
          h("div", {}, msg),
          extraMsg ? h("div", { class: "small" }, extraMsg) : null,
          h(
            "div",
            { class: "row" },
            h(
              "button",
              { class: "small", type: "button", onClick: () => ctx.navigate(cap && cap.secret_warning ? "#/config?tab=models" : "#/config?tab=abilities") },
              "去系统配置 →"
            )
          )
        )
      );
    }
    if (quotaInfo) alerts.appendChild(inlineQuotaAlert(quotaInfo, () => ctx.navigate("#/config?tab=quota")));
    if (state.error) alerts.appendChild(h("div", { class: "inline-alert" }, state.error));
    const disabledReason = !ready
      ? "没有可用的反推提示词模型"
      : quotaInfo
        ? "额度已用完，新操作会被拦下"
        : "";
    clear(uploadBox).appendChild(
      h(
        "div",
        {},
        h("h2", {}, "1) 上传参考图"),
        fileInput,
        state.previewUrl
          ? h(
              "div",
              { class: "row", style: { marginTop: "8px" } },
              h("img", { src: state.previewUrl, alt: "预览", style: { maxWidth: "240px", maxHeight: "180px", borderRadius: "8px", border: "1px solid var(--line)" } }),
              h(
                "div",
                { class: "small muted" },
                state.upload
                  ? `upload #${state.upload.upload_id} · ${state.upload.mime} · ${state.upload.bytes} B · ${state.upload.width || "?"}×${state.upload.height || "?"} · sha ${state.upload.sha256.slice(0, 12)}…`
                  : "上传中…"
              )
            )
          : h("div", { class: "small muted", style: { marginTop: "6px" } }, "支持 png / jpg / webp，≤10MB（会校验类型与魔数）"),
        h("h2", { style: { marginTop: "10px" } }, "2) 风格与补充指令"),
        styleSel,
        h("div", { style: { marginTop: "6px" } }, extra),
        alerts,
        h(
          "div",
          { class: "row", style: { marginTop: "8px" } },
          h(
            "button",
            {
              class: "primary",
              disabled: state.busy || !state.upload || !ready || !!quotaInfo,
              onClick: () => startRun(extra.value.trim()),
            },
            state.busy ? "反推中…" : "反推"
          ),
          disabledReason ? h("span", { class: "small warn-text" }, disabledReason) : null,
          state.style === "en_tags" ? h("span", { class: "small muted" }, "tag 语法偏 SDXL/LoRA；需要自然语言描述时可另存英文/中文自然语言版本") : null
        )
      )
    );
  }

  function stopPoll() {
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
  }

  async function startRun(extraInstruction) {
    if (!state.upload || state.busy) return;
    if (!state.consentAt) {
      toast("请先同意首次使用声明", "error");
      return;
    }
    await refreshQuotaState();
    if (quotaExceededInfo(state.quota)) {
      renderUploadBox();
      return;
    }
    if (!modelReady()) {
      await refreshCapability();
      renderUploadBox();
      return;
    }
    state.busy = true;
    state.run = null;
    state.error = null;
    renderUploadBox();
    renderResult();
    try {
      const res = await api("POST", "/api/img2prompt", {
        upload_id: state.upload.upload_id,
        style: state.style,
        extra_instruction: extraInstruction || "",
      });
      state.run = { id: res.run_id, run_id: res.run_id, status: "queued" };
      renderResult();
      pollRun(res.run_id);
    } catch (e) {
      state.busy = false;
      if (e.code === "blocked_quota") {
        await refreshQuotaState();
        state.error = null;
        renderUploadBox();
        return;
      }
      if (e.code === "model_unavailable" || e.code === "model_secret_missing" || e.code === "model_disabled") {
        await refreshCapability();
        state.error = null;
        renderUploadBox();
        return;
      }
      state.error = fmtErr(e);
      renderUploadBox();
      toast(fmtErr(e), "error");
    }
  }

  function pollRun(runId) {
    stopPoll();
    if (state.unmounted) return;
    state.pollTimer = setTimeout(async () => {
      if (state.unmounted) return;
      try {
        const run = await api("GET", `/api/img2prompt/${runId}`);
        state.run = run;
        if (["succeeded", "failed"].includes(run.status)) {
          state.busy = false;
          await refreshQuotaState();
          renderUploadBox();
          renderResult(true);
          loadHistory();
        } else {
          renderResult();
          pollRun(runId);
        }
      } catch (e) {
        state.busy = false;
        renderUploadBox();
        toast(fmtErr(e), "error");
      }
    }, 700);
  }

  let draft = { positive: "", negative: "", note: "" };

  function renderResult(fillDraft = false) {
    clear(resultBox);
    const run = state.run;
    if (!run) return;
    if (fillDraft) {
      draft = {
        positive: run.parsed_positive || "",
        negative: run.parsed_negative || "",
        note: run.description || "",
      };
    }
    if (["queued", "running"].includes(run.status)) {
      resultBox.appendChild(
        h("div", { class: "panel" }, h("h2", {}, "反推结果"), h("div", { class: "small muted" }, `运行 #${run.run_id || run.id}：${run.status === "queued" ? "排队中" : "模型推理中"}…`))
      );
      return;
    }
    if (run.status === "failed") {
      resultBox.appendChild(
        h(
          "div",
          { class: "panel" },
          h("h2", {}, "反推失败"),
          h("div", { class: "error-text" }, run.error || "未知错误"),
          h("div", { class: "small muted", style: { marginTop: "4px" } }, "不会静默降级或改用其他模型；可检查密钥/网络后点「再反推一次」。")
        )
      );
      return;
    }
    const posTa = h("textarea", { rows: 4, value: draft.positive, onInput: (e) => { draft.positive = e.target.value; } });
    const negTa = h("textarea", { rows: 2, value: draft.negative, onInput: (e) => { draft.negative = e.target.value; } });
    const noteIn = h("input", { value: draft.note, style: { width: "100%" }, onInput: (e) => { draft.note = e.target.value; } });
    const style = run.style;
    resultBox.appendChild(
      h(
        "div",
        { class: "panel" },
        h(
          "div",
          { class: "row-between" },
          h("h2", {}, `3) 反推草稿（${STYLE_LABELS[style] || style}）`),
          h("span", { class: "small muted" }, `${run.vlm_model || ""} · ${fmtCost(run.cost_cny)} · ${fmtTime(run.finished_at)}`)
        ),
        h("div", { class: "small muted" }, "Positive（可编辑）"),
        posTa,
        h("div", { class: "small muted", style: { marginTop: "6px" } }, "Negative（可选）"),
        negTa,
        h("div", { class: "small muted", style: { marginTop: "6px" } }, "说明 / Note"),
        noteIn,
        h(
          "div",
          { class: "row", style: { marginTop: "8px" } },
          h("button", { class: "primary", onClick: () => adoptNewPrompt(run) }, "存为新提示词"),
          h("button", { onClick: () => adoptExistingVersion(run) }, "追加为某提示词的新版本"),
          h("button", { onClick: () => startRun("") }, "再反推一次")
        ),
        run.description ? h("div", { class: "small muted", style: { marginTop: "6px" } }, "客观描述：" + run.description) : null,
        run.parsed_tags && run.parsed_tags.length ? h("div", { class: "chips", style: { marginTop: "4px" } }, run.parsed_tags.map((t) => h("span", { class: "chip" }, t))) : null,
        run.raw_output ? h("details", { style: { marginTop: "6px" } }, h("summary", {}, "原始输出"), h("pre", { class: "mono", style: { maxHeight: "180px", overflow: "auto" } }, run.raw_output)) : null,
        run.created_prompt_id ? h("div", { class: "ok-text small", style: { marginTop: "6px" } }, `已采纳 → 提示词 #${run.created_prompt_id} · 版本 #${run.created_version_id}`) : null
      )
    );
  }

  function adoptBodyBase(run) {
    return {
      positive: draft.positive,
      negative: draft.negative,
      note: draft.note,
      set_head: true,
    };
  }

  function adoptNewPrompt(run) {
    const titleIn = h("input", { placeholder: "新提示词标题（必填）", style: { width: "100%" } });
    const tagsIn = h("input", { placeholder: "标签，逗号分隔，如：反推, 场景", style: { width: "100%" } });
    const errBox = h("div", { class: "error-text small" });
    openModal(
      "存为新提示词（v1）",
      h("div", { class: "form-grid" }, h("label", {}, "标题"), titleIn, h("label", {}, "标签"), tagsIn, h("div", { class: "full" }, errBox)),
      [
        { label: "取消" },
        {
          label: "保存",
          primary: true,
          onClick: async () => {
            try {
              const res = await api("POST", `/api/img2prompt/${run.run_id || run.id}/adopt`, {
                target: "new",
                title: titleIn.value,
                tags: tagsIn.value.split(",").map((s) => s.trim()).filter(Boolean),
                ...adoptBodyBase(run),
              });
              toast("已存为新提示词 v1");
              state.run = await api("GET", `/api/img2prompt/${run.run_id || run.id}`);
              renderResult();
              await loadHistory();
              return true;
            } catch (e) {
              errBox.textContent = fmtErr(e);
              return false;
            }
          },
        },
      ]
    );
  }

  async function adoptExistingVersion(run) {
    let prompts;
    try {
      prompts = await api("GET", "/api/prompts?limit=200");
    } catch (e) {
      toast(fmtErr(e), "error");
      return;
    }
    if (!prompts.length) {
      toast("还没有可追加的提示词，请先「存为新提示词」", "error");
      return;
    }
    const promptSel = h(
      "select",
      {},
      prompts.map((p) => h("option", { value: p.id }, `#${p.id} ${p.title}`))
    );
    const parentSel = h("select", {});
    async function loadVersions() {
      clear(parentSel);
      try {
        const d = await api("GET", `/api/prompts/${promptSel.value}`);
        for (const v of d.versions) {
          parentSel.appendChild(h("option", { value: v.id }, `v${v.version_no}${v.id === d.prompt.head_version_id ? "（当前 head）" : ""} · ${v.note || ""}`));
        }
        if (d.prompt.head_version_id) parentSel.value = String(d.prompt.head_version_id);
      } catch (_e) {
        /* ignore */
      }
    }
    promptSel.addEventListener("change", loadVersions);
    await loadVersions();
    const errBox = h("div", { class: "error-text small" });
    openModal(
      "追加为某提示词的新版本",
      h(
        "div",
        { class: "form-grid" },
        h("label", {}, "目标提示词"),
        promptSel,
        h("label", {}, "父版本（默认 head）"),
        parentSel,
        h("div", { class: "full small muted" }, "将在目标提示词上新建不可变版本（source=img2prompt，source_ref_id=run id），旧版本不变。"),
        h("div", { class: "full" }, errBox)
      ),
      [
        { label: "取消" },
        {
          label: "追加",
          primary: true,
          onClick: async () => {
            try {
              const res = await api("POST", `/api/img2prompt/${run.run_id || run.id}/adopt`, {
                target: "existing",
                prompt_id: Number(promptSel.value),
                parent_version_id: parentSel.value ? Number(parentSel.value) : null,
                ...adoptBodyBase(run),
              });
              toast(`已追加为提示词 #${res.prompt_id} 的新版本 v${res.version?.version_no ?? "?"}`);
              state.run = await api("GET", `/api/img2prompt/${run.run_id || run.id}`);
              renderResult();
              await loadHistory();
              return true;
            } catch (e) {
              errBox.textContent = fmtErr(e);
              return false;
            }
          },
        },
      ]
    );
  }

  async function loadHistory() {
    let items;
    try {
      items = await api("GET", "/api/img2prompt/history?limit=20");
    } catch (e) {
      clear(historyBox).appendChild(h("div", { class: "panel error-text" }, fmtErr(e)));
      return;
    }
    clear(historyBox).appendChild(
      h(
        "div",
        { class: "panel" },
        h("h2", {}, "反推历史（最近 20 次）"),
        items.length ? null : h("div", { class: "small muted" }, "暂无记录"),
        h(
          "div",
          { class: "grid-cards" },
          items.map((r) =>
            h(
              "div",
              {
                class: "card",
                onClick: async () => {
                  state.run = r;
                  draft = { positive: r.parsed_positive || "", negative: r.parsed_negative || "", note: r.description || "" };
                  renderResult();
                },
              },
              h("img", { src: r.upload_url, alt: "缩略图", style: { width: "100%", height: "100px", objectFit: "cover", borderRadius: "6px" } }),
              h("div", { class: "small", style: { marginTop: "4px" } }, `#${r.run_id} · ${STYLE_LABELS[r.style] || r.style} · ${r.status}`),
              h("div", { class: "small muted" }, `${fmtTime(r.created_at)}${r.adopted ? " · 已采纳" : ""}`),
              h("div", { class: "small muted" }, (r.parsed_positive || r.error || "").slice(0, 60))
            )
          )
        )
      )
    );
  }

  renderConsent();
  renderUploadBox();
  renderResult();
  await loadHistory();
}
