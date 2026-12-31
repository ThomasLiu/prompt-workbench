// 基于某图再生成面板：来源图、提示词版本、模型与张数、沿用参数、参考图开关、实际发送摘要
import { api, errorMessage } from '../api.js';
import {
  h, btn, chip, toast, openModal, fmtShort, fmtYuan, makeClientToken, link,
} from '../ui.js';
import {
  createModelPicker, modelCapabilities, modelMaxN, modelPriceText, capabilityChips,
} from './generation-panel.js';
import { navigate } from '../router.js';

const DEFAULT_NOTICE = '同参数重跑不保证与原图逐像素一致。';

function paramApplicable(model, key) {
  const caps = (model && model.capabilities) || {};
  if (key === 'seed') return !!caps.supports_seed;
  if (key === 'negative_prompt') return !!caps.supports_negative;
  if (key === 'ref_image') return !!caps.supports_refs;
  if (key === 'size') {
    if (Array.isArray(caps.sizes) && caps.sizes.length) return true;
    const schemaParams = model && model.params_schema && Array.isArray(model.params_schema.params) ? model.params_schema.params : null;
    if (schemaParams) return schemaParams.some((p) => p && p.key === 'size');
    return true;
  }
  const schemaParams = model && model.params_schema && Array.isArray(model.params_schema.params) ? model.params_schema.params : null;
  if (schemaParams && schemaParams.length) return schemaParams.some((p) => p && p.key === key);
  return true;
}

function stringifyValue(v) {
  if (v === null || v === undefined) return '';
  if (typeof v === 'object') return JSON.stringify(v);
  return String(v);
}

