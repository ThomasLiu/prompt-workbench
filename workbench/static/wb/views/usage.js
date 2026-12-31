// 使用历史与核算 `/usage`：总览卡 + 五维汇总 + 逐笔流水（全部只读）
import { api, errorMessage } from '../api.js';
import {
  h, btn, chip, clear, setPageTitle, errorState, emptyState, loadingBlock,
  fmtShort, fmtFull, fmtYuan, batchStatusChip, originChip, initiatorIsBot,
} from '../ui.js';
import { replaceUrl } from '../router.js';
import {
  loadFilterMeta, renderUsageFilterControls,
} from '../components/filters-bar.js';

const DIM_TABS = [
  ['by_model', '按模型'],
  ['by_prompt_version', '按提示词版本'],
  ['by_project_folder', '按项目文件夹'],
  ['by_initiator', '按发起方'],
  ['by_date', '按日期'],
];

function emptyQuery() {
  return { project: '', folder: '', model: '', by: '', from: '', to: '', status: '' };
}

function queryFrom(ctxQuery) {
  const q = emptyQuery();
  for (const k of Object.keys(q)) q[k] = ctxQuery[k] || '';
  return q;
}

function buildQueryString(q) {
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(q)) if (v) params.set(k, v);
  const qs = params.toString();
  return qs ? `/usage?${qs}` : '/usage';
}

function hasFilter(q) {
  return Object.values(q).some((v) => v);
}

