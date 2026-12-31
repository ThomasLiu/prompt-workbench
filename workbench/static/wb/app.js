// 启动：顶栏（搜索框/待主人看角标/导航）、左导航、路由渲染与全局轮询
import { api } from './api.js';
import {
  h, btn, icon, clear, setPageTitle, openMenu, closeMenu, toast, errorState,
} from './ui.js';
import { parseRoute, initRouter, navigate, replaceUrl } from './router.js';
import * as store from './store.js';
import * as homeView from './views/home.js';
import * as projectView from './views/project.js';
import * as folderView from './views/folder.js';
import * as imageDetailView from './views/image-detail.js';
import * as compareView from './views/compare.js';
import * as searchView from './views/search.js';
import * as imagesView from './views/images.js';
import * as reviewView from './views/review.js';
import * as usageView from './views/usage.js';
import * as settingsView from './views/settings.js';
import * as configView from './views/config.js';
import * as notFoundView from './views/not-found.js';
import { openNameDialog, deleteFolderFlow, deleteProjectFlow } from './components/entity-dialogs.js';

const VIEWS = {
  home: homeView,
  project: projectView,
  folder: folderView,
  image: imageDetailView,
  compare: compareView,
  search: searchView,
  images: imagesView,
  review: reviewView,
  usage: usageView,
  settings: settingsView,
  config: configView,
  'not-found': notFoundView,
};

let currentRoute = null;
let currentCleanup = null;
let renderSeq = 0;
let navSeq = 0;
let navProjects = [];
let navUnclassified = 0;
let navLoading = true;
let navError = '';
let drawerOpen = false;
const collapsedProjects = new Set();

// 顶栏元素引用
const refs = {
  topbar: null,
  backBtn: null,
  searchForm: null,
  searchInput: null,
  mobileSearch: null,
  mobileInput: null,
  navLinks: new Map(),
  reviewLink: null,
  compareChip: null,
  moreBtn: null,
  searchToggle: null,
  navToggle: null,
  sidenav: null,
  scrim: null,
};

function normalizeRoute(route) {
  if (route.name === 'config' && route.meta && route.meta.redirectFrom) {
    replaceUrl('/config/providers');
    return parseRoute();
  }
  if (route.name === 'search' && !route.query.q) {
    replaceUrl('/images' + (route.rawSearch || ''));
    return parseRoute();
  }
  if (route.name === 'images' && route.query.q) {
    replaceUrl('/search' + (route.rawSearch || ''));
    return parseRoute();
  }
  return route;
}

/* ------------------------------ 顶栏 ------------------------------ */

function updateReviewBadge() {
  const link = refs.reviewLink;
  if (!link) return;
  const n = store.getReviewCount();
  clear(link);
  link.append('待主人看');
  if (typeof n === 'number' && n > 0) {
    link.append(h('span', { class: 'badge badge-warn' }, n > 99 ? '99+' : String(n)));
  }
  link.setAttribute('aria-label', typeof n === 'number' && n > 0 ? `待主人看，${n} 张待看` : '待主人看');
}

function updateCompareChip() {
  const chipEl = refs.compareChip;
  if (!chipEl) return;
  const ids = store.getCompareIds();
  chipEl.hidden = ids.length === 0;
  chipEl.textContent = `对比（${ids.length}）`;
  const disabled = ids.length < 2;
  chipEl.setAttribute('aria-disabled', disabled ? 'true' : 'false');
  chipEl.title = disabled ? '至少选择 2 张才能对比' : '';
}

function updateTopbarActive(route) {
  let active = '';
  if (route) {
    if (route.name === 'review') active = 'review';
    else if (route.name === 'usage') active = 'usage';
    else if (route.name === 'settings') active = 'settings';
    else if (route.name === 'config') active = 'config';
    else if (route.name === 'images' || route.name === 'search') active = 'images';
    else if (route.name === 'compare') active = 'compare';
  }
  for (const [key, el] of refs.navLinks) {
    el.classList.toggle('active', key === active);
    if (key === active) el.setAttribute('aria-current', 'page'); else el.removeAttribute('aria-current');
  }
  if (refs.backBtn) refs.backBtn.hidden = !(route && route.name === 'compare');
  if (refs.searchInput) refs.searchInput.value = (route && (route.name === 'search' || route.name === 'images')) ? (route.query.q || '') : '';
  if (refs.mobileInput) refs.mobileInput.value = (route && (route.name === 'search' || route.name === 'images')) ? (route.query.q || '') : '';
  const app = document.getElementById('app');
  app.classList.toggle('compare-mode', !!(route && route.name === 'compare'));
}

