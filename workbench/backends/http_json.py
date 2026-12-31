"""http_json 通用直连后端：模板替换 + {{secret:NAME}} + 原始 JSON 透传（§5.2.2）。"""

from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from ..services.models import RAW_PASSTHROUGH_RESERVED, http_json_unit_cost
from .base import SecretMissing, render_string, render_template

_INDEX_RE = re.compile(r"^([^\[]+)\[(\d+)\]$")


class HttpJsonError(RuntimeError):
    def __init__(
        self,
        message: str,
        code: str = "E_UPSTREAM",
        exit_code: int | None = 17,
        status: int | None = None,
        *,
        timed_out: bool = False,
    ):
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code
        self.status = status
        self.timed_out = bool(timed_out)


def resolve_path(data: Any, path: str | None) -> list[Any]:
    if not path:
        return [data]
    cur: list[Any] = [data]
    for seg in str(path).split("."):
        if not seg:
            continue
        iterate = seg.endswith("[]")
        name = seg[:-2] if iterate else seg
        idx: int | None = None
        m = _INDEX_RE.match(name)
        if m:
            name, idx = m.group(1), int(m.group(2))
        nxt: list[Any] = []
        for item in cur:
            if not isinstance(item, dict) or name not in item:
                continue
            val = item[name]
            if idx is not None:
                if isinstance(val, list) and idx < len(val):
                    nxt.append(val[idx])
            elif iterate:
                if isinstance(val, list):
                    nxt.extend(val)
                elif val is not None:
                    nxt.append(val)
            else:
                nxt.append(val)
        cur = nxt
    return cur


def merge_raw_passthrough(body: Any, passthrough_path: str | None, raw: dict[str, Any]) -> Any:
    if not isinstance(raw, dict):
        raise HttpJsonError("raw_passthrough 必须是 JSON 对象", "raw_passthrough_invalid", 422)
    bad = sorted(k for k in raw.keys() if k in RAW_PASSTHROUGH_RESERVED)
    if bad:
        raise HttpJsonError("raw_passthrough 不能覆盖保留字段：%s" % ", ".join(bad), "raw_passthrough_invalid", 422)
    if not passthrough_path:
        if not isinstance(body, dict):
            raise HttpJsonError("body_template 不是对象，无法合并 raw_passthrough", "raw_passthrough_invalid", 422)
        for k, v in raw.items():
            if isinstance(v, dict) and isinstance(body.get(k), dict):
                body[k].update(v)
            else:
                body[k] = v
        return body
    # 支持 "parameters" 或 "a.b" 路径
    path_parts = [p for p in str(passthrough_path).split(".") if p]
    if not isinstance(body, dict):
        raise HttpJsonError("body_template 不是对象，无法按路径合并 raw_passthrough", "raw_passthrough_invalid", 422)
    node = body
    for part in path_parts[:-1]:
        if not isinstance(node.get(part), dict):
            node[part] = {}
        node = node[part]
    leaf = path_parts[-1]
    target = node.get(leaf)
    if target is None:
        node[leaf] = dict(raw)
    elif isinstance(target, dict):
        target.update(raw)
    else:
        raise HttpJsonError(
            "passthrough_path 指向非对象（%s）" % passthrough_path, "raw_passthrough_invalid", 422
        )
    return body


def _decode_b64(s: str) -> bytes:
    try:
        return base64.b64decode(s, validate=True)
    except Exception:
        try:
            return base64.b64decode(s)
        except Exception as e:
            raise HttpJsonError("服务商返回的图片数据无法解码")


def extract_image_bytes(values: list[Any], client: httpx.Client) -> list[bytes]:
    out: list[bytes] = []
    for v in values:
        if isinstance(v, dict):
            if v.get("b64_json"):
                out.append(_decode_b64(str(v["b64_json"])))
                continue
            candidate = v.get("url") or v.get("image") or v.get("base64") or v.get("data")
        else:
            candidate = v
        if not isinstance(candidate, str) or not candidate:
            continue
        if candidate.startswith("data:"):
            if "," not in candidate:
                raise HttpJsonError("服务商返回的图片数据格式非法")
            out.append(_decode_b64(candidate.split(",", 1)[1]))
        elif candidate.startswith("http://") or candidate.startswith("https://"):
            try:
                resp = client.get(candidate, follow_redirects=True)
            except httpx.TimeoutException:
                raise HttpJsonError("下载生成图片超时", "E_UPSTREAM", 17, timed_out=True)
            except Exception as e:  # noqa: BLE001
                raise HttpJsonError("下载生成图片失败（%s）" % type(e).__name__)
            if resp.status_code != 200:
                raise HttpJsonError("下载生成图片失败（HTTP %d）" % resp.status_code, status=resp.status_code)
            out.append(resp.content)
        else:
            out.append(_decode_b64(candidate))
    return out


def _human_error_value(value: Any) -> str:
    """把服务商错误体转成可读文本（避免 Python dict repr 等黑话；F-01）。"""
    if isinstance(value, dict):
        for key in ("message", "msg", "error_msg", "detail", "error"):
            v = value.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
            if isinstance(v, dict):
                return _human_error_value(v)
        return "未知错误"
    if isinstance(value, str):
        return value.strip() or "未知错误"
    if value is None:
        return "未知错误"
    return str(value)