export function openBasedOnPanel({ folderId, sourceImage = null, sourceImageId = null, onSubmitted }) {
  const sid = Number(sourceImageId || (sourceImage && sourceImage.id));
  const footer = h('div', { style: { display: 'flex', gap: '8px', flexWrap: 'wrap', justifyContent: 'flex-end', width: '100%' } });
  const content = h('div', { class: 'based-on' });
  const cancelBtn = btn('取消', { kind: 'secondary', onClick: () => modal.close(null) });
  const generateBtn = btn('生成', { kind: 'primary', disabled: true, onClick: () => submit() });
  footer.append(cancelBtn, generateBtn);

  const modal = openModal({
    title: '基于此图再生成', size: 'lg', content, footer,
    initialFocus: cancelBtn,
    onClose: () => { destroyed = true; },
  });

  let destroyed = false;
  let sourceDetail = null;
  let panelData = null;
  let models = [];
  let picker = null;
  let promptOption = 'current';
  let promptOptions = [];
  let reuse = true;
  let useRef = false;
  let hasRecorded = false;
  let recordedKeys = [];
  let recordedMap = {};
  let sourceModelKey = null;
  let sourceModelName = '';
  let sourceIdx = 1;
  let submitting = false;
  let formError = '';
  let pickerNote = '';
  let summaryBox = null;
  let paramsBox = null;
  let refBox = null;
  let errorBox = null;
  let reasonBox = null;

  function currentPromptOption() {
    return promptOptions.find((o) => o.key === promptOption) || promptOptions[0] || null;
  }

  function selectedModelsSummary() {
    const s = picker ? picker.summary() : { items: [], invalid: false, unpricedModels: [], pricedCents: 0, allUnpriced: false, totalCount: 0, selectedCount: 0 };
    const selectedKeys = picker ? picker.getSelectionKeys() : [];
    const selectedModels = selectedKeys.map((key) => models.find((m) => m.key === key)).filter(Boolean);
    return { s, selectedModels };
  }

  function renderParamsBlock() {
    if (!paramsBox) return;
    while (paramsBox.firstChild) paramsBox.removeChild(paramsBox.firstChild);
    const { selectedModels } = selectedModelsSummary();
    const reuseCheckbox = h('input', {
      type: 'checkbox', checked: reuse, disabled: !hasRecorded,
      onchange: (e) => { reuse = e.target.checked; renderParamsBlock(); refreshAll(); },
    });
    paramsBox.append(h('label', { class: 'checkbox-row' }, reuseCheckbox, '沿用此图已记录参数'));
    if (!hasRecorded) {
      paramsBox.append(h('div', { class: 'gen-note' }, '来源批次没有已记录参数，无法沿用'));
    }
    if (reuse && hasRecorded) {
      const list = h('div', { class: 'based-on-params-list' });
      for (const key of recordedKeys) {
        const value = recordedMap[key];
        const unsupported = selectedModels.filter((m) => !paramApplicable(m, key));
        let noteNode = null;
        if (selectedModels.length === 0) noteNode = null;
        else if (unsupported.length === selectedModels.length) {
          noteNode = chip('不适用，不发送', 'warn');
        } else if (unsupported.length > 0) {
          noteNode = chip(`${unsupported.map((m) => m.display_name || m.key).join('、')} 不适用，不发送`, 'warn');
        }
        list.append(h('div', { class: 'based-on-param-row' },
          h('span', { class: 'param-key mono' }, key),
          h('span', { class: 'param-val' }, stringifyValue(value)),
          noteNode,
        ));
      }
      paramsBox.append(list);
    } else if (!reuse && hasRecorded) {
      paramsBox.append(h('div', { class: 'gen-note' }, '已关闭沿用：将使用所选模型的默认参数'));
    }
    paramsBox.append(h('div', { class: 'gen-note' }, '来源批次没有记录的参数不会沿用，也不会补猜默认值。'));
  }

  function renderRefBlock() {
    if (!refBox) return;
    while (refBox.firstChild) refBox.removeChild(refBox.firstChild);
    const { selectedModels } = selectedModelsSummary();
    const refCapable = (m) => {
      const c = modelCapabilities(m);
      return c.refs && (c.edit || c.t2i === false);
    };
    const supportsRef = (m) => modelCapabilities(m).refs && modelCapabilities(m).edit;
    const allSupport = selectedModels.length > 0 && selectedModels.every(supportsRef);
    const badModels = selectedModels.filter((m) => !supportsRef(m));
    if (!allSupport && useRef) useRef = false;
    const reason = selectedModels.length === 0
      ? '请先勾选支持参考图的模型'
      : (!allSupport ? `所选模型中有不支持参考图的模型（${badModels.map((m) => m.display_name || m.key).join('、')}）。请只勾选支持参考图的模型后再开启。` : '');
    const sw = h('button', {
      type: 'button', role: 'switch', class: 'switch', 'aria-checked': useRef ? 'true' : 'false',
      'aria-label': '引用此图作为参考图', disabled: !allSupport || submitting,
      onclick: () => { if (!allSupport) return; useRef = !useRef; renderRefBlock(); refreshAll(); },
    }, h('span', { class: 'switch-track' }, h('span', { class: 'switch-knob' })), h('span', {}, '引用此图作为参考图'));
    refBox.append(sw);
    if (useRef && allSupport) {
      refBox.append(h('div', { class: 'gen-note' }, `参考图：来源图（第 ${sourceIdx} 张）`));
    }
    if (reason) refBox.append(h('div', { class: 'gen-note' }, reason));
  }

  function renderSummary() {
    if (!summaryBox) return;
    while (summaryBox.firstChild) summaryBox.removeChild(summaryBox.firstChild);
    const { s } = selectedModelsSummary();
    const opt = currentPromptOption();
    const promptLabel = opt ? (opt.shortLabel || opt.label) : '无版本';
    summaryBox.append(h('div', { class: 'based-on-block-title' }, '本次实际发送的参数摘要（提交前确认）'));
    if (!s.items.length) {
      summaryBox.append(h('div', { class: 'gen-note' }, '尚未选择模型与张数。'));
    }
    for (const item of s.items) {
      const model = models.find((m) => m.key === item.model_key);
      const modelName = model ? (model.display_name || model.key) : item.model_key;
      const parts = [`${modelName} ×${item.n}`, `提示词 ${promptLabel}`];
      if (reuse && hasRecorded) {
        for (const key of recordedKeys) {
          if (paramApplicable(model, key)) parts.push(`${key} ${stringifyValue(recordedMap[key])}`);
          else parts.push(`${key}：不适用（不发送）`);
        }
      } else if (!hasRecorded) {
        parts.push('参数：模型默认（未沿用来源参数）');
      } else {
        parts.push('参数：模型默认（未沿用来源参数）');
      }
      parts.push(`n ${item.n}`);
      parts.push(useRef ? `参考图：来源图（第 ${sourceIdx} 张）` : '参考图：无');
      summaryBox.append(h('div', { class: 'based-on-summary-line' }, parts.join(' · ')));
    }
    if (s.unpricedModels.length) {
      summaryBox.append(h('div', { class: 'gen-total-unpriced' },
        `无单价记录：${s.unpricedModels.join('、')}（预计金额未知，仅计张数）`));
    }
    summaryBox.append(h('div', { class: 'based-on-foot' }, DEFAULT_NOTICE));
  }

  function computeState() {
    const { s } = selectedModelsSummary();
    const opt = currentPromptOption();
    let reason = '';
    if (!opt) reason = '没有可用的提示词版本，请先在对话中敲定提示词';
    else if (s.invalid) reason = '每个模型 1–4 张';
    else if (s.items.length === 0) reason = '请至少勾选 1 个模型';
    let costText = '¥0.00';
    if (s.selectedCount > 0 && s.items.length > 0) {
      costText = s.allUnpriced ? '未知' : fmtYuan(s.pricedCents);
    }
    return { s, opt, reason, costText };
  }

  function refreshAll() {
    const { s, opt, reason, costText } = computeState();
    if (summaryBox) { /* re-render below */ }
    renderParamsBlock();
    renderSummary();
    if (reasonBox) {
      reasonBox.hidden = !reason;
      reasonBox.textContent = reason ? `⚠ ${reason}` : '';
    }
    if (errorBox) {
      errorBox.hidden = !formError;
      errorBox.textContent = formError ? `提交失败：${formError}` : '';
    }
    const total = s.items.reduce((sum, it) => sum + it.n, 0);
    if (submitting) {
      generateBtn.textContent = '提交中…';
      generateBtn.setAttribute('aria-busy', 'true');
    } else {
      generateBtn.removeAttribute('aria-busy');
      generateBtn.textContent = s.items.length
        ? `生成（张数合计 ${total} 张 · 预估花费 ${costText}）`
        : '生成';
    }
    generateBtn.disabled = !!reason || submitting;
    if (opt) void opt;
  }

  async function submit() {
    if (submitting) return;
    const { s, opt, reason } = computeState();
    if (reason) return;
    submitting = true;
    formError = '';
    refreshAll();
    const token = makeClientToken('basedon');
    try {
      const body = {
        items: s.items,
        prompt_source: opt.prompt_source,
        origin_type: 'based_on_image',
        source_image_id: sid,
        reuse_recorded_params: !!(reuse && hasRecorded),
        use_ref_image: !!useRef,
        client_token: token,
      };
      if (opt.prompt_source === 'finalized' && opt.version_id) body.version_id = opt.version_id;
      if (opt.prompt_source === 'bot_draft' && opt.draft_id) body.draft_id = opt.draft_id;
      const res = await api.post(`/api/wb/folders/${folderId}/generations`, body);
      const group = res && res.group;
      const seq = group && group.seq_in_folder ? group.seq_in_folder : '?';
      toast(`已提交：基于 ${sourceModelName} · 第 ${sourceIdx} 张 再生成（第 ${seq} 轮）`, { kind: 'ok' });
      submitting = false;
      modal.close(res);
      if (onSubmitted) await onSubmitted(group, res);
    } catch (err) {
      submitting = false;
      formError = errorMessage(err);
      refreshAll();
    }
  }

  async function load() {
    while (content.firstChild) content.removeChild(content.firstChild);
    content.append(h('div', { class: 'empty-state', 'aria-busy': 'true' }, h('div', { class: 'empty-desc' }, '正在加载来源图与生成面板…')));
    try {
      const reqs = [
        api.get(`/api/wb/images/${sid}`),
        api.get(`/api/wb/folders/${folderId}/generation-panel`, { query: { based_on_image_id: sid } }).catch(() => api.get(`/api/wb/folders/${folderId}/generation-panel`)),
      ];
      const [detailRes, panelRes] = await Promise.all(reqs);
      if (destroyed) return;
      sourceDetail = detailRes && detailRes.image;
      panelData = panelRes || {};
      if (!sourceDetail) throw new Error('无法加载来源图信息');
      models = Array.isArray(panelData.models) ? panelData.models : [];
      sourceIdx = sourceDetail.idx || 1;
      sourceModelKey = (sourceDetail.model && sourceDetail.model.key) || sourceDetail.model_key || null;
      sourceModelName = (sourceDetail.model && sourceDetail.model.display_name) || sourceDetail.model_display_name || '模型';
      sourceDetail.display_model = sourceModelName;

      recordedMap = (sourceDetail.api_params && sourceDetail.api_params.recorded) || {};
      recordedKeys = Object.keys(recordedMap).filter((k) => !['n', 'model', 'mode'].includes(k));
      hasRecorded = recordedKeys.length > 0;

      const curVersion = panelData.current_version || null;
      const srcPrompt = sourceDetail.prompt || {};
      const srcLabel = srcPrompt.label || (srcPrompt.version_no ? `v${srcPrompt.version_no}` : '');
      promptOptions = [];
      if (curVersion) {
        promptOptions.push({
          key: 'current', label: `当前敲定版本（${curVersion.label || `v${curVersion.version_no}`}）`,
          prompt_source: 'finalized', version_id: curVersion.id,
          shortLabel: curVersion.label || `v${curVersion.version_no}`,
        });
      }
      if (srcPrompt.version_id || srcPrompt.draft_id) {
        const isDraft = srcPrompt.source === 'bot_draft' || !srcPrompt.version_id;
        const srcOpt = {
          key: 'source',
          label: `来源图当时的版本（${isDraft ? 'bot 草稿' : srcLabel}）`,
          prompt_source: isDraft ? 'bot_draft' : 'finalized',
          version_id: isDraft ? null : srcPrompt.version_id,
          draft_id: isDraft ? srcPrompt.draft_id : null,
          shortLabel: isDraft ? 'bot 草稿' : srcLabel,
        };
        if (!curVersion) promptOptions.push(srcOpt);
        else if (isDraft || !curVersion || srcPrompt.version_id !== curVersion.id) {
          if (!(curVersion && !isDraft && srcPrompt.version_id === curVersion.id)) promptOptions.push(srcOpt);
        }
      }
      if (curVersion && srcPrompt.version_id === curVersion.id && srcPrompt.source === 'finalized') {
        promptOptions = [{
          key: 'current', label: `当前敲定版本（${curVersion.label || `v${curVersion.version_no}`}）`,
          prompt_source: 'finalized', version_id: curVersion.id,
          shortLabel: curVersion.label || `v${curVersion.version_no}`,
          sameAsSource: true,
        }];
      }
      promptOption = promptOptions[0] ? promptOptions[0].key : '';

      // 默认模型选择
      const defaults = panelData.default_selection || { items: [], source: 'none' };
      let initial = [];
      if (defaults.source === 'folder' || defaults.source === 'workbench') {
        initial = (defaults.items || []).filter((it) => models.some((m) => m.key === it.model_key));
      } else {
        const srcModel = models.find((m) => m.key === sourceModelKey);
        if (srcModel) initial = [{ model_key: srcModel.key, n: 1 }];
        else pickerNote = '来源模型已停用，请勾选模型';
      }
      const maxModels = Number(panelData.limits && panelData.limits.max_models) || 4;

      // 组装内容
      while (content.firstChild) content.removeChild(content.firstChild);
      const srcThumb = h('div', { class: 'based-on-source-thumb' },
        sourceDetail.image_url ? h('img', { src: sourceDetail.image_url, alt: `${sourceModelName} 第 ${sourceIdx} 张` }) : null);
      const sourceBlock = h('div', { class: 'based-on-source' },
        srcThumb,
        h('div', { class: 'based-on-source-body' },
          h('div', { style: { fontWeight: '600' } },
            `${sourceModelName} · 第 ${sourceIdx} 张 · 提示词 ${srcLabel || '未记录'} · ${fmtShort(sourceDetail.generated_at)}`),
          h('a', {
            href: sourceDetail.direct_url || `/i/${sid}`, 'data-link': '',
            onclick: () => modal.close(null),
          }, '查看原图详情'),
        ),
      );

      const promptBlock = h('div', { class: 'based-on-block' });
      promptBlock.append(h('div', { class: 'based-on-block-title' }, '提示词版本'));
      if (!promptOptions.length) {
        promptBlock.append(h('div', { class: 'gen-reason' }, '没有可用的提示词版本，请先在对话中敲定提示词'));
      } else if (promptOptions.length === 1 && promptOptions[0].sameAsSource) {
        promptBlock.append(h('div', { class: 'chip-row' },
          chip(`${promptOptions[0].shortLabel}（当前敲定，同来源版本）`, 'accent')));
      } else {
        const seg = h('div', { class: 'segmented', role: 'radiogroup', 'aria-label': '提示词版本' });
        const buttons = [];
        for (const opt of promptOptions) {
          const b = h('button', {
            type: 'button', role: 'radio', 'aria-checked': opt.key === promptOption ? 'true' : 'false',
            'aria-pressed': opt.key === promptOption ? 'true' : 'false',
            onclick: () => {
              promptOption = opt.key;
              for (const x of buttons) {
                const on = x.dataset.optKey === promptOption;
                x.setAttribute('aria-checked', on ? 'true' : 'false');
                x.setAttribute('aria-pressed', on ? 'true' : 'false');
              }
              refreshAll();
            },
          }, opt.label);
          b.dataset.optKey = opt.key;
          buttons.push(b);
          seg.append(b);
        }
        promptBlock.append(seg);
      }
      promptBlock.append(h('div', { class: 'gen-note' }, '默认使用文件夹当前敲定版本；也可用来源图当时的版本。'));

      const modelsBlock = h('div', { class: 'based-on-block' });
      modelsBlock.append(h('div', { class: 'based-on-block-title' }, '模型与张数'));
      if (pickerNote) modelsBlock.append(h('div', { class: 'gen-note' }, pickerNote));
      picker = createModelPicker({
        models, initialSelection: initial, maxModels,
        onChange: () => { renderParamsBlock(); renderRefBlock(); renderSummary(); refreshAll(); },
      });
      modelsBlock.append(picker.el);

      paramsBox = h('div', { class: 'based-on-block' });
      paramsBox.append(h('div', { class: 'based-on-block-title' }, '参数'));
      refBox = h('div', { class: 'based-on-block' });

      summaryBox = h('div', { class: 'based-on-summary' });
      errorBox = h('div', { class: 'danger-block', role: 'alert', hidden: true });
      reasonBox = h('div', { class: 'gen-reason', role: 'alert' });

      content.append(
        sourceBlock,
        promptBlock,
        modelsBlock,
        paramsBox,
        refBox,
        summaryBox,
        errorBox,
        reasonBox,
      );
      renderParamsBlock();
      renderRefBlock();
      refreshAll();
    } catch (err) {
      if (destroyed) return;
      while (content.firstChild) content.removeChild(content.firstChild);
      content.append(h('div', { class: 'error-state', role: 'alert' },
        h('div', { class: 'error-title' }, '基于此图再生成加载失败'),
        h('div', { class: 'error-desc' }, errorMessage(err)),
        btn('重试', { kind: 'secondary', size: 'sm', onClick: () => load() }),
      ));
    }
  }

  load();
  return modal;
}
