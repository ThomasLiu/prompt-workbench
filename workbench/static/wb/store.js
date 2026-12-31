// 轻量状态：对比篮、待主人看计数、最近文件夹与事件总线
import { api } from './api.js';

const COMPARE_KEY = 'wb.compare';
const RECENT_KEY = 'wb.recent_folder';

const listeners = new Map();
let reviewCount = null;

export function on(event, fn) {
  if (!listeners.has(event)) listeners.set(event, new Set());
  listeners.get(event).add(fn);
  return () => {
    const set = listeners.get(event);
    if (set) set.delete(fn);
  };
}

export function emit(event, payload) {
  const set = listeners.get(event);
  if (!set) return;
  for (const fn of Array.from(set)) {
    try { fn(payload); } catch (e) { console.error(e); }
  }
}

function normalizeIds(ids) {
  const out = [];
  const seen = new Set();
  for (const raw of ids || []) {
    const n = Number(raw);
    if (!Number.isInteger(n) || n <= 0 || seen.has(n)) continue;
    seen.add(n);
    out.push(n);
  }
  return out;
}

export function getCompareIds() {
  try {
    const raw = sessionStorage.getItem(COMPARE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return normalizeIds(Array.isArray(parsed) ? parsed : []);
  } catch {
    return [];
  }
}

export function setCompareIds(ids, { silent = false } = {}) {
  const normalized = normalizeIds(ids);
  try { sessionStorage.setItem(COMPARE_KEY, JSON.stringify(normalized)); } catch { /* ignore */ }
  if (!silent) emit('compare', normalized);
  return normalized;
}

export function addCompare(id) {
  const ids = getCompareIds();
  const n = Number(id);
  if (!Number.isInteger(n) || n <= 0 || ids.includes(n)) return ids;
  return setCompareIds([...ids, n]);
}

export function removeCompare(id) {
  const n = Number(id);
  return setCompareIds(getCompareIds().filter((x) => x !== n));
}

export function toggleCompare(id) {
  const n = Number(id);
  const ids = getCompareIds();
  if (ids.includes(n)) return setCompareIds(ids.filter((x) => x !== n));
  return setCompareIds([...ids, n]);
}

export function clearCompare() {
  return setCompareIds([]);
}

export function compareCount() {
  return getCompareIds().length;
}

export function getRecentFolder() {
  try {
    const raw = localStorage.getItem(RECENT_KEY);
    if (!raw) return null;
    const data = JSON.parse(raw);
    if (!data || !Number.isInteger(Number(data.projectId)) || !Number.isInteger(Number(data.folderId))) return null;
    return { projectId: Number(data.projectId), folderId: Number(data.folderId), name: typeof data.name === 'string' ? data.name : '' };
  } catch {
    return null;
  }
}

export function setRecentFolder(projectId, folderId, name = '') {
  const pid = Number(projectId);
  const fid = Number(folderId);
  if (!Number.isInteger(pid) || !Number.isInteger(fid) || pid <= 0 || fid <= 0) return;
  try { localStorage.setItem(RECENT_KEY, JSON.stringify({ projectId: pid, folderId: fid, name })); } catch { /* ignore */ }
}

export function clearRecentFolder() {
  try { localStorage.removeItem(RECENT_KEY); } catch { /* ignore */ }
}

export function getReviewCount() {
  return reviewCount;
}

export function setReviewCount(total) {
  const n = Math.max(0, Number(total) || 0);
  if (reviewCount === n) return;
  reviewCount = n;
  emit('review', n);
}

export async function refreshReviewCount() {
  try {
    const data = await api.get('/api/wb/review/pending');
    setReviewCount(data && typeof data.total === 'number' ? data.total : 0);
    return data;
  } catch {
    return null;
  }
}

export function refreshNav() {
  emit('nav:refresh');
}

export function onImagesChanged() {
  emit('images:changed');
}
