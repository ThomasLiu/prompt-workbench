// 提示词库列表 + 提示词详情工作区（编辑/版本树/diff/对话改写/生成面板/结果区）。
import { api, fmtErr, uuid } from "../api.js";
import {
  h,
  clear,
  fmtTime,
  fmtCost,
  fmtYuan,
  toast,
  openModal,
  openLightbox,
  renderDiffOps,
  quotaBlockForEstimate,
  quotaExceededInfo,
  quotaBlockFromError,
  inlineQuotaAlert,
  STATUS_LABELS,
  SOURCE_LABELS,
  statusBadge,
} from "../ui.js";

function debounce(fn, ms = 250) {
  let t = null;
  return (...args) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...args), ms);
  };
}

function navigate(hash) {
  window.location.hash = hash;
}

function copyText(text) {
  if (!text) return;
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(() => toast("已复制")).catch(() => fallbackCopy(text));
  } else fallbackCopy(text);
}
function fallbackCopy(text) {
  const ta = h("textarea", { value: text });
  document.body.appendChild(ta);
  ta.select();
  try {
    document.execCommand("copy");
    toast("已复制");
  } catch (_e) {
    toast("复制失败", "error");
  }
  document.body.removeChild(ta);
}

// ============================================================ 提示词库（列表页）
export async function renderPromptList(root, ctx) {
  const listBox = h("div", { class: "grid-cards" });
  const searchInput = h("input", { type: "search", placeholder: "搜索标题 / 描述 / 标签 / 正文", style: { minWidth: "240px" } });
  const tagInput = h("input", { placeholder: "标签筛选" });
  let includeArchived = false;
  let query = "";
  let tag = "";

  async function reload() {
    const params = new URLSearchParams();
    if (query) params.set("query", query);
    if (tag) params.set("tag", tag);
    if (includeArchived) params.set("include_archived", "true");
    params.set("limit", "100");
    let items = [];
    try {
      items = await api("GET", "/api/prompts?" + params.toString());
    } catch (e) {
      toast(fmtErr(e), "error");
      return;
    }
    clear(listBox);
    if (!items.length) {
      listBox.appendChild(h("div", { class: "muted" }, "暂无提示词，点「新建提示词」或去「反推提示词」开始。"));
      return;
    }
    for (const p of items) listBox.appendChild(promptCard(p));
  }

  function promptCard(p) {
    return h(
      "div",
      { class: "card", onClick: () => navigate(`#/prompt/${p.id}`) },
      h(
        "div",
        { class: "row-between" },
        h("div", { class: "title" }, p.title),
        p.archived ? h("span", { class: "badge warn" }, "已归档") : null
      ),
      h(
        "div",
        { class: "small muted" },
        p.head_version ? `当前 v${p.head_version.version_no} · ${p.versions_count} 个版本 · ${fmtTime(p.updated_at)}` : "尚无版本"
      ),
      p.tags && p.tags.length ? h("div", { class: "chips", style: { margin: "4px 0" } }, p.tags.map((t) => h("span", { class: "chip" }, t))) : null,
      h("div", { class: "small", style: { margin: "4px 0" } }, p.head_version?.positive_preview || "（空正文）"),
      p.latest_thumbs && p.latest_thumbs.length
        ? h("div", { class: "thumb-strip" }, p.latest_thumbs.map((u) => h("img", { src: u, alt: "缩略图", loading: "lazy" })))
        : null,
      p.last_generation_status
        ? h("div", { class: "small muted", style: { marginTop: "4px" } }, "最近生成：", statusBadge(p.last_generation_status))
        : null
    );
  }

  function openCreate() {
    const title = h("input", { placeholder: "标题（必填）", style: { width: "100%" } });
    const tags = h("input", { placeholder: "标签，逗号分隔", style: { width: "100%" } });
    const desc = h("input", { placeholder: "描述", style: { width: "100%" } });
    const positive = h("textarea", { rows: 4, placeholder: "Positive 提示词" });
    const negative = h("textarea", { rows: 2, placeholder: "Negative（可选）" });
    const note = h("input", { placeholder: "版本备注 note", style: { width: "100%" } });
    const errBox = h("div", { class: "error-text small" });
    const body = h(
      "div",
      { class: "form-grid" },
      h("label", {}, "标题"), title,
      h("label", {}, "标签"), tags,
      h("label", {}, "描述"), desc,
      h("label", {}, "Positive"), positive,
      h("label", {}, "Negative"), negative,
      h("label", {}, "Note"), note,
      h("div", { class: "full" }, errBox)
    );
    openModal("新建提示词", body, [
      { label: "取消" },
      {
        label: "创建（v1）",
        primary: true,
        onClick: async () => {
          try {
            const res = await api("POST", "/api/prompts", {
              title: title.value,
              tags: tags.value.split(",").map((s) => s.trim()).filter(Boolean),
              description: desc.value,
              positive: positive.value,
              negative: negative.value,
              note: note.value,
            });
            toast("已创建 v1");
            navigate(`#/prompt/${res.prompt.id}`);
            return true;
          } catch (e) {
            errBox.textContent = fmtErr(e);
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
      h(
        "div",
        { class: "row" },
        searchInput,
        tagInput,
        h("label", { class: "small muted" }, h("input", { type: "checkbox", onChange: (e) => { includeArchived = e.target.checked; reload(); } }), " 含已归档")
      ),
      h(
        "div",
        { class: "row" },
        h("button", { class: "primary", onClick: openCreate }, "新建提示词"),
        h("button", { onClick: () => navigate("#/img2prompt") }, "反推新建")
      )
    )
  );
  searchInput.addEventListener("input", debounce(() => { query = searchInput.value.trim(); reload(); }));
  tagInput.addEventListener("input", debounce(() => { tag = tagInput.value.trim(); reload(); }));

  clear(root).appendChild(top);
  root.appendChild(listBox);
  await reload();
}

// ============================================================ 提示词详情工作区
export async function renderPromptDetail(root, promptId, ctx) {
  const wrap = h("div");
  clear(root).appendChild(wrap);

  let detail;
  let models;
  let capsResp;
  try {
    [detail, models, capsResp] = await Promise.all([
      api("GET", `/api/prompts/${promptId}`),
      api("GET", "/api/models"),
      api("GET", "/api/capabilities"),
      ctx.refreshQuota ? ctx.refreshQuota() : Promise.resolve(null),
    ]);
  } catch (e) {
    clear(wrap).appendChild(h("div", { class: "panel error-text" }, fmtErr(e)));
    return;
  }
  models = (models || []).filter((m) => {
    if (!m.enabled) return false;
    const modes = (m.capabilities && m.capabilities.modes) || [];
    return m.backend_kind !== "openai_compat" && m.backend_kind !== "anthropic_proxy" && (modes.includes("t2i") || modes.includes("edit"));
  });
  const capList = (capsResp && capsResp.capabilities) || [];
  const chatCap = capList.find((c) => c.capability === "chat_rewrite") || null;
  const t2iCap = capList.find((c) => c.capability === "t2i") || null;
  const preferredModelKey = t2iCap && t2iCap.effective_model_key ? t2iCap.effective_model_key : null;

  const state = {
    detail,
    models,
    chatCap,
    quota: ctx.getQuota ? ctx.getQuota() : null,
    chatDraft: "",
    chatError: null,
    chatQuotaBlock: null,
    genQuotaBlock: null,
    viewedVersionId: detail.prompt.head_version_id,
    viewedVersion: null,
    editing: true,
    editor: { positive: "", negative: "", note: "" },
    diffFrom: null,
    diffTo: null,
    diffMode: "inline",
    diffData: null,
    threads: detail.threads || [],
    activeThreadId: null,
    messages: [],
    chatBaseVersionId: detail.prompt.head_version_id,
    chatSending: false,
    chatContinueCandidate: null,
    selectedModelKey:
      (models.find((m) => m.key === preferredModelKey) || models.find((m) => m.is_default) || models[0] || {}).key || "",
    paramForm: null,
    refUploadIds: [],
    estimate: null,
    estimateError: null,
    estimateBusy: false,
    generations: detail.recent_generations || [],
    pollTimer: null,
    unmounted: false,
  };

  const headerBox = h("div");
  const editorBox = h("div", { class: "panel" });
  const treeBox = h("div", { class: "panel" });
  const diffBox = h("div", { class: "panel" });
  const chatHeadBox = h("div");
  const chatMsgBox = h("div");
  const chatInputBox = h("div");
  const genPanelBox = h("div", { class: "panel" });
  const resultsBox = h("div");

  wrap.appendChild(headerBox);
  wrap.appendChild(
    h(
      "div",
      { class: "workspace3" },
      h("div", {}, editorBox, treeBox, diffBox),
      h("div", { class: "panel" }, h("h2", {}, "对话改写"), chatHeadBox, chatMsgBox, chatInputBox),
      h("div", {}, genPanelBox, resultsBox)
    )
  );

  ctx.setCleanup(() => {
    state.unmounted = true;
    if (state.pollTimer) clearTimeout(state.pollTimer);
  });

  // ---------- 通用刷新 ----------
  async function reloadDetail() {
    const [d, gens] = await Promise.all([
      api("GET", `/api/prompts/${promptId}`),
      api("GET", `/api/generations?prompt_id=${promptId}&limit=10`),
    ]);
    state.detail = d;
    state.threads = d.threads || [];
    state.generations = gens;
    if (state.viewedVersionId && !state.detail.versions.some((v) => v.id === state.viewedVersionId)) {
      state.viewedVersionId = state.detail.prompt.head_version_id;
    }
    renderHeader();
    renderTree();
    renderChatThreads();
    renderResults();
  }

  function headVersionNo() {
    const hv = state.detail.versions.find((v) => v.id === state.detail.prompt.head_version_id);
    return hv ? hv.version_no : "?";
  }
  function versionNo(vid) {
    const v = state.detail.versions.find((x) => x.id === vid);
    return v ? v.version_no : "?";
  }

  // ---------- 顶区 ----------
  function renderHeader() {
    const p = state.detail.prompt;
    const titleInput = h("input", { value: p.title, style: { minWidth: "240px", fontWeight: 600 } });
    const tagsInput = h("input", { value: (p.tags || []).join(", "), placeholder: "标签，逗号分隔" });
    const descInput = h("input", { value: p.description || "", placeholder: "描述" });
    clear(headerBox).appendChild(
      h(
        "div",
        { class: "panel" },
        h(
          "div",
          { class: "row-between" },
          h(
            "div",
            { class: "row" },
            h("button", { onClick: () => navigate("#/prompts") }, "← 提示词库"),
            titleInput,
            h(
              "button",
              {
                onClick: async () => {
                  try {
                    await api("PATCH", `/api/prompts/${promptId}`, {
                      title: titleInput.value,
                      description: descInput.value,
                      tags: tagsInput.value.split(",").map((s) => s.trim()).filter(Boolean),
                    });
                    toast("已保存");
                    await reloadDetail();
                  } catch (e) {
                    toast(fmtErr(e), "error");
                  }
                },
              },
              "保存信息"
            ),
            h(
              "button",
              {
                onClick: async () => {
                  try {
                    await api("PATCH", `/api/prompts/${promptId}`, { archived: !p.archived });
                    toast(p.archived ? "已取消归档" : "已归档");
                    await reloadDetail();
                  } catch (e) {
                    toast(fmtErr(e), "error");
                  }
                },
              },
              p.archived ? "取消归档" : "归档"
            )
          ),
          h("div", { class: "small muted" }, `当前 head：v${headVersionNo()} · 共 ${state.detail.versions.length} 个版本`)
        ),
        h("div", { class: "row", style: { marginTop: "6px" } }, tagsInput, descInput)
      )
    );
  }

  // ---------- 编辑器 ----------
  function renderEditor() {
    const v = state.viewedVersion;
    const isHead = v && v.id === state.detail.prompt.head_version_id;
    const maxNo = Math.max(0, ...state.detail.versions.map((x) => x.version_no));
    const readonly = !state.editing;
    const selectedModel = state.models.find((m) => m.key === state.selectedModelKey);
    const posTa = h("textarea", {
      rows: 7,
      value: state.editor.positive,
      readOnly: readonly,
      disabled: readonly,
      onInput: (e) => { state.editor.positive = e.target.value; },
    });
    const negTa = h("textarea", {
      rows: 2,
      value: state.editor.negative,
      readOnly: readonly,
      disabled: readonly,
      onInput: (e) => { state.editor.negative = e.target.value; },
    });
    const noteIn = h("input", {
      value: state.editor.note,
      readOnly: readonly,
      disabled: readonly,
      style: { width: "100%" },
      onInput: (e) => { state.editor.note = e.target.value; },
    });
    const charCount = h("span", { class: "small muted" }, `${(state.editor.positive || "").length} 字`);
    posTa.addEventListener("input", () => { charCount.textContent = `${posTa.value.length} 字`; });

    const actions = h("div", { class: "row", style: { marginTop: "8px" } });
    if (v) {
      actions.appendChild(h("span", { class: "small muted" }, `查看：v${v.version_no}（${SOURCE_LABELS[v.source] || v.source}）${isHead ? " · head" : ""}`));
      if (readonly) {
        actions.appendChild(h("button", { class: "primary", onClick: () => { state.editing = true; renderEditor(); } }, "基于此版本编辑"));
      } else {
        actions.appendChild(
          h(
            "button",
            {
              class: "primary",
              onClick: async () => {
                await saveVersion(v, maxNo);
              },
            },
            `保存为新版本 v${maxNo + 1}`
          )
        );
        actions.appendChild(
          h(
            "button",
            {
              onClick: () => {
                state.editor = { positive: v.positive || "", negative: v.negative || "", note: v.note || "" };
                state.editing = isHead;
                renderEditor();
              },
            },
            "放弃修改"
          )
        );
      }
    }
    clear(editorBox).appendChild(
      h(
        "div",
        {},
        h("h2", {}, "编辑区"),
        h("div", { class: "small muted", style: { marginBottom: "2px" } }, "Positive"),
        posTa,
        h("div", { class: "row-between" }, charCount),
        h("div", { class: "small muted", style: { marginTop: "6px" } }, "Negative"),
        negTa,
        selectedModel && selectedModel.capabilities && !selectedModel.capabilities.supports_negative
          ? h("div", { class: "small muted" }, "当前所选模型不接收 negative（不会发送；版本里照常保存）")
          : null,
        h("div", { class: "small muted", style: { marginTop: "6px" } }, "说明 / Note"),
        noteIn,
        actions
      )
    );
  }

  async function saveVersion(baseVersion, maxNo) {
    const isHead = baseVersion.id === state.detail.prompt.head_version_id;
    if (!isHead) {
      if (!window.confirm(`将基于 v${baseVersion.version_no} 创建分支 v${maxNo + 1} 并把 head 指向它？`)) return;
    }
    const payload = {
      positive: state.editor.positive,
      negative: state.editor.negative,
      note: state.editor.note,
      parent_version_id: baseVersion.id,
      source: "manual",
      set_head: true,
    };
    try {
      const res = await api("POST", `/api/prompts/${promptId}/versions`, payload);
      toast(`已保存 v${res.version.version_no}`);
      await reloadDetail();
      await selectVersion(res.version.id, true);
    } catch (e) {
      if (e.code === "duplicate_version") {
        const exNo = e.details?.existing_version_no;
        if (window.confirm(`内容与已有版本 v${exNo} 相同，仍要保存吗？`)) {
          try {
            payload.allow_duplicate = true;
            const res = await api("POST", `/api/prompts/${promptId}/versions`, payload);
            toast(`已保存 v${res.version.version_no}`);
            await reloadDetail();
            await selectVersion(res.version.id, true);
            return;
          } catch (e2) {
            toast(fmtErr(e2), "error");
            return;
          }
        }
      } else toast(fmtErr(e), "error");
    }
  }

  async function selectVersion(vid, edit = null) {
    try {
      const v = await api("GET", `/api/prompts/${promptId}/versions/${vid}`);
      state.viewedVersionId = vid;
      state.viewedVersion = v;
      state.editor = { positive: v.positive || "", negative: v.negative || "", note: v.note || "" };
      const isHead = vid === state.detail.prompt.head_version_id;
      state.editing = edit === null ? isHead : !!edit;
      if (!state.diffFrom) state.diffFrom = vid;
      if (!state.diffTo && state.detail.versions.length > 1) {
        const prev = [...state.detail.versions].reverse().find((x) => x.id !== vid);
        state.diffTo = prev ? prev.id : vid;
      }
      renderEditor();
      renderTree();
      renderDiffControls();
      renderGenForm();
    } catch (e) {
      toast(fmtErr(e), "error");
    }
  }

  // ---------- 版本历史树 ----------
  function renderTree() {
    const p = state.detail.prompt;
    const versions = state.detail.versions;
    const byParent = new Map();
    for (const v of versions) {
      const k = v.parent_version_id ?? "root";
      if (!byParent.has(k)) byParent.set(k, []);
      byParent.get(k).push(v);
    }
    const rows = [];
    function walk(parentId, depth) {
      const kids = (byParent.get(parentId) || []).sort((a, b) => a.version_no - b.version_no);
      for (const v of kids) {
        const isHead = v.id === p.head_version_id;
        rows.push(
          h(
            "li",
            { style: { paddingLeft: depth * 14 + 6 + "px" } },
            h("span", { class: "head-star" }, isHead ? "★" : "·"),
            h("strong", {}, `v${v.version_no}`),
            h("span", { class: "muted" }, SOURCE_LABELS[v.source] || v.source),
            h("span", { class: "muted" }, fmtTime(v.created_at)),
            v.parent_version_id ? h("span", { class: "muted" }, `基于 v${versionNo(v.parent_version_id)}`) : null,
            v.note ? h("span", { class: "muted" }, "· " + v.note) : null,
            v.id === state.viewedVersionId ? h("span", { class: "badge" }, "查看中") : null,
            h(
              "span",
              { class: "row", style: { marginLeft: "auto", gap: "4px" } },
              h("button", { onClick: () => selectVersion(v.id) }, "查看"),
              h("button", { onClick: () => startDiff(v.id) }, "diff"),
              !isHead
                ? h(
                    "button",
                    {
                      onClick: async () => {
                        if (!window.confirm(`将 head 设为 v${v.version_no}？（不删除任何版本）`)) return;
                        try {
                          await api("POST", `/api/prompts/${promptId}/versions/${v.id}/rollback`);
                          toast(`head 已设为 v${v.version_no}`);
                          await reloadDetail();
                          await selectVersion(v.id);
                        } catch (e) {
                          toast(fmtErr(e), "error");
                        }
                      },
                    },
                    "设为 head"
                  )
                : null,
              h(
                "button",
                {
                  onClick: async () => {
                    if (!window.confirm(`基于 v${v.version_no} 复制内容新建一个版本（source=rollback_copy）？`)) return;
                    try {
                      const res = await api("POST", `/api/prompts/${promptId}/versions/${v.id}/branch`, { set_head: true });
                      toast(`已创建分支 v${res.version.version_no}`);
                      await reloadDetail();
                      await selectVersion(res.version.id, true);
                    } catch (e) {
                      toast(fmtErr(e), "error");
                    }
                  },
                },
                "基于此新建"
              )
            )
          )
        );
        walk(v.id, depth + 1);
      }
    }
    walk("root", 0);
    clear(treeBox).appendChild(h("h2", {}, "版本历史"));
    if (!rows.length) treeBox.appendChild(h("div", { class: "small muted" }, "暂无版本"));
    else treeBox.appendChild(h("ul", { class: "tree" }, rows));
  }

  // ---------- Diff ----------
  function startDiff(vid) {
    const cur = state.viewedVersionId;
    if (vid === cur) {
      state.diffTo = vid;
      if (!state.diffFrom || state.diffFrom === vid) {
        const other = state.detail.versions.find((x) => x.id !== vid);
        state.diffFrom = other ? other.id : vid;
      }
    } else {
      state.diffFrom = cur;
      state.diffTo = vid;
    }
    renderDiffControls();
    loadDiff();
  }

  async function loadDiff() {
    if (!state.diffFrom || !state.diffTo) return;
    try {
      state.diffData = await api("GET", `/api/prompts/${promptId}/diff?from=${state.diffFrom}&to=${state.diffTo}`);
      renderDiffControls();
    } catch (e) {
      toast(fmtErr(e), "error");
    }
  }

  function renderDiffControls() {
    const versions = state.detail.versions;
    if (!state.diffFrom) state.diffFrom = state.viewedVersionId;
    if (!state.diffTo) state.diffTo = state.viewedVersionId;
    const fromSel = h(
      "select",
      { onChange: (e) => { state.diffFrom = Number(e.target.value); loadDiff(); } },
      versions.map((v) => h("option", { value: v.id, selected: v.id === state.diffFrom }, `v${v.version_no}`))
    );
    fromSel.value = String(state.diffFrom);
    const toSel = h(
      "select",
      { onChange: (e) => { state.diffTo = Number(e.target.value); loadDiff(); } },
      versions.map((v) => h("option", { value: v.id, selected: v.id === state.diffTo }, `v${v.version_no}`))
    );
    toSel.value = String(state.diffTo);
    const body = h("div");
    if (state.diffData) {
      body.appendChild(
        state.diffData.identical
          ? h("div", { class: "small muted" }, "两个版本内容完全相同")
          : renderDiffOps(state.diffData.fields, state.diffMode)
      );
    }
    clear(diffBox).appendChild(
      h(
        "div",
        {},
        h("h2", {}, "版本对比（diff）"),
        h(
          "div",
          { class: "row", style: { marginBottom: "6px" } },
          h("span", { class: "small muted" }, "从"),
          fromSel,
          h("span", { class: "small muted" }, "到"),
          toSel,
          h("button", { onClick: () => { state.diffMode = "inline"; loadDiff(); } }, state.diffMode === "inline" ? "● 内联" : "内联"),
          h("button", { onClick: () => { state.diffMode = "split"; loadDiff(); } }, state.diffMode === "split" ? "● 并排" : "并排")
        ),
        body
      )
    );
  }

  // ---------- 对话改写 ----------
  function renderChatThreads() {
    const threads = state.threads;
    if (state.activeThreadId && !threads.some((t) => t.id === state.activeThreadId)) {
      state.activeThreadId = null;
      state.messages = [];
    }
    if (!state.activeThreadId && threads.length) state.activeThreadId = threads[0].id;
    const sel = h(
      "select",
      {
        onChange: async (e) => {
          state.activeThreadId = Number(e.target.value);
          await loadMessages();
        },
      },
      threads.map((t) => h("option", { value: t.id, selected: t.id === state.activeThreadId }, `${t.title}（${t.message_count} 条 · ${fmtTime(t.updated_at)}）`))
    );
    if (state.activeThreadId) sel.value = String(state.activeThreadId);
    const newBtn = h(
      "button",
      {
        onClick: async () => {
          try {
            const t = await api("POST", `/api/prompts/${promptId}/threads`, { base_version_id: state.viewedVersionId || state.detail.prompt.head_version_id });
            toast("已新建对话");
            state.activeThreadId = t.id;
            await reloadDetail();
            await loadMessages();
          } catch (e) {
            toast(fmtErr(e), "error");
          }
        },
      },
      "新对话"
    );
    const delBtn = h(
      "button",
      {
        disabled: !state.activeThreadId,
        onClick: async () => {
          if (!state.activeThreadId || !window.confirm("删除该对话线程？（已采纳的版本不受影响）")) return;
          try {
            await api("DELETE", `/api/threads/${state.activeThreadId}`);
            state.activeThreadId = null;
            state.messages = [];
            toast("已删除线程");
            await reloadDetail();
            await loadMessages();
          } catch (e) {
            toast(fmtErr(e), "error");
          }
        },
      },
      "删除线程"
    );
    clear(chatHeadBox).appendChild(h("div", { class: "row", style: { marginBottom: "8px" } }, sel, newBtn, delBtn));
  }

  async function loadMessages() {
    if (!state.activeThreadId) {
      state.messages = [];
      renderChatBody();
      return;
    }
    try {
      state.messages = await api("GET", `/api/threads/${state.activeThreadId}/messages`);
    } catch (e) {
      state.messages = [];
      toast(fmtErr(e), "error");
    }
    renderChatBody();
  }

  function chatModelReady() {
    const c = state.chatCap;
    if (!c) return false;
    return !!c.effective_model_key && !c.secret_warning && !["disabled", "missing", "incompatible"].includes(c.status);
  }

  async function refreshChatCapability() {
    try {
      const resp = await api("GET", "/api/capabilities");
      const list = (resp && resp.capabilities) || [];
      state.chatCap = list.find((c) => c.capability === "chat_rewrite") || null;
    } catch (_e) {
      /* ignore */
    }
  }

  function renderChatBody() {
    const versionOpts = state.detail.versions.map((v) => h("option", { value: v.id }, `v${v.version_no}`));
    const baseSel = h("select", { onChange: (e) => { state.chatBaseVersionId = Number(e.target.value); } }, versionOpts);
    if (state.chatBaseVersionId) baseSel.value = String(state.chatBaseVersionId);
    const ctxRow = h("div", { class: "row small muted", style: { marginBottom: "6px" } }, "上下文版本：", baseSel);

    const msgBox = h("div");
    if (!state.activeThreadId) msgBox.appendChild(h("div", { class: "small muted" }, "还没有对话，点「新对话」开始。"));
    for (const m of state.messages) msgBox.appendChild(chatMsgEl(m));

    const liveQuota = (ctx.getQuota && ctx.getQuota()) || state.quota || null;
    state.quota = liveQuota;
    const quotaInfo = quotaExceededInfo(liveQuota) || (liveQuota ? null : state.chatQuotaBlock);
    const modelReady = chatModelReady();
    const alerts = h("div");
    if (!modelReady) {
      const cap = state.chatCap;
      const msg = cap
        ? cap.warning || cap.secret_warning || "还没有可用的『对话改写』模型，请先到 系统配置 → 能力指派 选择模型。"
        : "还没有可用的『对话改写』模型，请先到 系统配置 → 能力指派 选择模型。";
      const extra = cap && cap.secret_warning && cap.warning ? cap.secret_warning : null;
      alerts.appendChild(
        h(
          "div",
          { class: "inline-alert" },
          h("div", {}, msg),
          extra ? h("div", { class: "small" }, extra) : null,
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
    if (state.chatError) alerts.appendChild(h("div", { class: "inline-alert" }, state.chatError));

    const input = h("textarea", {
      rows: 2,
      placeholder: "输入改写指令，如：把背景改成老城区巷子，保留猫和围巾",
      value: state.chatDraft,
      onInput: (e) => { state.chatDraft = e.target.value; },
    });
    const sendDisabled = state.chatSending || !state.activeThreadId || !modelReady || !!quotaInfo;
    const sendBtn = h(
      "button",
      {
        class: "primary",
        disabled: sendDisabled,
        onClick: async () => sendChat(input, sendBtn),
      },
      "发送"
    );
    const sendReason = !modelReady
      ? "当前没有可用的对话改写模型"
      : quotaInfo
        ? "额度已用完，新操作会被拦下"
        : "";
    const chips = ["更具体", "更简洁", "改成中文自然语言", "改成英文 tag", "补充光线/构图", "保持主体不变，只改背景"].map((c) =>
      h("button", { class: "small", onClick: () => { state.chatDraft = c; input.value = c; input.focus(); } }, c)
    );
    const contNote = h("div", { class: "small warn-text" }, state.chatContinueCandidate ? "下一条指令将基于上一候选继续（点发送后清除）" : "");
    clear(chatInputBox).appendChild(
      h(
        "div",
        { style: { marginTop: "8px" } },
        alerts,
        h("div", { class: "row", style: { marginBottom: "6px" } }, chips),
        input,
        h("div", { class: "row", style: { marginTop: "6px" } }, sendBtn, sendReason ? h("span", { class: "small warn-text" }, sendReason) : null, contNote)
      )
    );
    clear(chatMsgBox);
    chatMsgBox.appendChild(ctxRow);
    chatMsgBox.appendChild(msgBox);
  }

  function chatMsgEl(m) {
    if (m.role === "user") {
      return h("div", { class: "msg user" }, h("div", {}, m.content), h("div", { class: "meta" }, fmtTime(m.created_at)));
    }
    const wrap = h("div", { class: "msg assistant" });
    if (m.error) {
      wrap.appendChild(h("div", { class: "error-text" }, `模型未按要求返回（${m.error}），可重试`));
      if (m.content) wrap.appendChild(h("pre", { class: "mono", style: { maxHeight: "160px", overflow: "auto" } }, m.content));
    } else {
      wrap.appendChild(h("div", {}, m.reply || "（无说明）"));
      const s = m.suggested || {};
      if (s.positive !== null && s.positive !== undefined) {
        const det = h(
          "details",
          { open: true, style: { marginTop: "6px" } },
          h("summary", {}, "候选改写（与 base 的差异）"),
          h("div", { class: "small muted" }, "Positive"),
          h("div", { class: "mono" }, s.positive),
          s.negative ? h("div", {}, h("div", { class: "small muted", style: { marginTop: "4px" } }, "Negative"), h("div", { class: "mono" }, s.negative)) : null,
          s.note ? h("div", { class: "small muted", style: { marginTop: "4px" } }, "Note: " + s.note) : null,
          m.diff_vs_base ? renderDiffOps(m.diff_vs_base.fields, "inline") : null
        );
        wrap.appendChild(det);
      }
      if (m.adopted_version_id) {
        wrap.appendChild(h("div", { style: { marginTop: "6px" } }, h("span", { class: "badge ok" }, `已存为 v${m.adopted_version_no ?? "?"}`)));
      }
      const actions = h("div", { class: "row", style: { marginTop: "6px" } });
      if (s.positive !== null && s.positive !== undefined && !m.adopted_version_id) {
        actions.appendChild(h("button", { class: "primary", onClick: () => adoptChatMessage(m) }, "存为新版本"));
        actions.appendChild(
          h(
            "button",
            {
              onClick: () => {
                state.chatContinueCandidate = s.positive;
                renderChatBody();
              },
            },
            "以候选继续对话"
          )
        );
      }
      actions.appendChild(h("button", { onClick: () => copyText(s.positive || m.reply || "") }, "复制"));
      wrap.appendChild(actions);
    }
    wrap.appendChild(
      h("div", { class: "meta" }, [m.llm_model || "", fmtTime(m.created_at), m.cost_cny ? fmtCost(m.cost_cny) : ""].filter(Boolean).join(" · "))
    );
    return wrap;
  }

  async function sendChat(input, sendBtn) {
    const raw = input.value.trim();
    if (!raw || state.chatSending) return;
    state.chatDraft = input.value;
    state.chatError = null;
    state.chatQuotaBlock = null;
    try {
      if (ctx.refreshQuota) await ctx.refreshQuota();
      state.quota = ctx.getQuota ? ctx.getQuota() : state.quota;
    } catch (_e) {
      /* ignore */
    }
    const qInfo = quotaExceededInfo(state.quota) || state.chatQuotaBlock;
    if (qInfo) {
      renderChatBody();
      return;
    }
    if (!chatModelReady()) {
      renderChatBody();
      return;
    }
    state.chatSending = true;
    sendBtn.disabled = true;
    let content = raw;
    if (state.chatContinueCandidate) {
      content = `基于上一候选继续修改：\n${state.chatContinueCandidate}\n\n指令：${raw}`;
    }
    try {
      await api("POST", `/api/threads/${state.activeThreadId}/messages`, {
        content,
        base_version_id: state.chatBaseVersionId || state.detail.prompt.head_version_id,
      });
      state.chatContinueCandidate = null;
      state.chatQuotaBlock = null;
      state.chatDraft = "";
      input.value = "";
      if (ctx.refreshQuota) await ctx.refreshQuota();
      state.quota = ctx.getQuota ? ctx.getQuota() : state.quota;
      await loadMessages();
      await reloadDetail();
    } catch (e) {
      if (e.code === "blocked_quota") {
        // 先刷新额度再渲染，避免本地缓存未超限时既不提示又无反馈；刷新失败则用服务端 details 兜底
        try {
          if (ctx.refreshQuota) await ctx.refreshQuota();
        } catch (_e) {
          /* ignore */
        }
        state.quota = ctx.getQuota ? ctx.getQuota() : state.quota;
        state.chatQuotaBlock = quotaBlockFromError(e.details);
        state.chatError = null;
        renderChatBody();
        return;
      }
      if (e.code === "model_unavailable" || e.code === "model_secret_missing" || e.code === "model_disabled") {
        await refreshChatCapability();
        state.chatError = null;
        renderChatBody();
        return;
      }
      state.chatError = fmtErr(e);
      toast(fmtErr(e), "error");
      try {
        await loadMessages();
      } catch (_e2) {
        /* ignore */
      }
      renderChatBody();
    } finally {
      state.chatSending = false;
    }
  }

  async function adoptChatMessage(m) {
    try {
      const res = await api("POST", `/api/chat/messages/${m.id}/adopt`, {});
      toast(`已存为 v${res.version.version_no}`);
      await reloadDetail();
      state.chatBaseVersionId = res.version.id;
      await selectVersion(res.version.id, false);
      await loadMessages();
    } catch (e) {
      toast(fmtErr(e), "error");
    }
  }

  // ---------- 生成面板（schema 驱动表单） ----------
  function effectiveParams(model) {
    const caps = model.capabilities || {};
    return (model.params_schema?.params || []).filter((p) => !(p.show_when?.capability && !caps[p.show_when.capability]));
  }

  function buildControl(spec, value) {
    const type = spec.type || "string";
    if (type === "size") {
      const opts = [...(spec.options || [])];
      const sel = h("select");
      for (const o of opts) sel.appendChild(h("option", { value: o }, o));
      if (spec.allow_custom !== false) sel.appendChild(h("option", { value: "__custom__" }, "自定义…"));
      const custom = h("input", { placeholder: "WxH / 比例，如 16:9", style: { marginLeft: "6px" } });
      const initial = value ?? spec.default ?? opts[0] ?? "";
      if (opts.includes(initial)) {
        sel.value = initial;
        custom.classList.add("hidden");
      } else {
        if (!opts.includes("__custom__")) sel.appendChild(h("option", { value: "__custom__" }, "自定义…"));
        sel.value = "__custom__";
        custom.value = initial;
      }
      sel.addEventListener("change", () => {
        custom.classList.toggle("hidden", sel.value !== "__custom__");
      });
      return {
        el: h("div", { class: "row" }, sel, custom),
        get: () => (sel.value === "__custom__" ? custom.value.trim() : sel.value),
      };
    }
    if (type === "integer" || type === "number") {
      const inp = h("input", { type: "number", value: value ?? "", min: spec.min ?? null, max: spec.max ?? null, style: { width: "110px" } });
      if (spec.nullable) inp.placeholder = "可空";
      return {
        el: inp,
        get: () => {
          const s = inp.value.trim();
          if (s === "") return spec.nullable ? null : spec.default ?? null;
          const n = Number(s);
          if (Number.isNaN(n)) throw new Error(`参数 ${spec.label || spec.key} 不是数字`);
          return type === "integer" ? Math.trunc(n) : n;
        },
      };
    }
    if (type === "enum") {
      const sel = h("select");
      for (const o of spec.options || []) sel.appendChild(h("option", { value: o }, String(o)));
      if (value !== undefined && value !== null) sel.value = String(value);
      else if (spec.default !== undefined) sel.value = String(spec.default);
      return { el: sel, get: () => sel.value, set: (v) => { sel.value = String(v); } };
    }
    if (type === "boolean") {
      const cb = h("input", { type: "checkbox" });
      cb.checked = !!value;
      return { el: cb, get: () => cb.checked };
    }
    if (type === "textarea" || type === "text" || type === "string") {
      const el = type === "textarea" ? h("textarea", { rows: 2, value: value ?? "" }) : h("input", { value: value ?? "", style: { width: "100%" } });
      return { el, get: () => el.value };
    }
    if (type === "json") {
      const el = h("textarea", { rows: 3, value: JSON.stringify(value ?? spec.default ?? {}, null, 2) });
      return {
        el,
        get: () => {
          try {
            return JSON.parse(el.value || "null");
          } catch (_e) {
            throw new Error(`参数 ${spec.label || spec.key} 不是合法 JSON`);
          }
        },
      };
    }
    const el = h("input", { value: value ?? "" });
    return { el, get: () => el.value };
  }

  function renderGenForm() {
    const model = state.models.find((m) => m.key === state.selectedModelKey) || state.models[0];
    if (!model) {
      clear(genPanelBox).appendChild(h("h2", {}, "生成面板"));
      genPanelBox.appendChild(
        h("div", { class: "small muted" }, "还没有可用的生图模型，请先到 系统配置 → 能力指派 选择模型。")
      );
      genPanelBox.appendChild(
        h(
          "div",
          { class: "row", style: { marginTop: "6px" } },
          h("button", { class: "small", type: "button", onClick: () => ctx.navigate("#/config?tab=abilities") }, "去系统配置 →"),
          h("button", { class: "small", type: "button", onClick: () => ctx.navigate("#/config?tab=models") }, "添加模型")
        )
      );
      return;
    }
    state.selectedModelKey = model.key;
    const caps = model.capabilities || {};
    const schema = model.params_schema || {};
    const params = effectiveParams(model);
    const byKey = new Map(params.map((p) => [p.key, p]));
    if (!byKey.has("n")) {
      byKey.set("n", { key: "n", label: "张数", type: "integer", min: 1, max: caps.max_n || 4, default: 1 });
    }
    if (!byKey.has("mode") && (caps.modes || []).length > 1) {
      byKey.set("mode", { key: "mode", label: "模式", type: "enum", options: caps.modes, default: "t2i" });
    }
    const defaults = {};
    for (const p of params) if (p.default !== undefined) defaults[p.key] = p.default;
    Object.assign(defaults, model.default_params || {});
    const controls = {};
    const groups = schema.groups && schema.groups.length
      ? schema.groups.map((g) => ({ ...g, params: (g.params || []).filter((k) => byKey.has(k)) }))
      : [{ id: "basic", label: "基础", params: [...byKey.keys()] }];
    const placed = new Set(groups.flatMap((g) => g.params));
    const leftovers = [...byKey.keys()].filter((k) => !placed.has(k));
    if (leftovers.length) groups.push({ id: "other", label: "其他", params: leftovers });

    const formBox = h("div");
    for (const g of groups) {
      if (!g.params.length) continue;
      const grid = h("div", { class: "form-grid" });
      for (const key of g.params) {
        const spec = byKey.get(key);
        const ctrl = buildControl(spec, defaults[key]);
        controls[key] = ctrl;
        grid.appendChild(h("label", {}, spec.label || key));
        grid.appendChild(ctrl.el);
        if (spec.help) grid.appendChild(h("div", { class: "small muted", style: { gridColumn: "2" } }, spec.help));
      }
      if (g.collapsed) {
        formBox.appendChild(h("details", { style: { marginTop: "6px" } }, h("summary", {}, g.label || "高级参数"), grid));
      } else {
        formBox.appendChild(h("div", { style: { marginTop: "6px" } }, h("div", { class: "small muted" }, g.label || ""), grid));
      }
    }

    // 参考图（edit）
    const refBox = h("div");
    if (caps.supports_refs) {
      const fileInput = h("input", { type: "file", accept: "image/png,image/jpeg,image/webp", multiple: true });
      fileInput.addEventListener("change", async () => {
        for (const f of Array.from(fileInput.files || [])) {
          try {
            const fd = new FormData();
            fd.append("file", f);
            fd.append("purpose", "edit_ref");
            const up = await api("POST", "/api/uploads", fd);
            if (!state.refUploadIds.includes(up.upload_id)) state.refUploadIds.push(up.upload_id);
            toast(`已上传参考图（sha ${up.sha256.slice(0, 8)}）`);
          } catch (e) {
            toast(fmtErr(e), "error");
          }
        }
        fileInput.value = "";
        renderRefChips();
      });
      refBox.appendChild(h("div", { class: "small muted", style: { marginTop: "8px" } }, "参考图（edit 模式需要，最多 " + (caps.max_refs || 0) + " 张）"));
      refBox.appendChild(fileInput);
      refBox.appendChild(h("div", { class: "row", style: { marginTop: "4px" } }));
    }
    function renderRefChips() {
      const holder = refBox.querySelector(".row");
      if (!holder) return;
      clear(holder);
      for (const id of state.refUploadIds) {
        holder.appendChild(
          h("span", { class: "chip" }, `#${id} `, h("button", { class: "small", onClick: () => { state.refUploadIds = state.refUploadIds.filter((x) => x !== id); renderRefChips(); } }, "×"))
        );
      }
    }
    renderRefChips();

    // 原始 JSON 透传
    let rawTextarea = null;
    if (schema.raw_passthrough && schema.raw_passthrough.enabled && ["http_json", "comfyui"].includes(model.backend_kind)) {
      rawTextarea = h("textarea", { rows: 3, placeholder: '{"key": "value"}  （合并到请求体 passthrough_path）' });
      formBox.appendChild(
        h("div", { style: { marginTop: "8px" } }, h("div", { class: "small muted" }, schema.raw_passthrough.label || "额外 JSON 透传"), rawTextarea)
      );
    }

    const estimateBox = h("div", { class: "panel", style: { margin: "8px 0", background: "#131720" } });
    const inlineAlertBox = h("div");
    const genReasonEl = h("span", { class: "small warn-text" });
    const genBtn = h("button", { class: "primary", onClick: () => doGenerate() }, "生成");

    function readForm() {
      const outParams = {};
      let n = 1;
      let mode = "t2i";
      for (const [key, ctrl] of Object.entries(controls)) {
        const val = ctrl.get();
        if (key === "n") {
          n = val;
          outParams.n = val;
        } else if (key === "mode") {
          mode = val;
          if (byKey.get("mode") && params.some((p) => p.key === "mode")) outParams.mode = val;
        } else {
          outParams[key] = val;
        }
      }
      if (!("n" in controls)) outParams.n = 1;
      let raw = null;
      if (rawTextarea && rawTextarea.value.trim()) {
        try {
          raw = JSON.parse(rawTextarea.value);
        } catch (_e) {
          throw new Error("原始 JSON 透传不是合法 JSON");
        }
      }
      return { params: outParams, n, mode, raw_passthrough: raw, ref_upload_ids: state.refUploadIds.slice() };
    }

    async function doEstimate(showErrors = true) {
      let values;
      try {
        values = readForm();
      } catch (e) {
        state.estimateError = e.message;
        renderEstimate();
        if (showErrors) toast(e.message, "error");
        return null;
      }
      state.estimateBusy = true;
      renderEstimate();
      try {
        const est = await api("POST", "/api/generations/estimate", {
          prompt_id: Number(promptId),
          version_id: state.viewedVersionId || state.detail.prompt.head_version_id,
          model_key: model.key,
          n: values.n,
          params: values.params,
          mode: values.mode,
          ref_upload_ids: values.ref_upload_ids,
          raw_passthrough: values.raw_passthrough,
        });
        state.estimate = est;
        state.genQuotaBlock = null;
        if (est && est.quota) state.quota = est.quota;
        state.estimateError = null;
        state.lastValues = values;
        renderEstimate();
        return est;
      } catch (e) {
        state.estimate = null;
        state.estimateError = fmtErr(e);
        renderEstimate();
        if (showErrors) toast(fmtErr(e), "error");
        return null;
      } finally {
        state.estimateBusy = false;
        renderEstimate();
      }
    }

    function currentQuotaBlock() {
      const q = ctx.getQuota?.() || state.quota || null;
      const est = state.estimate && state.estimate.est_total_cny !== undefined ? state.estimate.est_total_cny : null;
      let computed = null;
      if (q) computed = est === null ? quotaExceededInfo(q) : quotaBlockForEstimate(q, est);
      // 服务端 409 details 仅作为刷新失败/竞态时的兜底回显；重新估算成功会清空
      return computed || state.genQuotaBlock || null;
    }

    function renderQuotaInline() {
      const info = currentQuotaBlock();
      clear(inlineAlertBox);
      if (info) inlineAlertBox.appendChild(inlineQuotaAlert(info, () => ctx.navigate("#/config?tab=quota")));
      if (genBtn) {
        genBtn.disabled = !!info || state.estimateBusy;
        genReasonEl.textContent = info ? "额度不足，本次提交会被拦下" : "";
      }
      return info;
    }

    function renderEstimate() {
      clear(estimateBox);
      if (state.estimateError) {
        estimateBox.appendChild(h("div", { class: "error-text small" }, state.estimateError));
      } else if (state.estimateBusy) {
        estimateBox.appendChild(h("div", { class: "small muted" }, "估算中…"));
      } else if (!state.estimate) {
        estimateBox.appendChild(h("div", { class: "small muted" }, "点「估算」查看费用预估（dry-run ¥0）"));
      } else {
        const e = state.estimate;
        const q = ctx.getQuota?.() || state.quota || e.quota || null;
        let qLine = "额度：未读取";
        if (q) {
          if (!q.enabled) {
            qLine = `额度：限额未开启（仅统计）· 今日已用 ${fmtYuan(q.today_used_cny)} · 总额已用 ${fmtYuan(q.total_used_cny)}`;
          } else {
            const parts = [];
            parts.push(q.daily_cny !== null && q.daily_cny !== undefined ? `今日 ${fmtYuan(q.today_used_cny)} / ${fmtYuan(q.daily_cny)}` : `今日已用 ${fmtYuan(q.today_used_cny)}（未设上限）`);
            parts.push(q.total_cny !== null && q.total_cny !== undefined ? `总额 ${fmtYuan(q.total_used_cny)} / ${fmtYuan(q.total_cny)}` : `总额已用 ${fmtYuan(q.total_used_cny)}（未设上限）`);
            qLine = `额度：${parts.join(" · ")}`;
          }
        }
        estimateBox.appendChild(
          h(
            "div",
            { class: "small" },
            `预估 ${fmtCost(e.unit_cost_cny)} × ${e.n} = ${fmtCost(e.est_total_cny)} · ${e.provider || ""} / ${e.model || ""} / ${e.size || ""}`,
            h("div", { class: "muted" }, qLine),
            (e.warnings || []).length ? h("div", { class: "warn-text" }, e.warnings.join("；")) : null
          )
        );
      }
      renderQuotaInline();
    }

    async function doGenerate() {
      const est = await doEstimate(true);
      if (!est) return;
      if (ctx.refreshQuota) await ctx.refreshQuota();
      state.quota = ctx.getQuota ? ctx.getQuota() : state.quota;
      state.genQuotaBlock = null;
      const qNow = ctx.getQuota?.() || state.quota || null;
      const pre = quotaBlockForEstimate(qNow, est.est_total_cny);
      if (pre) {
        renderEstimate();
        return;
      }
      const values = state.lastValues || readForm();
      const q = qNow || est.quota || null;
      let qText = "限额未开启（仅统计用量）";
      if (q && q.enabled) {
        const parts = [];
        parts.push(q.daily_cny !== null && q.daily_cny !== undefined ? `今日已用 ${fmtYuan(q.today_used_cny)} / ${fmtYuan(q.daily_cny)}` : `今日已用 ${fmtYuan(q.today_used_cny)}`);
        parts.push(q.total_cny !== null && q.total_cny !== undefined ? `总额已用 ${fmtYuan(q.total_used_cny)} / ${fmtYuan(q.total_cny)}` : `总额已用 ${fmtYuan(q.total_used_cny)}`);
        qText = parts.join(" · ");
      }
      const content = h(
        "div",
        { class: "small" },
        h("div", {}, `提示词版本：v${versionNo(state.viewedVersionId)} · 模型：${model.display_name}（${model.backend_kind}）`),
        h("div", {}, `张数：${est.n} · 尺寸/参数：${JSON.stringify(values.params)}`),
        h("div", {}, `单价 ${fmtCost(est.unit_cost_cny)} × ${est.n} = 总计 ${fmtCost(est.est_total_cny)}`),
        h("div", { class: "muted" }, `当前用量：${qText}`),
        (est.warnings || []).length ? h("div", { class: "warn-text" }, est.warnings.join("；")) : null,
        h("div", { class: "muted", style: { marginTop: "8px" } }, "确认后将创建生成批次；开启限额时按工作台账本（今日/累计）预检，超限会当场拦下。")
      );
      openModal("确认生成", content, [
        { label: "取消" },
        {
          label: "确认生成",
          primary: true,
          onClick: async () => {
            try {
              const res = await api("POST", "/api/generations", {
                prompt_id: Number(promptId),
                version_id: state.viewedVersionId || state.detail.prompt.head_version_id,
                model_key: model.key,
                n: values.n,
                params: values.params,
                mode: values.mode,
                ref_upload_ids: values.ref_upload_ids,
                raw_passthrough: values.raw_passthrough,
                client_token: uuid(),
              });
              state.genQuotaBlock = null;
              toast(`已提交批次 #${res.generation_id}`);
              if (ctx.refreshQuota) await ctx.refreshQuota();
              state.quota = ctx.getQuota ? ctx.getQuota() : state.quota;
              renderEstimate();
              await refreshGenerations();
              return true;
            } catch (e) {
              if (e.code === "blocked_quota") {
                state.genQuotaBlock = quotaBlockFromError(e.details);
                if (ctx.refreshQuota) await ctx.refreshQuota();
                state.quota = ctx.getQuota ? ctx.getQuota() : state.quota;
                renderEstimate();
                // 关闭弹窗，让主界面内联拦截提示（已用/额度 + 去调整额度）可见
                return true;
              }
              toast(fmtErr(e), "error");
              return false;
            }
          },
        },
      ]);
    }

    const modelSel = h(
      "select",
      {
        onChange: (e) => {
          state.selectedModelKey = e.target.value;
          state.estimate = null;
          state.estimateError = null;
          state.genQuotaBlock = null;
          renderGenForm();
        },
      },
      state.models.map((m) => h("option", { value: m.key, selected: m.key === model.key }, `${m.display_name}（${m.backend_kind}）`))
    );
    modelSel.value = model.key;
    clear(genPanelBox).appendChild(
      h(
        "div",
        {},
        h("h2", {}, "生成面板"),
        h("div", { class: "row", style: { marginBottom: "6px" } }, h("span", { class: "small muted" }, "模型"), modelSel),
        h("div", { class: "small muted" }, `后端：${model.backend_kind}${model.provider ? " · provider=" + model.provider : ""}`),
        formBox,
        refBox,
        estimateBox,
        inlineAlertBox,
        h("div", { class: "row" }, h("button", { disabled: state.estimateBusy, onClick: () => doEstimate(true) }, "估算（¥0）"), genBtn, genReasonEl)
      )
    );
    renderEstimate();
    state._doEstimate = doEstimate;
  }

  // ---------- 结果区 ----------
  async function refreshGenerations() {
    try {
      state.generations = await api("GET", `/api/generations?prompt_id=${promptId}&limit=10`);
      renderResults();
    } catch (_e) {
      /* ignore */
    }
    try {
      if (ctx.refreshQuota) {
        await ctx.refreshQuota();
        state.quota = ctx.getQuota ? ctx.getQuota() : state.quota;
      }
    } catch (_e) {
      /* ignore */
    }
    schedulePoll();
  }

  function hasActiveGeneration() {
    return state.generations.some((g) => ["queued", "running"].includes(g.status));
  }

  function schedulePoll() {
    if (state.unmounted) return;
    if (state.pollTimer) clearTimeout(state.pollTimer);
    state.pollTimer = setTimeout(async () => {
      if (state.unmounted) return;
      if (hasActiveGeneration()) await refreshGenerations();
      else schedulePoll();
    }, 1500);
  }

  function generationVersionNo(g) {
    return state.detail.versions.find((v) => v.id === g.prompt_version_id)?.version_no ?? "?";
  }

  function openItemLightbox(g, it) {
    const meta = h(
      "div",
      { class: "panel", style: { maxWidth: "720px", maxHeight: "24vh", overflow: "auto" } },
      h("div", { class: "small muted" }, `批次 #${g.id} · 版本 v${generationVersionNo(g)} · item ${it.idx}`),
      h("div", { class: "small" }, `Prompt（当时快照）：`, h("div", { class: "mono" }, g.prompt_positive_snapshot || "")),
      g.prompt_negative_snapshot ? h("div", { class: "small" }, "Negative：", h("div", { class: "mono" }, g.prompt_negative_snapshot)) : null,
      h("div", { class: "small muted" }, `provider=${it.provider || ""} model=${it.model || ""} size=${it.size || ""} cost=${fmtCost(it.cost_cny)} call_id=${it.call_id || ""}`),
      h("div", { class: "small muted mono" }, `sha256=${it.sha256 || ""} params=${JSON.stringify(g.params)}`)
    );
    openLightbox(it.output_url, meta);
  }

  function renderResults() {
    clear(resultsBox);
    resultsBox.appendChild(h("div", { class: "panel" }, h("h2", {}, "生成结果（最近 10 批）")));
    if (!state.generations.length) {
      resultsBox.appendChild(h("div", { class: "panel small muted" }, "暂无生成记录"));
      return;
    }
    for (const g of state.generations) {
      const failedItems = (g.items || []).filter((it) => ["failed", "uncertain"].includes(it.status));
      const isActive = ["queued", "running"].includes(g.status);
      const card = h(
        "div",
        { class: "panel" },
        h(
          "div",
          { class: "row-between" },
          h("strong", {}, `批次 #${g.id} · v${generationVersionNo(g)} · ${g.model_key} · ${g.requested_n} 张 · ${fmtCost(g.total_cost_cny)}`),
          h("span", { class: "row" }, statusBadge(g.status), h("span", { class: "small muted" }, fmtTime(g.created_at)))
        ),
        g.error_code ? h("div", { class: "error-text small" }, `${g.error_code}：${g.error_message || ""}`) : null,
        h(
          "div",
          { class: "thumb-grid", style: { marginTop: "6px" } },
          (g.items || []).map((it) => itemCard(g, it))
        ),
        h(
          "div",
          { class: "row", style: { marginTop: "6px" } },
          isActive
            ? h(
                "button",
                {
                  onClick: async () => {
                    try {
                      const r = await api("POST", `/api/generations/${g.id}/cancel`);
                      toast(r.running_items ? "已取消排队项；正在执行的 item 结束后落终态" : "已取消");
                      await refreshGenerations();
                    } catch (e) {
                      toast(fmtErr(e), "error");
                    }
                  },
                },
                "取消排队项"
              )
            : null,
          failedItems.length
            ? h(
                "button",
                {
                  onClick: async () => {
                    try {
                      const r = await api("POST", `/api/generations/${g.id}/retry`, { failed_only: true, client_token: uuid() });
                      toast(`已创建重试批次 #${r.generation_id}`);
                      await refreshGenerations();
                    } catch (e) {
                      toast(fmtErr(e), "error");
                    }
                  },
                },
                `重试失败项（${failedItems.length}）`
              )
            : null,
          g.retry_of_generation_id ? h("span", { class: "small muted" }, `retry of #${g.retry_of_generation_id}`) : null
        )
      );
      resultsBox.appendChild(card);
    }
  }

  function itemCard(g, it) {
    const children = [];
    if (it.output_url) {
      children.push(
        h("img", {
          src: it.output_url,
          alt: `item ${it.idx}`,
          loading: "lazy",
          onClick: () => openItemLightbox(g, it),
        })
      );
    } else {
      children.push(h("div", { class: "muted small", style: { height: "80px", display: "flex", alignItems: "center", justifyContent: "center" } }, STATUS_LABELS[it.status] || it.status));
    }
    children.push(
      h(
        "div",
        { class: "row-between", style: { marginTop: "4px" } },
        h("span", {}, `#${it.idx} `, statusBadge(it.status)),
        h("span", { class: it.cached ? "ok-text" : "" }, it.cached ? "缓存 ¥0" : fmtCost(it.cost_cny))
      )
    );
    children.push(h("div", { class: "small muted" }, [it.provider, it.model, it.size].filter(Boolean).join(" · ")));
    if (it.error_code) children.push(h("div", { class: "error-text small" }, `${it.error_code}：${it.error_message || ""}`));
    if (it.status === "uncertain") children.push(h("div", { class: "warn-text small" }, "请求可能已发出，费用以账本为准"));
    if (it.output_url) {
      children.push(
        h(
          "div",
          { class: "row", style: { marginTop: "4px" } },
          h("button", { class: "small", onClick: () => openItemLightbox(g, it) }, "查看大图"),
          h("a", { href: it.output_url, download: `item-${it.idx}.${(it.mime || "image/png").split("/")[1] || "png"}`, class: "small" }, "下载")
        )
      );
    }
    if (it.call_id) children.push(h("div", { class: "small muted mono" }, `call ${String(it.call_id).slice(0, 18)}…`));
    return h("div", { class: "item" }, children);
  }

  // ---------- 初始渲染 ----------
  renderHeader();
  renderTree();
  renderDiffControls();
  renderChatThreads();
  renderGenForm();
  renderResults();
  // 初始加载 head 版本内容 + 线程消息
  const initialVid = state.viewedVersionId || state.detail.prompt.head_version_id;
  if (initialVid) await selectVersion(initialVid, true);
  else renderEditor();
  await loadMessages();
  // 首次自动估算（¥0 dry-run）
  if (state.models.length && typeof state._doEstimate === "function") {
    state._doEstimate(false);
  }
  schedulePoll();
}