function submitTopSearch(value) {
  const q = String(value || '').trim();
  if (q) navigate(`/search?q=${encodeURIComponent(q)}`);
  else navigate('/images');
}

function buildTopbar() {
  const topbar = document.getElementById('topbar');
  refs.topbar = topbar;
  clear(topbar);

  refs.navToggle = h('button', {
    class: 'nav-toggle btn btn-ghost btn-icon', type: 'button', 'aria-label': '打开导航',
    'aria-controls': 'sidenav', 'aria-expanded': 'false',
    onclick: () => toggleDrawer(),
  }, icon('menu', 18));

  refs.backBtn = h('button', {
    class: 'topbar-back', type: 'button', 'aria-label': '返回', title: '返回',
    hidden: true,
    onclick: () => { if (window.history.length > 1) window.history.back(); else navigate('/'); },
  }, icon('back', 16));

  refs.searchInput = h('input', {
    class: 'input', type: 'search', placeholder: '搜索图片、提示词、批注…',
    'aria-label': '全局搜索', autocomplete: 'off',
  });
  refs.searchForm = h('form', {
    class: 'topbar-search', role: 'search',
    onsubmit: (e) => { e.preventDefault(); submitTopSearch(refs.searchInput.value); },
  },
  h('span', { class: 'topbar-search-icon' }, icon('search', 16)),
  refs.searchInput,
  );

  refs.reviewLink = h('a', { class: 'topbar-link', href: '/review', 'data-link': '', 'aria-label': '待主人看' }, '待主人看');
  refs.navLinks.set('review', refs.reviewLink);

  const mkLink = (key, href, label) => {
    const a = h('a', { class: 'topbar-link', href, 'data-link': '' }, label);
    refs.navLinks.set(key, a);
    return a;
  };
  const imagesLink = mkLink('images', '/images', '全部图片');
  const usageLink = mkLink('usage', '/usage', '使用历史');
  const configLink = mkLink('config', '/config/providers', '系统配置');
  const settingsLink = mkLink('settings', '/settings/local', '本机设置');

  refs.compareChip = h('button', {
    class: 'topbar-link topbar-compare', type: 'button', hidden: true,
    onclick: () => {
      const ids = store.getCompareIds();
      if (ids.length < 2) return;
      navigate(`/compare?images=${ids.join(',')}`);
    },
  }, '对比（0）');
  refs.navLinks.set('compare', refs.compareChip);

  refs.searchToggle = h('button', {
    class: 'topbar-search-toggle btn btn-ghost btn-icon', type: 'button', 'aria-label': '搜索',
    onclick: () => toggleMobileSearch(),
  }, icon('search', 18));

  refs.moreBtn = h('button', {
    class: 'topbar-more btn btn-ghost btn-icon', type: 'button', 'aria-label': '更多导航',
    'aria-haspopup': 'menu',
    onclick: () => {
      const n = store.getReviewCount();
      const ids = store.getCompareIds();
      openMenu(refs.moreBtn, [
        { label: n > 0 ? `待主人看（${n}）` : '待主人看', onClick: () => navigate('/review') },
        { label: '全部图片', onClick: () => navigate('/images') },
        { label: '使用历史', onClick: () => navigate('/usage') },
        { label: '系统配置', onClick: () => navigate('/config/providers') },
        { label: '本机设置', onClick: () => navigate('/settings/local') },
        {
          label: `对比（${ids.length}）`, disabled: ids.length < 2,
          onClick: () => { if (ids.length >= 2) navigate(`/compare?images=${ids.join(',')}`); },
        },
      ], { label: '更多导航' });
    },
  }, icon('more', 18));

  topbar.append(
    refs.navToggle,
    h('div', { style: { display: 'flex', alignItems: 'center', gap: '6px', flex: 'none' } },
      h('a', { class: 'brand', href: '/', 'data-link': '' }, '提示词工作台'),
      refs.backBtn,
    ),
    refs.searchForm,
    refs.searchToggle,
    h('nav', { class: 'topbar-nav', 'aria-label': '主导航' },
      refs.reviewLink, imagesLink, usageLink, configLink, settingsLink, refs.compareChip),
    refs.moreBtn,
  );

  // 移动端搜索行
  refs.mobileSearch = document.getElementById('mobile-search');
  refs.mobileInput = h('input', {
    class: 'input', type: 'search', placeholder: '搜索图片、提示词、批注…',
    'aria-label': '全局搜索', autocomplete: 'off',
  });
  clear(refs.mobileSearch);
  refs.mobileSearch.append(h('form', {
    class: 'form-row',
    onsubmit: (e) => {
      e.preventDefault();
      const val = refs.mobileInput.value;
      hideMobileSearch();
      submitTopSearch(val);
    },
  }, refs.mobileInput, btn('搜索', { kind: 'primary', size: 'sm', type: 'submit' })));
  refs.mobileInput.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') hideMobileSearch();
  });

  updateReviewBadge();
  updateCompareChip();
}

