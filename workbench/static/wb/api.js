// 接口封装：自动带写请求头、统一错误体、文件下载

export class ApiError extends Error {
  constructor(message, { status = 0, code = '', details = null, body = null } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.details = details;
    this.body = body;
  }
}

function buildUrl(path, query) {
  if (!query) return path;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === '') continue;
    params.set(key, String(value));
  }
  const qs = params.toString();
  if (!qs) return path;
  return path + (path.includes('?') ? '&' : '?') + qs;
}

function messageFromBody(data, status) {
  if (data && typeof data === 'object') {
    const err = data.error || data;
    if (err && typeof err.message === 'string' && err.message) return err.message;
    if (typeof data.detail === 'string' && data.detail) return data.detail;
    if (Array.isArray(data.detail) && data.detail.length) {
      return data.detail.map((d) => (d && d.msg) || JSON.stringify(d)).join('；');
    }
  }
  if (typeof data === 'string' && data.trim()) return data.trim().slice(0, 200);
  return `请求失败（HTTP ${status}）`;
}

function makeError(status, data) {
  const error = data && typeof data === 'object' && data.error && typeof data.error === 'object' ? data.error : {};
  return new ApiError(messageFromBody(data, status), {
    status,
    code: typeof error.code === 'string' ? error.code : '',
    details: error.details ?? null,
    body: data,
  });
}

async function request(method, path, { body, query, headers = {}, signal } = {}) {
  const url = buildUrl(path, query);
  const opts = { method, headers: { ...headers }, credentials: 'same-origin', signal };
  if (method !== 'GET' && method !== 'HEAD') opts.headers['X-WB-Request'] = '1';
  if (body !== undefined) {
    if (body instanceof FormData) {
      opts.body = body;
    } else {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
  }
  let resp;
  try {
    resp = await fetch(url, opts);
  } catch (e) {
    if (e && e.name === 'AbortError') throw e;
    throw new ApiError('无法连接到本机服务，请确认服务正在运行', { status: 0, code: 'network_error' });
  }
  const ct = resp.headers.get('content-type') || '';
  let data = null;
  if (ct.includes('application/json')) {
    try { data = await resp.json(); } catch { data = null; }
  } else if (resp.status !== 204) {
    try { data = await resp.text(); } catch { data = null; }
  }
  if (!resp.ok) throw makeError(resp.status, data);
  return data;
}

export const api = {
  get(path, opts = {}) { return request('GET', path, opts); },
  post(path, body, opts = {}) { return request('POST', path, { ...opts, body: body ?? {} }); },
  put(path, body, opts = {}) { return request('PUT', path, { ...opts, body: body ?? {} }); },
  patch(path, body, opts = {}) { return request('PATCH', path, { ...opts, body: body ?? {} }); },
  del(path, opts = {}) { return request('DELETE', path, opts); },
  async fetchBlob(path, { query, filename } = {}) {
    const url = buildUrl(path, query);
    let resp;
    try {
      resp = await fetch(url, { method: 'GET', credentials: 'same-origin' });
    } catch {
      throw new ApiError('无法连接到本机服务，请确认服务正在运行', { status: 0, code: 'network_error' });
    }
    if (!resp.ok) {
      let data = null;
      try { data = await resp.json(); } catch { data = null; }
      throw makeError(resp.status, data);
    }
    const blob = await resp.blob();
    const cd = resp.headers.get('content-disposition') || '';
    let name = filename || '';
    const star = /filename\*=UTF-8''([^;]+)/i.exec(cd);
    const plain = /filename="?([^";]+)"?/i.exec(cd);
    if (star) {
      try { name = decodeURIComponent(star[1]); } catch { name = star[1]; }
    } else if (plain) {
      name = plain[1];
    }
    return { blob, filename: name };
  },
};

export function errorMessage(err, fallback = '操作失败') {
  if (err && typeof err.message === 'string' && err.message) return err.message;
  return fallback;
}
