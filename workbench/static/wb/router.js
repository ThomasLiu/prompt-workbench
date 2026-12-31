// History API 路由表、导航与链接拦截
import { closeMenu } from './ui.js';

let handler = null;

export function parseRoute(loc = window.location) {
  const pathname = (loc.pathname || '/').replace(/\/+$/, '') || '/';
  const query = {};
  const params = new URLSearchParams(loc.search || '');
  for (const [k, v] of params.entries()) query[k] = v;
  const hash = loc.hash || '';
  const base = { pathname, query, hash, rawSearch: loc.search || '' };

  if (pathname === '/' && hash.startsWith('#/')) {
    return { ...base, name: 'not-found', params: {}, meta: { legacyHash: true } };
  }
  if (pathname === '/') return { ...base, name: 'home', params: {} };
  if (pathname === '/compare') return { ...base, name: 'compare', params: {} };
  if (pathname === '/search') return { ...base, name: 'search', params: {} };
  if (pathname === '/images') return { ...base, name: 'images', params: {} };
  if (pathname === '/review') return { ...base, name: 'review', params: {} };
  if (pathname === '/usage') return { ...base, name: 'usage', params: {} };
  if (pathname === '/settings/local') return { ...base, name: 'settings', params: {} };
  if (pathname === '/config/providers') return { ...base, name: 'config', params: {} };
  if (pathname === '/config') return { ...base, name: 'config', params: {}, meta: { redirectFrom: '/config' } };

  let m = /^\/p\/([^/]+)\/f\/([^/]+)\/i\/([^/]+)$/.exec(pathname);
  if (m) {
    return {
      ...base, name: 'image', meta: { withContext: true },
      params: { projectId: m[1], folderId: m[2], imageId: m[3] },
    };
  }
  m = /^\/p\/([^/]+)\/f\/([^/]+)$/.exec(pathname);
  if (m) return { ...base, name: 'folder', params: { projectId: m[1], folderId: m[2] } };
  m = /^\/p\/([^/]+)$/.exec(pathname);
  if (m) return { ...base, name: 'project', params: { projectId: m[1] } };
  m = /^\/i\/([^/]+)$/.exec(pathname);
  if (m) return { ...base, name: 'image', params: { imageId: m[1] }, meta: { withContext: false } };
  return { ...base, name: 'not-found', params: {} };
}

export function navigate(url, { replace = false, silent = false } = {}) {
  let target;
  try { target = new URL(url, window.location.origin); } catch { return; }
  if (target.origin !== window.location.origin) {
    window.location.href = target.href;
    return;
  }
  const next = target.pathname + target.search + target.hash;
  const current = window.location.pathname + window.location.search + window.location.hash;
  closeMenu();
  if (next === current && !replace) {
    if (handler) handler(parseRoute());
    return;
  }
  if (replace) window.history.replaceState({}, '', next);
  else window.history.pushState({}, '', next);
  if (!silent && handler) handler(parseRoute());
}

export function replaceUrl(path) {
  const current = window.location.pathname + window.location.search;
  if (current === path) return;
  window.history.replaceState({}, '', path);
}

export function setQueryParams(path, query, { replace = true } = {}) {
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(query || {})) {
    if (v === undefined || v === null || v === '') continue;
    params.set(k, String(v));
  }
  const qs = params.toString();
  const full = qs ? `${path}?${qs}` : path;
  if (replace) replaceUrl(full);
  else navigate(full);
  return full;
}

export function initRouter(onRoute) {
  handler = onRoute;
  window.addEventListener('popstate', () => { closeMenu(); if (handler) handler(parseRoute()); });
  document.addEventListener('click', (e) => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const anchor = e.target && e.target.closest ? e.target.closest('a') : null;
    if (!anchor) return;
    if (anchor.target === '_blank' || anchor.hasAttribute('data-native') || anchor.hasAttribute('download')) return;
    const href = anchor.getAttribute('href');
    if (!href || href.startsWith('#') || href.startsWith('mailto:') || href.startsWith('tel:')) return;
    const internal = anchor.hasAttribute('data-link') || (href.startsWith('/') && !href.startsWith('//'));
    if (!internal) return;
    let url;
    try { url = new URL(href, window.location.origin); } catch { return; }
    if (url.origin !== window.location.origin) return;
    e.preventDefault();
    navigate(url.pathname + url.search + url.hash);
  });
}

export function currentUrlString() {
  return window.location.pathname + window.location.search;
}
