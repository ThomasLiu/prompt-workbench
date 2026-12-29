// 统一 fetch 封装：自动带 X-WB-Request；统一解析 {error:{code,message,details}}。
export async function api(method, path, body) {
  const headers = {};
  let payload;
  if (method !== "GET" && method !== "HEAD") headers["X-WB-Request"] = "1";
  if (body instanceof FormData) {
    payload = body;
  } else if (body !== undefined && body !== null) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  const resp = await fetch(path, { method, headers, body: payload, credentials: "same-origin" });
  if (resp.status === 204) return null;
  let data = null;
  try {
    data = await resp.json();
  } catch (_e) {
    data = null;
  }
  if (!resp.ok) {
    const errObj = (data && data.error) || { code: "http_" + resp.status, message: resp.statusText || "请求失败", details: {} };
    const err = new Error(errObj.message || errObj.code);
    err.code = errObj.code;
    err.details = errObj.details || {};
    err.status = resp.status;
    throw err;
  }
  return data;
}

export function fmtErr(err) {
  if (!err) return "未知错误";
  const code = err.code ? `[${err.code}] ` : "";
  return `${code}${err.message || String(err)}`;
}

export function uuid() {
  if (window.crypto && typeof window.crypto.randomUUID === "function") return window.crypto.randomUUID();
  return "wb-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 12);
}
