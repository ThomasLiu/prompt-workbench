// 系统配置 → 服务商与模型 `/config/providers`
import { api, errorMessage } from '../api.js';
import {
  h, btn, chip, toast, clear, setPageTitle, errorState, loadingBlock, confirmDialog,
} from '../ui.js';
import {
  TEMPLATE_TEXT, templateKeyOf, templateInfoOf, openProviderKeyDialog,
  renderProviderTemplateCard, createCandidatePanel, renderModelCard, testErrorMessage, testStatusText,
} from '../components/provider-form.js';

function fallbackTemplates() {
  return Object.keys(TEMPLATE_TEXT).map((key) => ({
    template: key,
    label: TEMPLATE_TEXT[key].title,
    fetch_mode: key === 'openai_compat' ? 'auto' : 'builtin_catalog',
  }));
}

function providerMatchesTemplate(provider, tplKey) {
  return (provider.template || provider.template_key) === tplKey;
}

export async function render(ctx) {
  const { container } = ctx;
  let alive = true;
  ctx.onCleanup(() => { alive = false; });

  setPageTitle('服务商与模型');
  clear(container);
  container.append(loadingBlock('正在加载服务商与模型配置…'));

  const state = {
    templates: [],
    providers: [],
    models: [],
    candidateData: new Map(),
    busyProviderId: null,
    error: '',
  };

  async function fetchTemplatesAndProviders() {
    const [tplRes, provRes] = await Promise.all([
      api.get('/api/wb/providers/templates'),
      api.get('/api/wb/providers'),
    ]);
    state.templates = (tplRes && Array.isArray(tplRes.templates) && tplRes.templates.length)
      ? tplRes.templates : fallbackTemplates();
    state.providers = (provRes && Array.isArray(provRes.providers)) ? provRes.providers : [];
  }

  async function refreshProviders() {
    const provRes = await api.get('/api/wb/providers');
    state.providers = (provRes && Array.isArray(provRes.providers)) ? provRes.providers : [];
  }

  async function loadModels() {
    const [enabledRes, allWbRes, legacyRes] = await Promise.all([
      api.get('/api/wb/models').catch(() => ({ models: [] })),
      api.get('/api/wb/models', { query: { include_disabled: 1 } }).catch(() => null),
      api.get('/api/models').catch(() => null),
    ]);
    const enabled = (enabledRes && Array.isArray(enabledRes.models)) ? enabledRes.models : [];
    const enabledKeys = new Set(enabled.map((m) => m.key));
    const allWb = allWbRes && Array.isArray(allWbRes.models) ? allWbRes.models : null;
    let extras = [];
    if (allWb && allWb.length) {
      extras = allWb.filter((m) => m && !enabledKeys.has(m.key));
    }
    if (!extras.length) {
      const legacyList = Array.isArray(legacyRes) ? legacyRes
        : (legacyRes && (legacyRes.models || legacyRes.items)) || [];
      const providerNames = new Set(state.providers.map((p) => p.name));
      const prefixes = state.providers.map((p) => `p${p.id}-`);
      extras = legacyList.filter((m) => {
        if (!m || !m.key || enabledKeys.has(m.key)) return false;
        if (m.key === 'auto-route' || m.key === 'seedream-readonly') return false;
        if (m.model_source === 'placeholder') return false;
        const caps = m.capabilities || {};
        const modes = Array.isArray(caps.modes) ? caps.modes : [];
        const tags = Array.isArray(m.capability_tags) ? m.capability_tags : [];
        const imageLike = modes.includes('t2i') || modes.includes('edit') || tags.includes('t2i') || tags.includes('edit');
        const isProvider = m.model_source === 'pulled' || m.model_source === 'builtin'
          || prefixes.some((pre) => String(m.key).startsWith(pre))
          || (m.provider && providerNames.has(m.provider));
        return isProvider && imageLike;
      });
    }
    state.models = [
      ...enabled.map((m) => ({ ...m, enabled: true })),
      ...extras.map((m) => ({ ...m, enabled: m.enabled === true })),
    ];
  }

  async function loadCandidateDataFor(provider) {
    if (!provider) return null;
    const configured = !!(provider.secret && provider.secret.configured);
    if (!configured) return null;
    const t = provider.last_test || null;
    const testFailed = t && (t.status === 'failed' || t.ok === false);
    let cands = [];
    let source = null;
    let pulledAt = null;
    let fetchFailed = false;
    try {
      const r = await api.get(`/api/wb/providers/${provider.id}/candidates`, { query: { only: 'all' } });
      cands = (r && r.candidates) || [];
      source = r ? r.source : null;
      pulledAt = r ? r.pulled_at : null;
    } catch {
      fetchFailed = true;
    }
    if (fetchFailed && !testFailed) return null;
    return {
      candidates: cands,
      source,
      pulled_at: pulledAt,
      test: t,
      error: testFailed ? (testErrorMessage(t, provider.last_pull) || '未知原因') : null,
    };
  }

  async function loadCandidateDataAll() {
    const configured = state.providers.filter((p) => p.secret && p.secret.configured);
    await Promise.all(configured.map(async (p) => {
      const data = await loadCandidateDataFor(p);
      if (data) state.candidateData.set(p.id, data);
      else state.candidateData.delete(p.id);
    }));
  }

  async function reloadAll() {
    await refreshProviders();
    await Promise.all([loadModels(), loadCandidateDataAll()]);
  }

  // 初始化
  try {
    await fetchTemplatesAndProviders();
    await Promise.all([loadModels(), loadCandidateDataAll()]);
  } catch (err) {
    if (!alive) return null;
    clear(container);
    container.append(errorState({
      title: '配置加载失败', message: errorMessage(err),
      onRetry: () => ctx.reload(),
    }));
    return null;
  }
  if (!alive) return null;

  const page = h('div', { class: 'page config-page' });
  const headerEl = h('div', { class: 'page-head' });
  const templatesRoot = h('div', {});
  const candidatesRoot = h('div', {});
  const modelsRoot = h('div', {});
  page.append(headerEl, templatesRoot, candidatesRoot, modelsRoot);
  clear(container);
  container.append(page);

  function renderHeader() {
    clear(headerEl);
    headerEl.append(h('div', { class: 'page-head-main' },
      h('h1', { class: 'page-title lg' }, '服务商与模型'),
      h('div', { class: 'page-sub', style: { maxWidth: '860px' } },
        '选择服务商模板，填入 API key，工作台会测试连通并列出可用模型。勾选要用的模型并启用后，它们会出现在生成面板里。'),
      h('div', { class: 'banner banner-info', style: { marginTop: '8px' } },
        h('div', { class: 'banner-body' }, 'API key 只保存在本机，保存后不再显示明文（只显示尾号）。')),
    ));
  }

  function templateForProvider(provider) {
    const key = provider.template || provider.template_key;
    return state.templates.find((t) => templateKeyOf(t) === key) || { template: key };
  }

  async function finishTestResult(pid, test, pull) {
    const failed = (test && (test.status === 'failed' || test.ok === false))
      || (pull && pull.ok === false);
    if (failed) {
      await refreshProviders().catch(() => {});
      return {
        ok: false, kind: 'test', providerId: pid,
        error: testErrorMessage(test, pull) || '未知原因',
      };
    }
    let candidates = Array.isArray(pull && pull.candidates) ? pull.candidates : null;
    let source = pull ? pull.source : null;
    let pulledAt = pull ? pull.pulled_at : null;
    if (!candidates) {
      try {
        const r = await api.get(`/api/wb/providers/${pid}/candidates`, { query: { only: 'all' } });
        candidates = (r && r.candidates) || [];
        source = r ? r.source : source;
        pulledAt = r ? r.pulled_at : pulledAt;
      } catch { candidates = []; }
    }
    await refreshProviders().catch(() => {});
    const provider = state.providers.find((p) => p.id === pid) || null;
    state.candidateData.set(pid, {
      candidates, source, pulled_at: pulledAt, test: test || null, error: null,
    });
    return { ok: true, providerId: pid, test, pull, candidates, provider };
  }

  function keySubmitHandler(template) {
    return async (payload, dlgState) => {
      if (dlgState.providerId) {
        // DEF-01：复配/更换 key 走同一服务商的 PUT /key（可同时带 base_url；重试也携带当前表单 base_url）
        const body = { api_key: payload.api_key, run_test_pull: true };
        if (payload.base_url) body.base_url = payload.base_url;
        const res = await api.put(`/api/wb/providers/${dlgState.providerId}/key`, body);
        return finishTestResult(dlgState.providerId, res && res.test, res && res.pull);
      }
      const body = { template: templateKeyOf(template), api_key: payload.api_key, run_test_pull: true };
      if (payload.base_url) body.base_url = payload.base_url;
      const res = await api.post('/api/wb/providers', body);
      const provider = res && res.provider;
      if (!provider) throw new Error('保存服务商失败');
      // 保存成功（服务商与 key 已落库）但测试可能失败：重试走该 provider 的 PUT /key
      dlgState.providerId = provider.id;
      const result = await finishTestResult(provider.id, res.test, res.pull);
      if (result && !result.ok) result.kind = 'saved_test_failed';
      return result;
    };
  }

  function afterDialogSuccess(result) {
    const pid = result && result.providerId;
    const test = result && result.test;
    const cands = (result && result.candidates) || [];
    const imgCount = cands.filter((c) => c.kind === 'image').length;
    const unverified = test && test.status === 'unverified';
    const msgPrefix = unverified ? '已保存 API key，拉取到' : '连通测试通过，拉取到';
    toast(`${msgPrefix} ${cands.length} 个模型（生图/改图 ${imgCount} 个）`, { kind: 'ok' });
    reloadAll().then(() => {
      if (!alive) return;
      renderAll();
      scrollToPanel(pid);
    });
  }

  function scrollToPanel(pid) {
    if (!pid) return;
    setTimeout(() => {
      const el = candidatesRoot.querySelector(`[data-panel-provider="${pid}"]`);
      if (el) el.scrollIntoView({ block: 'start', behavior: 'smooth' });
    }, 80);
  }

  let dialogOpen = false;

  function openConfigure(template, provider) {
    dialogOpen = true;
    const isChange = !!(provider && provider.secret && provider.secret.configured);
    const modal = openProviderKeyDialog({
      mode: isChange ? 'change' : 'configure',
      template,
      // DEF-01：已存在但未配置 key 的服务商也传入 provider.id（弹窗走 PUT /key 恢复同一服务商，不再 POST 撞名）
      provider: provider || null,
      onSubmit: keySubmitHandler(template),
      onDone: (result) => {
        dialogOpen = false;
        afterDialogSuccess(result);
      },
      onModalClose: (res) => {
        if (!res && dialogOpen) {
          dialogOpen = false;
          refreshProviders().then(() => { if (alive) { reloadAll().then(() => { if (alive) renderAll(); }); } }).catch(() => {});
        }
      },
    });
    void modal;
  }

  function openChangeKey(provider) {
    openConfigure(templateForProvider(provider), provider);
  }

  async function doTestPull(provider) {
    if (state.busyProviderId) return;
    state.busyProviderId = provider.id;
    renderTemplates();
    try {
      const res = await api.post(`/api/wb/providers/${provider.id}/pull`, {});
      const ok = !!(res && res.ok);
      const test = res && res.test;
      const cands = (res && res.candidates) || [];
      state.candidateData.set(provider.id, {
        candidates: cands,
        source: res ? res.source : null,
        pulled_at: res ? res.pulled_at : null,
        test,
        error: ok ? null : testErrorMessage(res, null) || (res && res.error && res.error.message) || '未知原因',
      });
      await refreshProviders().catch(() => {});
      await reloadAll().catch(() => {});
      state.busyProviderId = null;
      if (!alive) return;
      renderAll();
      scrollToPanel(provider.id);
      if (ok) {
        const imgCount = cands.filter((c) => c.kind === 'image').length;
        const prefix = test && test.status === 'unverified' ? '已拉取' : '连通测试通过，拉取到';
        toast(`${prefix} ${cands.length} 个模型（生图/改图 ${imgCount} 个）`, { kind: 'ok' });
      } else {
        const errText = state.candidateData.get(provider.id)?.error || '未知原因';
        toast(`测试失败：${errText}`, { kind: 'danger' });
      }
    } catch (err) {
      state.busyProviderId = null;
      if (!alive) return;
      await refreshProviders().catch(() => {});
      renderAll();
      toast(`测试失败：${errorMessage(err)}`, { kind: 'danger' });
    }
  }

  async function doClearKey(provider) {
    const ok = await confirmDialog({
      title: `清除 ${provider.name} 的 API key？`,
      body: h('div', { class: 'form-grid' },
        h('div', {}, '清除后，该服务商下已启用的模型将无法继续生成；历史图片、记录与流水不受影响。此操作不可撤销。')),
      confirmText: '清除 API key', cancelText: '取消', danger: true, destructive: true,
    });
    if (!ok) return;
    try {
      await api.del(`/api/wb/providers/${provider.id}/key`);
      toast('已清除 API key', { kind: 'ok' });
      state.candidateData.delete(provider.id);
      await reloadAll();
      if (alive) renderAll();
    } catch (err) {
      toast(`清除失败：${errorMessage(err)}`, { kind: 'danger' });
    }
  }

  async function toggleEnable(model, enabled) {
    const name = model.display_name || model.model_name || model.key;
    await api.post(`/api/wb/models/${encodeURIComponent(model.key)}/enable`, { enabled });
    if (enabled) toast(`已启用「${name}」。`, { kind: 'ok' });
    else toast(`已停用「${name}」。历史图片、记录与流水保留。`, { kind: 'ok' });
    await reloadAll();
    if (alive) renderAll();
  }

  async function doRetest(model) {
    const res = await api.post(`/api/wb/models/${encodeURIComponent(model.key)}/test`, {});
    await reloadAll().catch(() => {});
    if (alive) renderAll();
    return res;
  }

  function providerForModel(model) {
    if (!model) return null;
    if (model.provider_config_id) {
      const p = state.providers.find((x) => x.id === model.provider_config_id);
      if (p) return p;
    }
    const modelName = model.model_name || model.remote_model_id;
    for (const p of state.providers) {
      if (model.key && String(model.key).startsWith(`p${p.id}-`)) return p;
    }
    for (const p of state.providers) {
      if (model.provider && p.name === model.provider) return p;
    }
    for (const p of state.providers) {
      const data = state.candidateData.get(p.id);
      if (data && (data.candidates || []).some((c) => c.remote_id === modelName || c.model_key_if_imported === model.key)) return p;
    }
    return null;
  }

  async function doRepull(model) {
    const provider = providerForModel(model);
    if (!provider) throw new Error('该模型不属于服务商，无法重新拉取');
    await doTestPull(provider);
  }

  function renderTemplates() {
    clear(templatesRoot);
    const section = h('div', { class: 'config-stack' });
    section.append(h('h2', { class: 'config-section-title' }, '选择服务商'));
    const grid = h('div', { class: 'template-grid' });
    for (const tpl of state.templates) {
      const key = templateKeyOf(tpl);
      const providersForTpl = state.providers.filter((p) => providerMatchesTemplate(p, key));
      grid.append(renderProviderTemplateCard({
        template: tpl,
        providers: providersForTpl,
        busyAction: state.busyProviderId,
        onConfigure: (template, provider) => openConfigure(template, provider),
        onChangeKey: (provider) => openChangeKey(provider),
        onTestPull: (provider) => doTestPull(provider),
        onClearKey: (provider) => doClearKey(provider),
      }));
    }
    section.append(grid);
    clear(templatesRoot);
    templatesRoot.append(section);

    clear(candidatesRoot);
    const panels = [];
    for (const provider of state.providers) {
      const data = state.candidateData.get(provider.id);
      if (!data) continue;
      const panel = createCandidatePanel({
        provider,
        data,
        models: state.models,
        onImported: async () => {
          await reloadAll();
          if (alive) { renderAll(); scrollToPanel(provider.id); }
        },
        onRefresh: (p) => doTestPull(p),
        onOpenKeyDialog: (p) => openChangeKey(p),
      });
      panels.push(h('div', { dataset: { panelProvider: String(provider.id) } }, panel));
    }
    if (panels.length) {
      const wrap = h('div', { class: 'config-stack' }, panels);
      candidatesRoot.append(wrap);
    }
  }

  function isSuspectedOffline(model) {
    if (!model) return false;
    if (model.suspected_offline || model.offline) return true;
    const provider = providerForModel(model);
    if (!provider) return false;
    const data = state.candidateData.get(provider.id);
    if (!data || !Array.isArray(data.candidates)) return false;
    const remoteId = model.model_name || model.remote_model_id || '';
    return !data.candidates.some((c) => c && (c.model_key_if_imported === model.key || (remoteId && c.remote_id === remoteId)));
  }

  function renderModels() {
    clear(modelsRoot);
    const section = h('div', { class: 'config-stack' });
    const enabledCount = state.models.filter((m) => m.enabled !== false).length;
    section.append(h('h2', { class: 'config-section-title' }, `已启用模型（${enabledCount}）`));
    if (!state.models.length) {
      section.append(h('div', { class: 'card' },
        h('div', { class: 'empty-state' },
          h('div', { class: 'empty-title' }, '还没有启用的模型'),
          h('div', { class: 'empty-desc' }, '在上方选择服务商并配置 API key，然后从候选清单勾选模型启用。')),
      ));
      void enabledCount;
      modelsRoot.append(section);
      return;
    }
    const grid = h('div', { class: 'model-list-config' });
    for (const model of state.models) {
      const provider = providerForModel(model);
      grid.append(renderModelCard({
        model,
        provider,
        suspectedOffline: isSuspectedOffline(model),
        onToggleEnable: (m, next) => toggleEnable(m, next),
        onRetest: (m) => doRetest(m),
        onRepull: (m) => doRepull(m),
      }));
    }
    section.append(grid);
    modelsRoot.append(section);
  }

  function renderAll() {
    renderHeader();
    renderTemplates();
    renderModels();
  }

  renderAll();
  return null;
}