function toggleMobileSearch() {
  if (!refs.mobileSearch) return;
  const show = refs.mobileSearch.hidden;
  refs.mobileSearch.hidden = !show;
  refs.searchToggle.setAttribute('aria-expanded', show ? 'true' : 'false');
  if (show) setTimeout(() => refs.mobileInput && refs.mobileInput.focus(), 0);
}

function hideMobileSearch() {
  if (!refs.mobileSearch) return;
  refs.mobileSearch.hidden = true;
  refs.searchToggle.setAttribute('aria-expanded', 'false');
}

function syncTopSearch(q) {
  if (refs.searchInput) refs.searchInput.value = q || '';
  if (refs.mobileInput) refs.mobileInput.value = q || '';
}

/* ------------------------------ 左导航与抽屉 ------------------------------ */

function setDrawer(open) {
  drawerOpen = open;
  const app = document.getElementById('app');
  app.classList.toggle('nav-open', open);
  if (refs.navToggle) refs.navToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
  if (refs.scrim) refs.scrim.hidden = !open;
  const nav = refs.sidenav;
  if (nav) {
    if (open) {
      nav.setAttribute('role', 'dialog');
      nav.setAttribute('aria-modal', 'true');
      const first = nav.querySelector('a, button');
      if (first) setTimeout(() => first.focus(), 0);
    } else {
      nav.removeAttribute('role');
      nav.removeAttribute('aria-modal');
      nav.setAttribute('aria-label', '项目与文件夹');
    }
  }
}

function toggleDrawer() { setDrawer(!drawerOpen); }
function closeDrawer() { if (drawerOpen) setDrawer(false); }