export async function render(ctx) {
  const { container } = ctx;
  let alive = true;
  ctx.onCleanup(() => { alive = false; });

  const state = {
    query: queryFrom(ctx.query || {}),
    meta: { projects: [], models: [], initiators: ['主人'] },
    summary: null,
    ledger: [],
    ledgerTotal: 0,
    hasMore: false,
    loading: true,
    loadingMore: false,
    error: '',
    dimTab: 'by_model',
    failedRows: 0,
    uncertainRows: 0,
  };
  let requestSeq = 0;

  setPageTitle('使用历史');
  clear(container);
  container.append(loadingBlock('正在加载使用历史…'));

  try {
    state.meta = await loadFilterMeta();
  } catch { /* 元数据失败时用空列表 */ }
  if (!alive) return null;

  const page = h('div', { class: 'page usage-page' });
  const headerEl = h('div', { class: 'page-head' });
  const filtersRoot = h('div', {});
  const overviewRoot = h('div', {});
  const dimsRoot = h('div', {});
  const ledgerRoot = h('div', {});
  page.append(headerEl, filtersRoot, overviewRoot, dimsRoot, ledgerRoot);
  clear(container);
  container.append(page);

  function renderHeader() {
    clear(headerEl);
    headerEl.append(h('div', { class: 'page-head-main' },
      h('h1', { class: 'page-title lg' }, '使用历史'),
      h('div', { class: 'usage-desc', style: { marginTop: '6px' } },
        '每次生成提交为每个模型批次记 1 条流水：成功 = 单价 × 成功张数，失败计 0，结果不确定按预估记为「待核对」，无单价记录只计张数不计金额。流水不可修改或删除。'),
    ));
  }

  function rebuildFilters() {
    clear(filtersRoot);
    filtersRoot.append(renderUsageFilterControls({
      meta: state.meta, query: state.query,
      onChange: (patch) => applyQuery(patch), idPrefix: 'uf',
    }));
  }

  function applyQuery(patch) {
    const next = { ...state.query, ...patch };
    for (const k of Object.keys(next)) if (!next[k]) next[k] = '';
    state.query = next;
    replaceUrl(buildQueryString(state.query));
    rebuildFilters();
    loadAll();
  }

  function filterParams() {
    const p = {};
    for (const k of ['project', 'folder', 'model', 'by', 'from', 'to', 'status']) {
      if (state.query[k]) p[k] = state.query[k];
    }
    return p;
  }

  async function loadAll() {
    const seq = ++requestSeq;
    state.loading = true;
    state.loadingMore = false;
    state.error = '';
    renderOverview();
    renderDims();
    renderLedger();
    try {
      const params = filterParams();
      const [summaryRes, ledgerRes] = await Promise.all([
        api.get('/api/wb/usage/summary', { query: params }),
        api.get('/api/wb/usage/ledger', { query: { ...params, limit: 20, offset: 0 } }),
      ]);
      if (!alive || seq !== requestSeq) return;
      state.summary = summaryRes || null;
      state.ledger = (ledgerRes && Array.isArray(ledgerRes.items)) ? ledgerRes.items : [];
      state.ledgerTotal = (ledgerRes && typeof ledgerRes.total === 'number') ? ledgerRes.total : state.ledger.length;
      state.hasMore = !!(ledgerRes && ledgerRes.has_more);
      state.failedRows = 0;
      state.uncertainRows = 0;
      const totals = (summaryRes && summaryRes.totals) || {};
      if (totals.rows) {
        const statusFilter = params.status || '';
        const extraReqs = [];
        if (totals.failed_n === undefined && totals.failed_rows === undefined) {
          if (statusFilter === 'failed') state.failedRows = Number(totals.rows) || 0;
          else if (!statusFilter) {
            extraReqs.push(api.get('/api/wb/usage/ledger', { query: { ...params, status: 'failed', limit: 1 } })
              .then((r) => { state.failedRows = Number(r && r.total) || 0; }).catch(() => {}));
          }
        }
        if ((Number(totals.uncertain_cents) || 0) > 0
          && totals.uncertain_rows === undefined && totals.uncertain_n === undefined) {
          if (statusFilter === 'uncertain') state.uncertainRows = Number(totals.rows) || 0;
          else if (!statusFilter) {
            extraReqs.push(api.get('/api/wb/usage/ledger', { query: { ...params, status: 'uncertain', limit: 1 } })
              .then((r) => { state.uncertainRows = Number(r && r.total) || 0; }).catch(() => {}));
          }
        }
        if (extraReqs.length) await Promise.all(extraReqs);
      }
      state.loading = false;
    } catch (err) {
      if (!alive || seq !== requestSeq) return;
      state.loading = false;
      state.error = errorMessage(err);
    }
    renderOverview();
    renderDims();
    renderLedger();
  }

  async function loadMore() {
    if (state.loadingMore || !state.hasMore) return;
    // F-08：捕获当前筛选序号；切换筛选（loadAll 递增 requestSeq）后，旧响应一律丢弃
    const seq = requestSeq;
    state.loadingMore = true;
    renderLedger();
    try {
      const res = await api.get('/api/wb/usage/ledger', {
        query: { ...filterParams(), limit: 20, offset: state.ledger.length },
      });
      if (!alive || seq !== requestSeq) return;
      const seen = new Set(state.ledger.map((r) => r.id));
      for (const row of (res && res.items) || []) {
        if (!seen.has(row.id)) { seen.add(row.id); state.ledger.push(row); }
      }
      state.ledgerTotal = (res && typeof res.total === 'number') ? res.total : state.ledgerTotal;
      state.hasMore = !!(res && res.has_more);
    } catch (err) {
      if (!alive || seq !== requestSeq) return;
      // 保持已有数据
      void err;
    } finally {
      if (alive && seq === requestSeq) { state.loadingMore = false; renderLedger(); }
    }
  }

  function renderOverview() {
    clear(overviewRoot);
    if (state.error) return;
    if (state.loading && !state.summary) {
      overviewRoot.append(h('div', { class: 'overview-grid', 'aria-busy': 'true' },
        Array.from({ length: 4 }, () => h('div', { class: 'overview-card' },
          h('div', { class: 'skeleton skeleton-line', style: { width: '40%' } }),
          h('div', { class: 'skeleton skeleton-line', style: { width: '65%', height: '24px' } }),
          h('div', { class: 'skeleton skeleton-line', style: { width: '80%' } }),
        ))));
      return;
    }
    const totals = (state.summary && state.summary.totals) || { rows: 0, succeeded_n: 0, unpriced_n: 0, amount_cents: 0, uncertain_cents: 0 };
    const failedN = totals.failed_n ?? totals.failed_rows ?? state.failedRows ?? 0;
    const uncertainCount = totals.uncertain_rows ?? totals.uncertain_n ?? ((Number(totals.uncertain_cents) || 0) > 0 ? state.uncertainRows : undefined);
    const uncertainSub = (totals.uncertain_cents || 0) > 0
      ? (uncertainCount !== undefined
        ? `不确定 ${uncertainCount} 条，按预估记入`
        : '不确定项按预估记入')
      : '无待核对项';
    const cards = [
      ['合计金额', fmtYuan(totals.amount_cents ?? 0), '当前筛选范围内逐笔流水之和（不含未计价）'],
      ['张数合计', String(totals.requested_n ?? 0), `成功 ${totals.succeeded_n ?? 0} · 失败 ${failedN} · 未计价 ${totals.unpriced_n ?? 0}`],
      ['待核对金额', fmtYuan(totals.uncertain_cents ?? 0), uncertainSub],
      ['流水条数', String(totals.rows ?? 0), '逐笔记录'],
    ];
    const grid = h('div', { class: 'overview-grid' });
    for (const [label, value, sub] of cards) {
      grid.append(h('div', { class: 'overview-card' },
        h('div', { class: 'overview-label' }, label),
        h('div', { class: 'overview-value' }, value),
        h('div', { class: 'overview-sub' }, sub),
      ));
    }
    overviewRoot.append(grid);
  }

  function groupAmountText(g) {
    if (g.amount_cents === null || g.amount_cents === undefined) return '—';
    if (g.unpriced_n > 0 && Number(g.amount_cents) === 0) return '—';
    return fmtYuan(g.amount_cents);
  }

  function renderDims() {
    clear(dimsRoot);
    if (state.error) return;
    const summary = state.summary;
    if (state.loading && !summary) {
      dimsRoot.append(h('div', { class: 'skeleton skeleton-line', style: { width: '50%', height: '28px', marginTop: '12px' } }));
      return;
    }
    if (!summary) return;
    const totals = summary.totals || { rows: 0, requested_n: 0, succeeded_n: 0, unpriced_n: 0, amount_cents: 0 };
    if (!totals.rows) {
      if (hasFilter(state.query)) {
        dimsRoot.append(h('div', { class: 'usage-block' },
          h('div', { class: 'usage-empty-box' }, emptyState({
            title: '当前筛选条件下没有使用记录',
            desc: '试试放宽或清空筛选条件。',
            iconName: 'search',
            actions: [{ label: '清空筛选', onClick: () => applyQuery(emptyQuery()) }],
          }))));
      } else {
        dimsRoot.append(h('div', { class: 'usage-block' },
          h('div', { class: 'usage-empty-box' }, emptyState({
            title: '暂无使用记录',
            desc: '每次生成提交后，会在这里留下一条流水。',
            iconName: 'folder',
          }))));
      }
      return;
    }
    const block = h('div', { class: 'usage-block' });
    const tabs = h('div', { class: 'tabs usage-tabs', role: 'tablist', 'aria-label': '汇总维度' });
    for (const [key, label] of DIM_TABS) {
      tabs.append(h('button', {
        class: `tab${state.dimTab === key ? ' active' : ''}`, type: 'button', role: 'tab',
        'aria-selected': state.dimTab === key ? 'true' : 'false',
        onclick: () => { state.dimTab = key; renderDims(); },
      }, label));
    }
    block.append(h('div', { class: 'usage-block-head' }, h('h2', { class: 'usage-block-title' }, '维度汇总'), tabs));
    const rows = Array.isArray(summary[state.dimTab]) ? summary[state.dimTab] : [];
    const wrap = h('div', { class: 'table-wrap' });
    const table = h('table', { class: 'data-table' });
    table.append(h('thead', {}, h('tr', {},
      h('th', {}, '分组'), h('th', { class: 'num' }, '流水条数'), h('th', { class: 'num' }, '张数'),
      h('th', { class: 'num' }, '未计价张数'), h('th', { class: 'num' }, '金额'),
    )));
    const tbody = h('tbody', {});
    let sumAmount = 0;
    for (const g of rows) {
      if (g.amount_cents !== null && g.amount_cents !== undefined) sumAmount += Number(g.amount_cents) || 0;
      const amountText = groupAmountText(g);
      tbody.append(h('tr', {},
        h('td', {}, g.label || g.key || '—'),
        h('td', { class: 'num' }, String(g.rows ?? 0)),
        h('td', { class: 'num', title: `请求 ${g.requested_n ?? 0} 张` }, String(g.succeeded_n ?? 0)),
        h('td', { class: 'num' }, String(g.unpriced_n ?? 0)),
        h('td', { class: 'num' }, amountText),
      ));
    }
    const totalAmount = totals.amount_cents ?? 0;
    const diff = Number(totalAmount) - sumAmount;
    tbody.append(h('tr', { class: 'total-row' },
      h('td', {}, '合计'),
      h('td', { class: 'num' }, String(totals.rows ?? 0)),
      h('td', { class: 'num' }, String(totals.succeeded_n ?? 0)),
      h('td', { class: 'num' }, String(totals.unpriced_n ?? 0)),
      h('td', { class: 'num' }, fmtYuan(totalAmount)),
    ));
    table.append(tbody);
    wrap.append(table);
    block.append(wrap);
    block.append(h('div', { class: 'verify-line' },
      `合计 = 逐笔流水金额之和（差额 ${fmtYuan(diff)}）`));
    dimsRoot.append(block);
  }

  function ledgerRow(row) {
    const initiator = row.initiator || {};
    const prompt = row.prompt || {};
    const modelName = row.model_display_name || row.model_key || '模型';
    const isBot = initiatorIsBot(initiator) || initiator.type === 'bot';
    const status = row.status || '';
    const amount = row.amount_cents;
    const unpriced = amount === null || amount === undefined || row.amount_kind === 'unpriced';
    const uncertain = !!row.uncertain_mark || status === 'uncertain';
    const folderLink = row.project && row.folder
      ? h('a', { href: `/p/${row.project.id}/f/${row.folder.id}`, 'data-link': '' },
        `${row.project.name} / ${row.folder.name}`)
      : chip('未归类', 'warn');
    const versionChip = prompt.source === 'bot_draft' || prompt.version_key === 'bot_draft' || /bot\s*草稿/i.test(prompt.version_label || '')
      ? chip('bot 草稿', 'warn')
      : chip(prompt.version_label || prompt.version_key || '未记录', 'accent');
    const amountCell = h('td', { class: 'num' });
    if (unpriced) {
      amountCell.append('—', h('span', { class: 'cell-sub' }, '未计价'));
    } else {
      amountCell.append(fmtYuan(amount));
      if (uncertain) amountCell.append(' ', chip('待核对', 'warn'));
    }
    const statusChip = status === 'uncertain' ? chip('不确定', 'warn') : batchStatusChip(status);
    const sourceCell = h('td', {},
      originChip(row.origin_type || 'first'),
      row.source_image_id ? h('div', { class: 'cell-sub' },
        h('a', { href: `/i/${row.source_image_id}`, 'data-link': '' }, `来源图 #${row.source_image_id}`)) : null,
    );
    const ops = h('td', {});
    const opsBox = h('div', { class: 'cell-actions' });
    if (row.project_id && row.folder_id) {
      opsBox.append(h('a', {
        href: `/p/${row.project_id}/f/${row.folder_id}#group-${row.group_id}`,
        'data-link': '', class: 'small',
      }, '查看批次'));
    }
    const imageId = (Array.isArray(row.image_ids) && row.image_ids[0]) || row.first_image_id || row.image_id;
    if (imageId) {
      opsBox.append(h('a', { href: `/i/${imageId}`, 'data-link': '', class: 'small' }, '查看图片'));
    }
    if (!opsBox.childNodes.length) opsBox.append(h('span', { class: 'muted small' }, '—'));
    ops.append(opsBox);

    return h('tr', { dataset: { ledgerId: String(row.id ?? '') } },
      h('td', { title: fmtFull(row.created_at || '') }, fmtShort(row.created_at)),
      h('td', {}, isBot ? chip(`发起方：${initiator.name || 'bot'}`, 'bot') : '主人'),
      h('td', {}, folderLink),
      h('td', {}, versionChip),
      h('td', {}, modelName),
      h('td', { class: 'num' }, `${row.requested_n ?? 0} / ${row.succeeded_n ?? 0}`),
      h('td', { class: 'num' }, row.unit_price_cents === null || row.unit_price_cents === undefined ? '无单价记录' : fmtYuan(row.unit_price_cents)),
      amountCell,
      h('td', {}, statusChip),
      sourceCell,
      ops,
    );
  }

  function renderLedger() {
    clear(ledgerRoot);
    if (state.error) {
      ledgerRoot.append(errorState({
        title: `使用历史加载失败：${state.error}`,
        onRetry: () => loadAll(),
      }));
      return;
    }
    const block = h('div', { class: 'usage-block' });
    block.append(h('div', { class: 'usage-block-head' },
      h('h2', { class: 'usage-block-title' }, '逐笔流水'),
    ));
    if (state.loading && !state.ledger.length) {
      block.append(h('div', { class: 'skeleton skeleton-card' }));
      ledgerRoot.append(block);
      return;
    }
    if (state.summary && state.summary.totals && !state.summary.totals.rows) {
      return;
    }
    if (!state.ledger.length) {
      block.append(h('div', { class: 'usage-empty-box' }, emptyState({
        title: '暂无使用记录',
        desc: '每次生成提交后，会在这里留下一条流水。',
        iconName: 'folder',
      })));
      ledgerRoot.append(block);
      return;
    }
    const wrap = h('div', { class: 'table-wrap' });
    const table = h('table', { class: 'data-table' });
    table.append(h('thead', {}, h('tr', {},
      h('th', {}, '时间'), h('th', {}, '发起方'), h('th', {}, '项目 / 文件夹'), h('th', {}, '提示词版本'),
      h('th', {}, '模型'), h('th', { class: 'num' }, '张数（请求 / 成功）'), h('th', { class: 'num' }, '单价'),
      h('th', { class: 'num' }, '金额'), h('th', {}, '状态'), h('th', {}, '来源'), h('th', {}, '操作'),
    )));
    const tbody = h('tbody', {});
    for (const row of state.ledger) tbody.append(ledgerRow(row));
    table.append(tbody);
    wrap.append(table);
    block.append(wrap, h('div', { class: 'ledger-toolbar', style: { marginTop: '6px' } },
      h('span', { class: 'ledger-loaded' }, `已显示 ${state.ledger.length} / ${state.ledgerTotal} 条`),
      state.hasMore
        ? btn(state.loadingMore ? '加载中…' : '加载更多', {
          kind: 'secondary', size: 'sm', busy: state.loadingMore, disabled: state.loadingMore,
          onClick: () => loadMore(),
        })
        : null,
    ));
    ledgerRoot.append(block);
  }

  renderHeader();
  rebuildFilters();
  await loadAll();
  return null;
}