def execute(
    model_cfg: dict[str, Any],
    *,
    params: dict[str, Any],
    positive: str,
    negative: str,
    ref_paths: list[Path] | None = None,
    secrets: Any = None,
    raw_passthrough: dict[str, Any] | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """执行一次 http_json 生图（单张）。抛 HttpJsonError 表示失败。"""
    backend = model_cfg.get("backend_config") or {}
    ctx = {
        "positive": positive,
        "negative": negative,
        "params": params,
        "secrets": secrets,
        "secret_source": str(model_cfg.get("secret_source") or "file"),
    }
    try:
        url = render_string(str(backend.get("url") or ""), ctx)
        headers = render_template(backend.get("headers") or {}, ctx)
        body = render_template(backend.get("body_template") or {}, ctx)
    except SecretMissing as e:
        raise HttpJsonError(str(e), "E_SECRET_MISSING", 17)
    headers = {str(k): str(v) for k, v in (headers or {}).items()}
    if raw_passthrough:
        body = merge_raw_passthrough(body, backend.get("passthrough_path"), raw_passthrough)
    method = str(backend.get("method") or "POST").upper()
    timeout = float(backend.get("timeout_s", 120))
    own_client = client is None
    hc = client or httpx.Client(timeout=timeout, follow_redirects=False)
    try:
        try:
            if method in ("POST", "PUT", "PATCH"):
                resp = hc.request(method, str(url), json=body, headers=headers)
            else:
                resp = hc.request(method, str(url), headers=headers)
        except httpx.TimeoutException:
            raise HttpJsonError("调用服务商超时", "E_UPSTREAM", 17, timed_out=True)
        except Exception as e:  # noqa: BLE001
            raise HttpJsonError("无法连接服务商：%s" % type(e).__name__, "E_UPSTREAM", 17)
        resp_status = resp.status_code
        try:
            data = resp.json()
        except Exception:
            if resp_status >= 400:
                raise HttpJsonError("服务商返回错误（HTTP %d）" % resp_status, "E_UPSTREAM", 17, resp_status)
            raise HttpJsonError("服务商响应格式异常（不是合法 JSON）", "E_UPSTREAM", 17, resp_status)
        response_cfg = backend.get("response") or {}
        error_path = response_cfg.get("error_path")
        if error_path:
            err_vals = resolve_path(data, error_path)
            err_val = err_vals[0] if err_vals else None
            if err_val not in (None, "", 0, "0", 200, "200", "OK", "ok", False):
                msg_path = response_cfg.get("message_path")
                msg_vals = resolve_path(data, msg_path) if msg_path else []
                msg = _human_error_value(msg_vals[0]) if msg_vals else _human_error_value(err_val)
                raise HttpJsonError("服务商返回错误：%s" % msg, "E_UPSTREAM", 17, resp_status)
        if resp_status >= 400:
            detail_msg = ""
            try:
                body = data.get("error") if isinstance(data, dict) else None
                if body is not None:
                    detail_msg = _human_error_value(body)
            except Exception:
                detail_msg = ""
            if detail_msg and detail_msg != "未知错误":
                raise HttpJsonError("服务商返回错误（HTTP %d）：%s" % (resp_status, detail_msg), "E_UPSTREAM", 17, resp_status)
            raise HttpJsonError("服务商返回错误（HTTP %d）" % resp_status, "E_UPSTREAM", 17, resp_status)
        imgs_path = response_cfg.get("images_path")
        values = resolve_path(data, imgs_path)
        images = extract_image_bytes(values, hc)
        if not images:
            raise HttpJsonError("服务商响应中未找到图片数据", "E_UPSTREAM", 17, resp_status)
        cost = http_json_unit_cost(model_cfg, params)
        return {
            "ok": True,
            "images": images,
            "provider": str(backend.get("provider") or "http_json"),
            "model": str(backend.get("model") or model_cfg.get("model_name") or model_cfg.get("key") or "http_json"),
            "size": params.get("size"),
            "cost_cny": float(cost),
            "call_id": None,
            "raw_meta": {"http_status": resp_status},
        }
    finally:
        if own_client:
            hc.close()


def test_connectivity(model_cfg: dict[str, Any], secrets: Any = None) -> dict[str, Any]:
    backend = model_cfg.get("backend_config") or {}
    ctx = {
        "positive": "",
        "negative": "",
        "params": {},
        "secrets": secrets,
        "secret_source": str(model_cfg.get("secret_source") or "file"),
    }
    try:
        url = render_string(str(backend.get("url") or ""), ctx)
        headers = render_template(backend.get("headers") or {}, ctx)
    except SecretMissing as e:
        return {"ok": False, "detail": str(e), "exit_code": None}
    try:
        with httpx.Client(timeout=10.0, follow_redirects=False) as hc:
            resp = hc.get(str(url), headers={str(k): str(v) for k, v in (headers or {}).items()})
        return {"ok": 200 <= resp.status_code < 400, "detail": {"http_status": resp.status_code}, "exit_code": None}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "detail": "连接失败：%s" % type(e).__name__, "exit_code": None}


def quote_query(value: str) -> str:
    return quote(value, safe="")