function renderSidenav() {
  const nav = refs.sidenav;
  if (!nav) return;
  clear(nav);
  const head = h('div', { class: 'sidenav-head' },
    h('span', { class: 'sidenav-section-title' }, '项目'),
    btn('＋ 新建', {
      kind: 'secondary', size: 'sm', title: '新建项目', ariaLabel: '新建项目',
      onClick: () => openNameDialog({
        kind: 'project', mode: 'create',
        onDone: (project) => { store.refreshNav(); navigate(`/p/${project.id}`); },
      }),
    }),
  );
  nav.append(head);

  if (navLoading && !navProjects.length) {
    for (let i = 0; i < 4; i += 1) {
      nav.append(h('div', { class: 'skeleton skeleton-line', style: { height: '28px', margin: '4px 6px' }, 'aria-hidden': 'true' }));
    }
    return;
  }
  if (navError && !navProjects.length) {
    nav.append(errorState({
      title: '项目列表加载失败', message: navError,
      onRetry: () => refreshNavData(),
    }));
    nav.append(h('div', { class: 'sidenav-foot' }, h('a', {
      class: 'nav-item', href: '/images?tag=unclassified', 'data-link': '',
    }, h('span', { class: 'nav-name' }, '未归类图片'))));
    return;
  }
  if (!navProjects.length) {
    nav.append(h('div', { class: 'sidenav-empty' },
      h('div', {}, '还没有项目'),
      btn('＋ 新建项目', {
        kind: 'secondary', size: 'sm',
        onClick: () => openNameDialog({
          kind: 'project', mode: 'create',
          onDone: (project) => { store.refreshNav(); navigate(`/p/${project.id}`); },
        }),
      }),
    ));
  } else {
    for (const project of navProjects) {
      const collapsed = collapsedProjects.has(project.id);
      const isProjectActive = currentRoute && currentRoute.name === 'project' && String(currentRoute.params.projectId) === String(project.id);
      const toggleBtn = h('button', {
        class: 'nav-more-btn', type: 'button', style: { width: '22px' },
        'aria-label': collapsed ? `展开项目：${project.name}` : `折叠项目：${project.name}`,
        onclick: (e) => {
          e.stopPropagation();
          if (collapsed) collapsedProjects.delete(project.id); else collapsedProjects.add(project.id);
          renderSidenav();
        },
      }, h('span', { 'aria-hidden': 'true', style: { fontSize: '11px' } }, collapsed ? '▸' : '▾'));
      const nameLink = h('a', {
        class: `nav-project-name${isProjectActive ? ' active' : ''}`,
        href: `/p/${project.id}`, 'data-link': '', title: project.name,
      }, h('span', { class: 'nav-name', style: { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, project.name));
      const menuBtn = h('button', {
        class: 'nav-more-btn', type: 'button', 'aria-label': `项目操作：${project.name}`, 'aria-haspopup': 'menu',
        onclick: (e) => {
          e.stopPropagation();
          openMenu(menuBtn, [
            {
              label: '新建文件夹',
              onClick: () => openNameDialog({
                kind: 'folder', mode: 'create', projectId: project.id,
                onDone: (folder) => { store.refreshNav(); navigate(`/p/${project.id}/f/${folder.id}`); },
              }),
            },
            {
              label: '重命名',
              onClick: () => openNameDialog({
                kind: 'project', mode: 'rename', initial: project.name, projectId: project.id,
                onDone: () => {
                  store.refreshNav();
                  if (currentRoute && String(currentRoute.params.projectId) === String(project.id)) handleRoute(parseRoute());
                },
              }),
            },
            {
              label: '删除', danger: true,
              onClick: () => deleteProjectFlow(project, {
                folderCount: project.folders.length,
                onDone: () => {
                  store.refreshNav();
                  if (currentRoute && String(currentRoute.params.projectId) === String(project.id)) navigate('/');
                },
              }),
            },
          ], { label: `项目操作：${project.name}` });
        },
      }, icon('more', 14));
      const row = h('div', { class: 'nav-project-row' }, toggleBtn, nameLink, menuBtn);
      const block = h('div', { class: 'nav-project' }, row);
      if (!collapsed) {
        const foldersBox = h('div', { class: 'nav-folders' });
        if (!project.folders.length) {
          foldersBox.append(h('div', { class: 'sidenav-empty', style: { padding: '4px 6px', fontSize: '12px' } }, '还没有文件夹'));
        }
        for (const folder of project.folders) {
          const active = currentRoute
            && String(currentRoute.params.folderId || '') === String(folder.id)
            && (currentRoute.name === 'folder' || currentRoute.name === 'image');
          const fLink = h('a', {
            class: `nav-item${active ? ' active' : ''}`,
            href: `/p/${project.id}/f/${folder.id}`, 'data-link': '', title: folder.name,
            'aria-current': active ? 'page' : undefined,
          },
          h('span', { class: 'nav-name' }, folder.name),
          h('span', { class: 'nav-count' }, String((folder.counts && folder.counts.images) || 0)));
          const fMenu = h('button', {
            class: 'nav-more-btn', type: 'button', 'aria-label': `文件夹操作：${folder.name}`, 'aria-haspopup': 'menu',
            onclick: (e) => {
              e.stopPropagation();
              openMenu(fMenu, [
                {
                  label: '重命名',
                  onClick: () => openNameDialog({
                    kind: 'folder', mode: 'rename', initial: folder.name, projectId: folder.id,
                    onDone: () => {
                      store.refreshNav();
                      if (currentRoute && String(currentRoute.params.folderId) === String(folder.id)) handleRoute(parseRoute());
                    },
                  }),
                },
                {
                  label: '删除', danger: true,
                  onClick: () => deleteFolderFlow(folder, {
                    onDone: () => {
                      store.refreshNav();
                      if (currentRoute && String(currentRoute.params.folderId) === String(folder.id)) navigate(`/p/${project.id}`);
                    },
                  }),
                },
              ], { label: `文件夹操作：${folder.name}` });
            },
          }, icon('more', 14));
          foldersBox.append(h('div', { style: { display: 'flex', alignItems: 'center', gap: '2px' } }, fLink, fMenu));
        }
        block.append(foldersBox);
      }
      nav.append(block);
    }
  }

  nav.append(h('div', { class: 'sidenav-divider' }));
  const unclassifiedActive = currentRoute && currentRoute.name === 'images'
    && String(currentRoute.query.tag || '').split(',').includes('unclassified');
  nav.append(h('div', { class: 'sidenav-foot' },
    h('a', {
      class: `nav-item${unclassifiedActive ? ' active' : ''}`,
      href: '/images?tag=unclassified', 'data-link': '',
    },
    h('span', { class: 'nav-name' }, '未归类图片'),
    h('span', { class: 'nav-count' }, String(navUnclassified))),
  ));
}

async function refreshNavData() {
  const seq = ++navSeq;
  navLoading = true;
  navError = '';
  if (!navProjects.length) renderSidenav();
  try {
    const res = await api.get('/api/wb/projects');
    const projects = (res && res.items) || [];
    const details = await Promise.all(projects.map(async (p) => {
      try {
        const d = await api.get(`/api/wb/projects/${p.id}`);
        return { id: p.id, name: p.name, folders: (d && d.folders) || [], counts: p.counts || {} };
      } catch {
        return { id: p.id, name: p.name, folders: [], counts: p.counts || {} };
      }
    }));
    let unclassified = 0;
    try {
      const r = await api.get('/api/wb/images', { query: { tag: 'unclassified', limit: 1 } });
      unclassified = (r && typeof r.total === 'number') ? r.total : 0;
    } catch { /* ignore */ }
    if (seq !== navSeq) return;
    navProjects = details;
    navUnclassified = unclassified;
    navLoading = false;
    navError = '';
    renderSidenav();
  } catch (err) {
    if (seq !== navSeq) return;
    navLoading = false;
    navError = (err && err.message) || '加载失败';
    renderSidenav();
  }
}

/* ------------------------------ 路由渲染 ------------------------------ */

async function handleRoute(rawRoute) {
  let route = normalizeRoute(rawRoute || parseRoute());
  currentRoute = route;
  const seq = ++renderSeq;

  if (currentCleanup) {
    try { currentCleanup(); } catch (e) { console.error(e); }
    currentCleanup = null;
  }
  closeMenu();
  closeDrawer();
  updateTopbarActive(route);
  renderSidenav();

  const main = document.getElementById('main');
  const disposers = [];
  let alive = true;
  const ctx = {
    container: main,
    route,
    params: route.params || {},
    query: route.query || {},
    disposers,
    track(fn) { if (typeof fn === 'function') disposers.push(fn); },
    onCleanup(fn) { if (typeof fn === 'function') disposers.push(fn); },
    isAlive: () => alive && seq === renderSeq,
    reload: () => handleRoute(parseRoute()),
    navigate,
    replace: replaceUrl,
  };
  currentCleanup = () => {
    alive = false;
    for (const d of disposers) {
      try { d(); } catch (e) { console.error(e); }
    }
    disposers.length = 0;
  };

  const mod = VIEWS[route.name] || VIEWS['not-found'];
  window.scrollTo(0, 0);
  try {
    if (typeof mod.render === 'function') await mod.render(ctx);
  } catch (err) {
    if (seq !== renderSeq) return;
    console.error(err);
    clear(main);
    main.append(errorState({
      title: '页面加载失败',
      message: (err && err.message) || '未知错误',
      onRetry: () => handleRoute(parseRoute()),
    }));
    setPageTitle('页面加载失败');
  }
  if (seq !== renderSeq) return;
  // 待主人看角标低频刷新（路由切换时）
  store.refreshReviewCount();
}

/* ------------------------------ 初始化 ------------------------------ */

function setupGlobalListeners() {
  initRouter((route) => { handleRoute(route); });

  store.on('review', updateReviewBadge);
  store.on('compare', updateCompareChip);
  store.on('nav:refresh', () => { refreshNavData(); });

  window.addEventListener('wb:search-q', (e) => {
    const q = e && e.detail ? e.detail.q : '';
    syncTopSearch(q);
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (drawerOpen) { closeDrawer(); if (refs.navToggle) refs.navToggle.focus(); }
      if (refs.mobileSearch && !refs.mobileSearch.hidden) { hideMobileSearch(); if (refs.searchToggle) refs.searchToggle.focus(); }
    }
  });

  const scrim = document.getElementById('nav-scrim');
  if (scrim) scrim.addEventListener('click', () => closeDrawer());

  // 15s 低频刷新待主人看角标（页面可见时）
  setInterval(() => {
    if (!document.hidden) store.refreshReviewCount();
  }, 15000);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) store.refreshReviewCount();
  });
}

function init() {
  buildTopbar();
  refs.sidenav = document.getElementById('sidenav');
  refs.scrim = document.getElementById('nav-scrim');
  if (refs.sidenav) refs.sidenav.setAttribute('role', 'navigation');
  setupGlobalListeners();
  renderSidenav();
  store.refreshReviewCount();
  refreshNavData();
  handleRoute(parseRoute());
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
