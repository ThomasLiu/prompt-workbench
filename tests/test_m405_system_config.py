"""事项 405：系统配置（模型能力/按能力选模型/密钥不回显/限额与用量账本/底部额度数据接口/解耦断言）。"""

from __future__ import annotations

import base64
import json
import os
import shutil
import sqlite3
import time
from pathlib import Path

import pytest

from conftest import WBClient, wait_for_generation, wait_for_run
from testutil import make_png

PNG = make_png(10, 10, (11, 22, 33))
ZH_JSON = {
    "description": "雨夜巷子",
    "positive": "雨夜老城区巷子，青石板路，暖黄灯笼",
    "negative": "",
    "tags": [],
}


def _chat_payload(key="chat-a", base_url="http://127.0.0.1:9/v1", model_name="model-a", caps=None, **extra):
    backend = {
        "base_url": base_url,
        "max_tokens": 1200,
        "timeout_s": 60,
        "cost_cny_per_1k_in": 0.002,
        "cost_cny_per_1k_out": 0.008,
    }
    backend.update(extra)
    return {
        "key": key,
        "display_name": "对话模型 " + key,
        "backend_kind": "anthropic_proxy",
        "enabled": True,
        "model_name": model_name,
        "capabilities": caps if caps is not None else {"chat_rewrite": True, "img2prompt": False},
        "params_schema": {"version": 1, "params": []},
        "default_params": {},
        "backend_config": backend,
    }


def _openai_payload(key="cap-a", base_url="http://127.0.0.1:9/v1", model_name="vl-model", caps=None, enabled=True):
    return {
        "key": key,
        "display_name": "视觉模型 " + key,
        "backend_kind": "openai_compat",
        "enabled": enabled,
        "model_name": model_name,
        "capabilities": caps if caps is not None else {"chat_rewrite": True, "img2prompt": True},
        "params_schema": {"version": 1, "params": []},
        "default_params": {},
        "backend_config": {
            "base_url": base_url,
            "max_tokens": 600,
            "timeout_s": 45,
            "temperature": 0.1,
            "cost_cny_per_1k_in": 0.01,
            "cost_cny_per_1k_out": 0.03,
        },
    }


def _http_img_payload(key="img-http", url="https://example.invalid/generate", secret_name="MY_IMG_KEY"):
    return {
        "key": key,
        "display_name": "HTTP 生图 " + key,
        "backend_kind": "http_json",
        "enabled": True,
        "capabilities": {"modes": ["t2i"], "max_n": 2, "supports_negative": False, "supports_refs": False},
        "params_schema": {"version": 1, "params": [{"key": "size", "type": "size", "default": "1K"}]},
        "default_params": {"size": "1K"},
        "backend_config": {
            "url": url,
            "method": "POST",
            "headers": {"Authorization": "Bearer {{secret:%s}}" % secret_name, "Content-Type": "application/json"},
            "body_template": {"prompt": "{{positive}}", "size": "{{param.size}}"},
            "response": {"images_path": "data[].b64_json"},
            "pricing": {"unit_cny": 0.05},
        },
    }


def _prompt(c, title="测试提示词", positive="一只猫"):
    r = c.post("/api/prompts", json={"title": title, "positive": positive})
    assert r.status_code == 201, r.text
    return r.json()["prompt"]["id"]


def _mock_anthropic(mock_http, text=None):
    text = text or json.dumps({"reply": "ok", "positive": "改写后的提示词", "negative": "", "note": ""}, ensure_ascii=False)
    calls = []

    def handler(req):
        calls.append({"body": json.loads(req["body"].decode()), "headers": req["headers"]})
        return 200, {"Content-Type": "application/json"}, {
            "content": [{"type": "text", "text": text}],
            "usage": {"input_tokens": 120, "output_tokens": 60},
            "model": "resp-model",
        }

    mock_http.route("/v1/messages", handler)
    return calls


def _mock_openai_caption(mock_http, calls=None):
    calls = calls if calls is not None else []

    def handler(req):
        calls.append({"body": json.loads(req["body"].decode()), "headers": req["headers"]})
        return 200, {"Content-Type": "application/json"}, {
            "choices": [{"message": {"role": "assistant", "content": json.dumps(ZH_JSON, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 900, "completion_tokens": 120},
            "model": "vl-model",
        }

    mock_http.route("/compatible-mode/v1/chat/completions", handler)
    return calls


# ---------------------------------------------------------------- 能力声明与校验
def test_capabilities_validation_and_backend_compat(client, mock_http):
    # 合法的文本模型：openai_compat 可同时具备 chat_rewrite + img2prompt
    r = client.post("/api/models", json=_openai_payload(key="both", base_url=mock_http.url + "/v1"))
    assert r.status_code == 201, r.text
    assert r.json()["capability_tags"] == ["chat_rewrite", "img2prompt"]
    # 合法的 anthropic 对话模型
    r2 = client.post("/api/models", json=_chat_payload(key="chat-ok", base_url=mock_http.url + "/v1"))
    assert r2.status_code == 201, r2.text
    assert r2.json()["capability_tags"] == ["chat_rewrite"]
    # 合法的生图模型
    r3 = client.post("/api/models", json=_http_img_payload(key="img-ok"))
    assert r3.status_code == 201, r3.text
    assert r3.json()["capability_tags"] == ["t2i"]

    # 合法：openai_compat 仅 chat_rewrite
    r4 = client.post(
        "/api/models",
        json=_openai_payload(key="chat-only", base_url=mock_http.url + "/v1", caps={"chat_rewrite": True, "img2prompt": False}),
    )
    assert r4.status_code == 201, r4.text

    invalid_cases = []
    # openai_compat 能力非空
    invalid_cases.append(_openai_payload(key="bad-empty", caps={}))
    invalid_cases.append(_openai_payload(key="bad-false", caps={"chat_rewrite": False, "img2prompt": False}))
    # anthropic_proxy 仅支持 chat_rewrite
    invalid_cases.append(_chat_payload(key="bad-anth-img", caps={"chat_rewrite": True, "img2prompt": True}))
    invalid_cases.append(_chat_payload(key="bad-anth-none", caps={"chat_rewrite": False, "img2prompt": False}))
    # 生图后端不能声明文本能力
    p = _http_img_payload(key="bad-img-chat")
    p["capabilities"]["chat_rewrite"] = True
    invalid_cases.append(p)
    # 生图后端 modes 必须非空且合法
    p2 = _http_img_payload(key="bad-img-empty-modes")
    p2["capabilities"]["modes"] = []
    invalid_cases.append(p2)
    p3 = _http_img_payload(key="bad-img-bogus-mode")
    p3["capabilities"]["modes"] = ["weird"]
    invalid_cases.append(p3)
    # 文本后端不支持生图 modes
    p4 = _openai_payload(key="bad-text-modes")
    p4["capabilities"]["modes"] = ["t2i"]
    invalid_cases.append(p4)
    # 文本模型必须有模型名
    p5 = _openai_payload(key="bad-no-model", model_name=None)
    p5["model_name"] = None
    invalid_cases.append(p5)
    # 文本模型 base_url 必须 http(s)
    invalid_cases.append(_openai_payload(key="bad-url", base_url="ftp://x"))
    # secret_name 名称非法
    p6 = _openai_payload(key="bad-secret-name")
    p6["backend_config"]["secret_name"] = "lower_case"
    invalid_cases.append(p6)
    # 能力字段类型非法
    p7 = _openai_payload(key="bad-bool")
    p7["capabilities"]["chat_rewrite"] = "yes"
    invalid_cases.append(p7)
    # capabilities 非对象
    p8 = _openai_payload(key="bad-caps-type")
    p8["capabilities"] = ["t2i"]
    invalid_cases.append(p8)
    # paid_imagegen 不能声明 chat_rewrite
    p9 = {
        "key": "bad-paid-chat",
        "display_name": "paid",
        "backend_kind": "paid_imagegen",
        "capabilities": {"modes": ["t2i"], "chat_rewrite": True},
        "params_schema": {"version": 1, "params": []},
        "default_params": {},
        "backend_config": {"paid_bot": "bot-12", "provider": "auto"},
    }
    invalid_cases.append(p9)
    for bad in invalid_cases:
        rr = client.post("/api/models", json=bad)
        assert rr.status_code == 422, (bad["key"], rr.status_code, rr.text)
        assert rr.json()["error"]["code"] == "model_config_invalid", bad["key"]

    # 文本模型也可以把模型名放在 backend_config.model
    p10 = _openai_payload(key="model-in-backend", caps={"img2prompt": True, "chat_rewrite": False})
    p10["model_name"] = None
    p10["backend_config"]["model"] = "vl-in-backend"
    r10 = client.post("/api/models", json=p10)
    assert r10.status_code == 201, r10.text
    assert r10.json()["model_name"] == "vl-in-backend"

    # 文本模型也要拒绝疑似明文密钥
    p11 = _openai_payload(key="bad-literal")
    p11["backend_config"]["note"] = "Bearer sk-literal-secret-1234567890"
    r11 = client.post("/api/models", json=p11)
    assert r11.status_code == 422 and r11.json()["error"]["code"] == "model_config_invalid"


# ---------------------------------------------------------------- 能力指派与解析
def test_capability_assignment_listing_and_validation(client, mock_http):
    caps = client.get("/api/capabilities").json()["capabilities"]
    assert [c["capability"] for c in caps] == ["t2i", "edit", "chat_rewrite", "img2prompt"]
    by = {c["capability"]: c for c in caps}
    assert by["t2i"]["label"] == "生图" and by["edit"]["label"] == "改图"
    assert by["chat_rewrite"]["label"] == "对话改写" and by["img2prompt"]["label"] == "反推提示词"
    # 种子默认模型 auto-route 回退为生图/改图默认
    assert by["t2i"]["status"] == "default" and by["t2i"]["effective_model_key"] == "auto-route"
    assert [o["key"] for o in by["t2i"]["options"]] == ["auto-route"]
    assert by["edit"]["status"] == "default" and by["edit"]["effective_model_key"] == "auto-route"
    # 没有文本模型时明确空状态
    assert by["chat_rewrite"]["status"] == "unassigned" and by["chat_rewrite"]["options"] == []
    assert by["chat_rewrite"]["declared_models"] == []
    assert "对话改写" in by["chat_rewrite"]["warning"] and "能力指派" in by["chat_rewrite"]["warning"]
    assert by["img2prompt"]["options"] == []

    # 创建一个停用的反推模型：declared 有但 options 为空（只列已启用）
    dis = _openai_payload(key="cap-disabled", base_url=mock_http.url + "/v1", caps={"img2prompt": True, "chat_rewrite": False}, enabled=False)
    assert client.post("/api/models", json=dis).status_code == 201
    by2 = {c["capability"]: c for c in client.get("/api/capabilities").json()["capabilities"]}
    assert [m["key"] for m in by2["img2prompt"]["declared_models"]] == ["cap-disabled"]
    assert by2["img2prompt"]["options"] == []

    # 创建可用反推模型并启用停用模型
    ok = _openai_payload(key="cap-a", base_url=mock_http.url + "/v1", caps={"img2prompt": True, "chat_rewrite": True})
    assert client.post("/api/models", json=ok).status_code == 201
    assert client.post("/api/models/cap-disabled/disable", json={"enabled": True}).status_code == 200
    by3 = {c["capability"]: c for c in client.get("/api/capabilities").json()["capabilities"]}
    assert sorted(o["key"] for o in by3["img2prompt"]["options"]) == ["cap-a", "cap-disabled"]
    assert sorted(o["key"] for o in by3["chat_rewrite"]["options"]) == ["cap-a"]

    # 指派校验：不存在 → 404；不具备能力 → 422；停用 → 409；非法能力 → 422
    assert client.put("/api/capabilities/chat_rewrite", json={"model_key": "nope"}).status_code == 404
    r_bad = client.put("/api/capabilities/chat_rewrite", json={"model_key": "auto-route"})
    assert r_bad.status_code == 422 and r_bad.json()["error"]["code"] == "capability_mismatch"
    assert client.put("/api/capabilities/bogus", json={"model_key": "cap-a"}).status_code == 422
    assert client.post("/api/models/cap-disabled/disable", json={"enabled": False}).status_code == 200
    r_dis = client.put("/api/capabilities/img2prompt", json={"model_key": "cap-disabled"})
    assert r_dis.status_code == 409 and r_dis.json()["error"]["code"] == "model_disabled"

    # 指派成功 → 状态 assigned；被指派的模型未填密钥 → secret_warning
    r_ok = client.put("/api/capabilities/img2prompt", json={"model_key": "cap-a"})
    assert r_ok.status_code == 200, r_ok.text
    row = r_ok.json()
    assert row["selected_model_key"] == "cap-a" and row["effective_model_key"] == "cap-a"
    assert row["status"] == "assigned"
    assert row["secret_warning"] and "还没填密钥" in row["secret_warning"]
    # 清除指派 → unassigned
    r_clr = client.put("/api/capabilities/img2prompt", json={"model_key": None})
    assert r_clr.status_code == 200 and r_clr.json()["status"] == "unassigned" and r_clr.json()["selected_model_key"] is None

    # 回退到「默认」且具备该能力的模型
    r_def = client.post("/api/models/cap-a/default")
    assert r_def.status_code == 200
    by4 = {c["capability"]: c for c in client.get("/api/capabilities").json()["capabilities"]}
    assert by4["img2prompt"]["status"] == "default" and by4["img2prompt"]["effective_model_key"] == "cap-a"
    # chat_rewrite 也回退到默认（默认具备 chat_rewrite）
    assert by4["chat_rewrite"]["status"] == "default" and by4["chat_rewrite"]["effective_model_key"] == "cap-a"
    # t2i 默认模型 auto-route 已不是默认（cap-a 是默认但不具备生图）→ 无可用模型提示
    assert by4["t2i"]["status"] == "unassigned"
    assert "还没有可用的『生图』模型" in by4["t2i"]["warning"]

    # 停用被指派模型 → 行内警示「已选的『X』已停用，请重新选择。」
    assert client.post("/api/models/cap-a/disable", json={"enabled": False}).status_code == 200
    by5 = {c["capability"]: c for c in client.get("/api/capabilities").json()["capabilities"]}
    assert by5["img2prompt"]["status"] == "disabled"
    assert "已选的『视觉模型 cap-a』已停用，请重新选择。" in by5["img2prompt"]["warning"]


def test_chat_resolution_assignment_explicit_override_and_no_network(client, mock_http):
    calls = _mock_anthropic(mock_http)

    def openai_chat_handler(req):
        body = json.loads(req["body"].decode())
        calls.append({"body": body, "headers": req["headers"]})
        return 200, {"Content-Type": "application/json"}, {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": json.dumps({"reply": "ok-b", "positive": "改写 b", "negative": "", "note": ""}, ensure_ascii=False),
                    }
                }
            ],
            "usage": {"prompt_tokens": 120, "completion_tokens": 60},
            "model": "resp-model-b",
        }

    mock_http.route("/v1/chat/completions", openai_chat_handler)
    # 两个具备对话改写能力的模型
    ra = client.post("/api/models", json=_chat_payload(key="chat-a", base_url=mock_http.url, model_name="model-a"))
    rb = client.post("/api/models", json=_openai_payload(key="chat-b", base_url=mock_http.url + "/v1", model_name="model-b", caps={"chat_rewrite": True, "img2prompt": False}))
    assert ra.status_code == 201 and rb.status_code == 201
    assert client.put("/api/models/chat-a/secret", json={"value": "secret-a-1234"}).status_code == 200
    assert client.put("/api/models/chat-b/secret", json={"value": "secret-b-5678"}).status_code == 200
    assert client.put("/api/capabilities/chat_rewrite", json={"model_key": "chat-a"}).status_code == 200

    pid = _prompt(client)
    tid = client.post("/api/prompts/%d/threads" % pid, json={}).json()["id"]

    # 1) 默认走能力指派 chat-a（anthropic_proxy）
    r1 = client.post("/api/threads/%d/messages" % tid, json={"content": "把背景改暖"})
    assert r1.status_code == 200, r1.text
    assert calls[-1]["body"]["model"] == "model-a"
    assert calls[-1]["headers"]["authorization"] == "Bearer secret-a-1234"
    assert r1.json()["assistant_message"]["llm_provider"] == "anthropic_proxy"

    # 2) 按次显式指定 chat-b（openai_compat）覆盖能力指派
    r2 = client.post("/api/threads/%d/messages" % tid, json={"content": "再改亮", "model_key": "chat-b"})
    assert r2.status_code == 200, r2.text
    assert calls[-1]["body"]["model"] == "model-b"
    assert calls[-1]["headers"]["authorization"] == "Bearer secret-b-5678"
    msg = r2.json()["assistant_message"]
    assert msg["llm_provider"] == "openai_compat"
    # 显式指定不具备能力的模型 → 422
    r_bad = client.post("/api/threads/%d/messages" % tid, json={"content": "x", "model_key": "auto-route"})
    assert r_bad.status_code == 422 and r_bad.json()["error"]["code"] == "capability_mismatch"

    # 3) 仍走能力指派（未被按次指定改变）
    before = len(calls)
    r3 = client.post("/api/threads/%d/messages" % tid, json={"content": "继续"})
    assert r3.status_code == 200 and calls[before]["body"]["model"] == "model-a"

    # 4) 指派模型被停用 → 409 model_unavailable；按次指定另一个可用模型仍可用
    assert client.post("/api/models/chat-a/disable", json={"enabled": False}).status_code == 200
    before = len(calls)
    r4 = client.post("/api/threads/%d/messages" % tid, json={"content": "停用后"})
    assert r4.status_code == 409
    err = r4.json()["error"]
    assert err["code"] == "model_unavailable"
    assert "已停用" in err["message"] and "重新选择" in err["message"]
    assert len(calls) == before  # 未发网络请求
    r5 = client.post("/api/threads/%d/messages" % tid, json={"content": "改用 b", "model_key": "chat-b"})
    assert r5.status_code == 200 and calls[-1]["body"]["model"] == "model-b"


def test_chat_and_img2prompt_missing_model_or_secret_zero_network(wb, mock_http):
    calls = _mock_anthropic(mock_http)
    cap_calls = _mock_openai_caption(mock_http)
    with wb.client() as c:
        pid = _prompt(c)
        tid = c.post("/api/prompts/%d/threads" % pid, json={}).json()["id"]
        up = c.post("/api/uploads", files={"file": ("a.png", PNG, "image/png")}, data={"purpose": "img2prompt"}).json()

        # 无模型：对话 + 反推都明确中文错误、零网络请求、不建消息/run
        r1 = c.post("/api/threads/%d/messages" % tid, json={"content": "改一下"})
        assert r1.status_code == 409 and r1.json()["error"]["code"] == "model_unavailable"
        r2 = c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"})
        assert r2.status_code == 409 and r2.json()["error"]["code"] == "model_unavailable"
        assert calls == [] and cap_calls == [] and mock_http.requests == []
        assert c.get("/api/threads/%d/messages" % tid).json() == []
        assert c.get("/api/img2prompt/history").json() == []

        # 有模型但未填密钥：明确中文错误、零网络请求
        assert c.post("/api/models", json=_chat_payload(key="chat-a", base_url=mock_http.url)).status_code == 201
        assert c.post("/api/models", json=_openai_payload(key="cap-a", base_url=mock_http.url + "/compatible-mode/v1")).status_code == 201
        assert c.put("/api/capabilities/chat_rewrite", json={"model_key": "chat-a"}).status_code == 200
        assert c.put("/api/capabilities/img2prompt", json={"model_key": "cap-a"}).status_code == 200
        r3 = c.post("/api/threads/%d/messages" % tid, json={"content": "改一下"})
        assert r3.status_code == 409 and r3.json()["error"]["code"] == "model_secret_missing"
        assert "还没配置密钥" in r3.json()["error"]["message"]
        r4 = c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"})
        assert r4.status_code == 409 and r4.json()["error"]["code"] == "model_secret_missing"
        assert calls == [] and cap_calls == [] and mock_http.requests == []
        assert c.get("/api/threads/%d/messages" % tid).json() == []
        assert c.get("/api/img2prompt/history").json() == []


# ---------------------------------------------------------------- 密钥生命周期 / 不回显 / 审计 / 导出
def test_secret_lifecycle_no_echo_audit_log_export(client, wb, mock_http):
    assert client.post("/api/models", json=_openai_payload(key="sec-model", base_url=mock_http.url + "/v1")).status_code == 201
    secret1 = "first-secret-value-9f3a"
    r = client.put("/api/models/sec-model/secret", json={"value": secret1})
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body.keys()) == {"model_key", "secret_name", "configured", "masked_tail", "updated_at"}
    assert body["model_key"] == "sec-model"
    assert body["secret_name"] == "MODEL_SEC_MODEL_API_KEY"
    assert body["configured"] is True
    assert body["masked_tail"] == "9f3a"
    assert secret1 not in r.text

    # 任何 API 响应不回显明文
    assert secret1 not in client.get("/api/models").text
    one = client.get("/api/models/sec-model")
    assert secret1 not in one.text
    assert one.json()["secret_configured"] is True and one.json()["masked_tail"] == "9f3a"
    assert secret1 not in client.get("/api/system/info").text
    assert secret1 not in client.get("/api/system/quota").text

    # 更换密钥 → 尾号变化、旧值消失
    secret2 = "second-secret-value-77c1"
    r2 = client.put("/api/models/sec-model/secret", json={"value": secret2})
    assert r2.status_code == 200 and r2.json()["masked_tail"] == "77c1"
    assert secret1 not in client.get("/api/models/sec-model").text
    assert secret2 not in client.get("/api/models/sec-model").text
    assert client.get("/api/models/sec-model").json()["masked_tail"] == "77c1"

    # 落盘权限与分离：secrets.env 0600、secret-meta.json 0600 且不含密钥值、DB 文件不含密钥值
    sec_path = wb.home / "secrets.env"
    assert (sec_path.stat().st_mode & 0o777) == 0o600
    meta_path = wb.home / "secret-meta.json"
    assert (meta_path.stat().st_mode & 0o777) == 0o600
    meta_text = meta_path.read_text(encoding="utf-8")
    assert secret1 not in meta_text and secret2 not in meta_text
    assert "77c1" in meta_text  # 只存脱敏尾号
    for p in (wb.home / "workbench.sqlite3", wb.home / "workbench.sqlite3-wal"):
        if p.exists():
            data = p.read_bytes()
            assert secret1.encode() not in data and secret2.encode() not in data

    # 日志不含密钥（明文或尾号之外的片段）
    log_text = (wb.home / "logs" / "workbench.log").read_text(encoding="utf-8")
    assert secret1 not in log_text and secret2 not in log_text

    # 校验：空 / 空白 / 过长 / 奇怪字符
    for bad in ("", "   ", "abc", "a" * 513, "has space value", "line\nbreak", 'quote"inside', "tab\there"):
        rb = client.put("/api/models/sec-model/secret", json={"value": bad})
        assert rb.status_code == 422, (bad[:10], rb.text)
        assert rb.json()["error"]["code"] == "secret_invalid", bad[:10]
        if bad.strip():
            assert bad not in rb.text  # 错误响应不回显提交的密钥内容
    # 错误的 secret_name
    rbn = client.put("/api/models/sec-model/secret", json={"value": "another-secret-1234", "secret_name": "OTHER_KEY"})
    assert rbn.status_code == 422 and rbn.json()["error"]["code"] == "secret_name_invalid"

    # 清除密钥 → configured false，模型状态变未配置，能力页给出未填密钥提示
    client.put("/api/capabilities/img2prompt", json={"model_key": "sec-model"})
    assert client.get("/api/capabilities").json()["capabilities"][-1]["secret_warning"] is None
    rd = client.delete("/api/models/sec-model/secret")
    assert rd.status_code == 200, rd.text
    assert rd.json()["configured"] is False and rd.json()["masked_tail"] is None
    assert client.get("/api/models/sec-model").json()["secret_configured"] is False
    row = client.get("/api/capabilities").json()["capabilities"][-1]
    assert row["secret_warning"] and "还没填密钥" in row["secret_warning"]

    # 审计只记模型 key 与 secret 名，不含值/尾号
    conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
    rows = conn.execute("SELECT action, entity_type, entity_id, detail_json FROM audit_events WHERE action LIKE 'model.secret%' ORDER BY id").fetchall()
    conn.close()
    actions = [r[0] for r in rows]
    assert actions == ["model.secret_set", "model.secret_set", "model.secret_delete"]
    for _action, etype, eid, detail_json in rows:
        assert etype == "model_secret" and eid == "sec-model"
        d = json.loads(detail_json)
        assert set(d.keys()) <= {"model_key", "secret_name"}
        assert d["model_key"] == "sec-model" and d["secret_name"] == "MODEL_SEC_MODEL_API_KEY"
        raw = json.dumps(d, ensure_ascii=False)
        assert secret1 not in raw and secret2 not in raw and "77c1" not in raw

    # 可选付费后端模型不使用工作台密钥
    assert client.put("/api/models/auto-route/secret", json={"value": "x-123456"}).status_code == 422
    assert client.delete("/api/models/auto-route/secret").status_code == 422

    # 导出不含密钥值
    from workbench.services import maintenance

    out_path = wb.tmp / "export-405.json"
    maintenance.export_dump(client.app.state.settings, out_path)
    dump_text = out_path.read_text(encoding="utf-8")
    assert secret1 not in dump_text and secret2 not in dump_text
    dump = json.loads(dump_text)
    assert "capability_models" in dump["tables"]
    assert "secret_meta" not in dump["tables"]
    assert any(m["key"] == "sec-model" for m in dump["tables"]["model_configs"])

    # 通过页面接口写入的密钥可被 http_json 后端在生成时使用（占位符名）
    assert client.post("/api/models", json=_http_img_payload(key="img-sec", url=mock_http.url + "/generate", secret_name="MY_IMG_KEY")).status_code == 201
    img_secret = "http-img-secret-4c88"
    rs = client.put("/api/models/img-sec/secret", json={"value": img_secret})
    assert rs.status_code == 200 and rs.json()["secret_name"] == "MY_IMG_KEY" and rs.json()["masked_tail"] == "4c88"
    png = make_png(6, 6)
    mock_http.route(
        "/generate",
        lambda req: (200, {"Content-Type": "application/json"}, {"data": [{"b64_json": base64.b64encode(png).decode()}]}),
    )
    pid = _prompt(client)
    sub = client.post(
        "/api/generations",
        json={"prompt_id": pid, "model_key": "img-sec", "n": 1, "params": {"size": "1K"}, "client_token": "sec-gen-1"},
    )
    assert sub.status_code == 202, sub.text
    gen = wait_for_generation(client, sub.json()["generation_id"])
    assert gen["status"] == "succeeded"
    gen_reqs = [r for r in mock_http.requests if r["path_only"] == "/generate"]
    assert gen_reqs and gen_reqs[0]["headers"]["authorization"] == "Bearer " + img_secret
    assert img_secret not in client.get("/api/generations/%d" % gen["id"]).text


def test_replaceable_secret_backend(tmp_path, monkeypatch):
    from workbench.api.app import create_app
    from workbench.config import Settings
    from workbench.secrets import InMemorySecretBackend

    monkeypatch.setenv("WB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("WB_DISABLE_KEYCHAIN", "1")
    backend = InMemorySecretBackend()
    settings = Settings.load(
        home=tmp_path / "home",
        overrides={
            "disable_keychain": True,
            "imagegen_path": "/nonexistent.py",
            "paid_guard_path": "/nonexistent.py",
            "throttle_min_interval_s": 0.0,
        },
        secrets_backend=backend,
    )
    app = create_app(settings, start_worker=False)
    with WBClient(app, base_url="http://127.0.0.1:8765") as c:
        r = c.post("/api/models", json=_openai_payload(key="mem-model", base_url="http://127.0.0.1:9/v1"))
        assert r.status_code == 201, r.text
        rs = c.put("/api/models/mem-model/secret", json={"value": "memory-secret-abcd"})
        assert rs.status_code == 200 and rs.json()["masked_tail"] == "abcd"
        # 业务代码只经 SecretBackend 接口：内存后端持有值，未落 secrets.env
        assert backend.get("MODEL_MEM_MODEL_API_KEY") == "memory-secret-abcd"
        assert not (tmp_path / "home" / "secrets.env").exists()
        assert c.get("/api/models/mem-model").json()["secret_configured"] is True
        # 清除同样经接口
        rd = c.delete("/api/models/mem-model/secret")
        assert rd.status_code == 200 and rd.json()["configured"] is False
        assert backend.get("MODEL_MEM_MODEL_API_KEY") is None
        assert c.get("/api/models/mem-model").json()["secret_configured"] is False


# ---------------------------------------------------------------- 额度与用量账本
def test_usage_aggregation_quota_status_and_spend_report(wb, mock_http, fake_dir):
    _mock_anthropic(mock_http)
    _mock_openai_caption(mock_http)
    with wb.client() as c:
        # 1) 对话改写花费 0.00072
        assert c.post("/api/models", json=_chat_payload(key="chat-a", base_url=mock_http.url)).status_code == 201
        assert c.put("/api/models/chat-a/secret", json={"value": "chat-secret-1234"}).status_code == 200
        assert c.put("/api/capabilities/chat_rewrite", json={"model_key": "chat-a"}).status_code == 200
        pid = _prompt(c)
        tid = c.post("/api/prompts/%d/threads" % pid, json={}).json()["id"]
        assert c.post("/api/threads/%d/messages" % tid, json={"content": "改一下"}).status_code == 200

        # 2) 反推花费 0.0126
        assert c.post("/api/models", json=_openai_payload(key="cap-a", base_url=mock_http.url + "/compatible-mode/v1")).status_code == 201
        assert c.put("/api/models/cap-a/secret", json={"value": "cap-secret-1234"}).status_code == 200
        assert c.put("/api/capabilities/img2prompt", json={"model_key": "cap-a"}).status_code == 200
        up = c.post("/api/uploads", files={"file": ("a.png", PNG, "image/png")}, data={"purpose": "img2prompt"}).json()
        rr = c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"})
        assert rr.status_code == 202, rr.text
        run = wait_for_run(c, rr.json()["run_id"])
        assert run["status"] == "succeeded"

        # 3) 生成花费 0.1531
        sg = c.post(
            "/api/generations",
            json={"prompt_id": pid, "model_key": "auto-route", "n": 1, "params": {"size": "1.5K"}, "client_token": "usage-gen-1"},
        )
        assert sg.status_code == 202, sg.text
        gen = wait_for_generation(c, sg.json()["generation_id"])
        assert gen["status"] == "succeeded"

        gen_cost = 0.1531
        chat_cost = 0.00072
        i2p_cost = 0.0126
        total = round(gen_cost + chat_cost + i2p_cost, 6)

        st = c.get("/api/system/quota").json()
        required = {
            "enabled",
            "daily_cny",
            "total_cny",
            "today_used_cny",
            "total_used_cny",
            "today_remaining_cny",
            "total_remaining_cny",
            "exceeded",
            "blocked",
            "near_daily",
            "near_total",
            "has_usage",
            "usage",
            "updated_at",
        }
        assert required.issubset(st.keys())
        assert st["enabled"] is False and st["daily_cny"] is None and st["total_cny"] is None
        assert st["today_used_cny"] == pytest.approx(total, abs=1e-6)
        assert st["total_used_cny"] == pytest.approx(total, abs=1e-6)
        assert st["today_remaining_cny"] is None and st["total_remaining_cny"] is None
        assert st["blocked"] is False and st["near_daily"] is False and st["near_total"] is False
        assert st["has_usage"] is True
        usage = st["usage"]
        assert usage["today"]["generation"] == pytest.approx(gen_cost, abs=1e-6)
        assert usage["today"]["chat_rewrite"] == pytest.approx(chat_cost, abs=1e-6)
        assert usage["today"]["img2prompt"] == pytest.approx(i2p_cost, abs=1e-6)
        assert usage["today"]["total"] == pytest.approx(total, abs=1e-6)
        assert usage["all_time"]["total"] == pytest.approx(total, abs=1e-6)

        # 开启限额：日额度 略高于已用 → near_daily；总额度 2 倍 → 未接近
        daily_cap = round(total + 0.01, 2)
        total_cap = round(total * 2, 2)
        q = c.put("/api/system/quota", json={"enabled": True, "daily_cny": daily_cap, "total_cny": total_cap})
        assert q.status_code == 200, q.text
        qj = q.json()
        assert qj["enabled"] is True and qj["daily_cny"] == daily_cap and qj["total_cny"] == total_cap
        assert qj["today_remaining_cny"] == pytest.approx(round(daily_cap - total, 6), abs=1e-4)
        assert qj["total_remaining_cny"] == pytest.approx(round(total_cap - total, 6), abs=1e-4)
        assert qj["near_daily"] is True and qj["near_total"] is False
        assert qj["exceeded"] is False and qj["blocked"] is False

        # 新额度低于今日已用：保存成功但超限标记生效
        q2 = c.put("/api/system/quota", json={"enabled": True, "daily_cny": 0.001, "total_cny": None})
        assert q2.status_code == 200
        q2j = q2.json()
        assert q2j["today_exceeded"] is True and q2j["exceeded"] is True
        assert q2j["blocked"] is True and q2j["blocked_scope"] == "daily"
        assert q2j["today_remaining_cny"] == 0.0

        # 关闭限额：只统计不拦截
        q3 = c.put("/api/system/quota", json={"enabled": False, "daily_cny": 0.001, "total_cny": 0.001})
        assert q3.status_code == 200
        assert q3.json()["blocked"] is False and q3.json()["today_used_cny"] == pytest.approx(total, abs=1e-6)

        # 花费报表用工作台自有账本（无 paid budget/report 字段）
        sj = c.get("/api/reports/spend?days=30").json()
        assert "budget" not in sj and "report" not in sj
        assert sj["workbench_usage"]["today"]["chat_rewrite"] == pytest.approx(chat_cost, abs=1e-6)
        assert sj["quota"]["total_used_cny"] == pytest.approx(total, abs=1e-6)

        # 审计有 quota.update（只记配置金额，不含密钥）
        conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
        rows = conn.execute("SELECT detail_json FROM audit_events WHERE action='quota.update'").fetchall()
        conn.close()
        assert len(rows) >= 3
        assert "daily_cny" in rows[0][0]


def test_quota_blocks_chat_and_img2prompt_total_scope_and_old_aux_cap_ignored(wb, mock_http):
    calls = _mock_anthropic(mock_http)
    cap_calls = _mock_openai_caption(mock_http)
    # 旧 aux_daily_cap_cny 不再生效：极小值也不拦（缺省不设限）
    with wb.client(config_patch={"aux_daily_cap_cny": 0.0000001}) as c:
        assert c.post("/api/models", json=_chat_payload(key="chat-a", base_url=mock_http.url)).status_code == 201
        assert c.put("/api/models/chat-a/secret", json={"value": "chat-secret-1234"}).status_code == 200
        assert c.put("/api/capabilities/chat_rewrite", json={"model_key": "chat-a"}).status_code == 200
        assert c.post("/api/models", json=_openai_payload(key="cap-a", base_url=mock_http.url + "/compatible-mode/v1")).status_code == 201
        assert c.put("/api/models/cap-a/secret", json={"value": "cap-secret-1234"}).status_code == 200
        assert c.put("/api/capabilities/img2prompt", json={"model_key": "cap-a"}).status_code == 200

        pid = _prompt(c)
        tid = c.post("/api/prompts/%d/threads" % pid, json={}).json()["id"]
        r1 = c.post("/api/threads/%d/messages" % tid, json={"content": "第一次"})
        assert r1.status_code == 200, r1.text
        assert len(calls) == 1

        # 开启总额度 0.0001（低于首条已用 0.00072）→ 对话 & 反推都被 blocked_quota(scope=total)
        q = c.put("/api/system/quota", json={"enabled": True, "daily_cny": None, "total_cny": 0.0001})
        assert q.status_code == 200, q.text
        assert q.json()["blocked_scope"] == "total"
        r2 = c.post("/api/threads/%d/messages" % tid, json={"content": "第二次"})
        assert r2.status_code == 409
        e2 = r2.json()["error"]
        assert e2["code"] == "blocked_quota" and e2["details"]["scope"] == "total"
        assert e2["details"]["cap"] == 0.0001 and e2["details"]["used"] == pytest.approx(0.00072, abs=1e-6)
        assert "总额度已用完" in e2["message"]
        assert len(calls) == 1  # 未发网络请求
        assert len(c.get("/api/threads/%d/messages" % tid).json()) == 2

        up = c.post("/api/uploads", files={"file": ("a.png", PNG, "image/png")}, data={"purpose": "img2prompt"}).json()
        r3 = c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"})
        assert r3.status_code == 409
        e3 = r3.json()["error"]
        assert e3["code"] == "blocked_quota" and e3["details"]["scope"] == "total"
        assert "总额度已用完" in e3["message"]
        assert cap_calls == [] and c.get("/api/img2prompt/history").json() == []

        # 旧 paid 状态（kill/hardstop）与本页额度无关： quota 状态不变、paid-status 仅诊断
        st = c.get("/api/system/quota").json()
        assert st["blocked"] is True and st["blocked_scope"] == "total"


def test_generation_secret_from_api_text_model_rejected_and_decoupling_with_quota(wb, mock_http, fake_dir):
    with wb.client() as c:
        # 文本模型不能用于生图（能力不相容）
        assert c.post("/api/models", json=_openai_payload(key="text-only", base_url=mock_http.url + "/v1", caps={"img2prompt": True, "chat_rewrite": False})).status_code == 201
        pid = _prompt(c)
        r_text = c.post(
            "/api/generations",
            json={"prompt_id": pid, "model_key": "text-only", "n": 1, "params": {}, "client_token": "text-gen-1"},
        )
        assert r_text.status_code == 422, r_text.text
        assert r_text.json()["error"]["code"] == "capability_mismatch"
        assert c.get("/api/generations?prompt_id=%d" % pid).json() == []

        # 旧付费守卫处于 kill/hardstop/budget=0 状态，但工作台开启允许额度的限额时仍正常提交
        fake_dir.set_behavior(
            status_override={
                "kill": {"active": True, "reason": "manual kill"},
                "hard_stops": {"minimax": {"reason": "Overdue"}},
            },
            budget_override={"total_used": 999.0, "total_cap": 0.0, "daily_used": 999.0, "daily_cap": 0.0},
        )
        q = c.put("/api/system/quota", json={"enabled": True, "daily_cny": 10.0, "total_cny": 100.0})
        assert q.status_code == 200
        rs = c.get("/api/system/paid-status?force=true")
        assert rs.status_code == 200 and rs.json()["diagnostic_only"] is True
        assert rs.json()["kill_active"] is True
        # 工作台额度状态不受旧守卫影响
        st = c.get("/api/system/quota").json()
        assert st["blocked"] is False and st["enabled"] is True
        sub = c.post(
            "/api/generations",
            json={"prompt_id": pid, "model_key": "auto-route", "n": 1, "params": {"size": "1.5K"}, "client_token": "dec-gen-1"},
        )
        assert sub.status_code == 202, sub.text
        gen = wait_for_generation(c, sub.json()["generation_id"])
        assert gen["status"] == "succeeded"
        # 旧 kill 端点也不影响工作台限额判断
        k = c.post("/api/system/kill", json={"reason": "test"})
        assert k.status_code == 200 and k.json()["diagnostic_only"] is True
        st2 = c.get("/api/system/quota").json()
        assert st2["blocked"] is False and st2["today_used_cny"] == pytest.approx(0.1531, abs=1e-4)


# ---------------------------------------------------------------- 连通测试（新后端种类）
def test_model_connectivity_new_kind_and_last_test(wb, mock_http):
    with wb.client() as c:
        assert c.post("/api/models", json=_openai_payload(key="probe-model", base_url=mock_http.url + "/v1")).status_code == 201
        # 未配置密钥：不发网络请求，返回明确中文
        mock_http.route("/v1", lambda req: (200, {}, {"ok": True}))
        r1 = c.post("/api/models/probe-model/test")
        assert r1.status_code == 200
        j1 = r1.json()
        assert j1["ok"] is False and "未配置密钥" in str(j1["detail"])
        assert mock_http.requests == []
        m1 = c.get("/api/models/probe-model").json()
        assert m1["last_test"]["ok"] is False and m1["last_test"]["tested_at"]

        # 配置密钥后 GET base_url，成功并记录最近一次结果
        secret = "probe-secret-value-5e6f"
        assert c.put("/api/models/probe-model/secret", json={"value": secret}).status_code == 200
        r2 = c.post("/api/models/probe-model/test")
        j2 = r2.json()
        assert j2["ok"] is True and j2["detail"] == {"http_status": 200}
        assert secret not in r2.text
        get_reqs = [x for x in mock_http.requests if x["path_only"] == "/v1"]
        assert len(get_reqs) == 1 and get_reqs[0]["headers"]["authorization"] == "Bearer " + secret
        m2 = c.get("/api/models/probe-model").json()
        assert m2["last_test"]["ok"] is True
        info = c.get("/api/system/info").json()
        m_info = [m for m in info["models"] if m["key"] == "probe-model"][0]
        assert m_info["last_test"]["ok"] is True
        # 日志/审计不含密钥
        log_text = (wb.home / "logs" / "workbench.log").read_text(encoding="utf-8")
        assert secret not in log_text
        conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
        rows = conn.execute("SELECT detail_json FROM audit_events WHERE action='model.test' ORDER BY id").fetchall()
        conn.close()
        assert len(rows) >= 2 and all(secret not in r[0] for r in rows)


def test_generation_resolves_capability_assignment_when_model_key_omitted(client, wb, mock_http, fake_dir):
    png = make_png(7, 7, (3, 4, 5))
    mock_http.route(
        "/generate",
        lambda req: (200, {"Content-Type": "application/json"}, {"data": [{"b64_json": base64.b64encode(png).decode()}]}),
    )
    assert client.post("/api/models", json=_http_img_payload(key="img-a", url=mock_http.url + "/generate")).status_code == 201
    assert client.put("/api/models/img-a/secret", json={"value": "img-a-secret-7788"}).status_code == 200
    # 指派为「生图」能力模型
    r_assign = client.put("/api/capabilities/t2i", json={"model_key": "img-a"})
    assert r_assign.status_code == 200 and r_assign.json()["effective_model_key"] == "img-a"
    pid = _prompt(client)
    # 省略 model_key 的估价与提交都解析到能力指派模型 img-a（而不是默认模型 auto-route）
    est = client.post("/api/generations/estimate", json={"prompt_id": pid, "n": 1, "params": {"size": "1K"}})
    assert est.status_code == 200, est.text
    assert est.json()["provider"] == "http_json" and est.json()["model"] == "img-a"
    sub = client.post(
        "/api/generations",
        json={"prompt_id": pid, "n": 1, "params": {"size": "1K"}, "client_token": "assign-gen-1"},
    )
    assert sub.status_code == 202, sub.text
    gen = wait_for_generation(client, sub.json()["generation_id"])
    assert gen["status"] == "succeeded" and gen["model_key"] == "img-a"
    assert len([r for r in mock_http.requests if r["path_only"] == "/generate"]) == 1
    assert [x for x in fake_dir.calls() if x["kind"] == "gen"] == []
    # 显式 model_key 仍可按次覆盖能力指派（用默认的 auto-route → fake paid 后端）
    sub2 = client.post(
        "/api/generations",
        json={"prompt_id": pid, "model_key": "auto-route", "n": 1, "params": {"size": "1.5K"}, "client_token": "assign-gen-2"},
    )
    assert sub2.status_code == 202, sub2.text
    gen2 = wait_for_generation(client, sub2.json()["generation_id"])
    assert gen2["status"] == "succeeded" and gen2["model_key"] == "auto-route"
    # 清除指派后回退到默认模型（auto-route 具备生图能力）
    assert client.put("/api/capabilities/t2i", json={"model_key": None}).status_code == 200
    est2 = client.post("/api/generations/estimate", json={"prompt_id": pid, "n": 1, "params": {"size": "1.5K"}})
    assert est2.status_code == 200, est2.text
    assert est2.json()["provider"] == "minimax"


# ---------------------------------------------------------------- 迁移升级
def test_migration_002_preserves_existing_data_and_foreign_keys(tmp_path, monkeypatch):
    from workbench.config import Settings
    from workbench.db import connect, migrate

    home = tmp_path / "upgrade-home"
    home.mkdir()
    db_path = home / "workbench.sqlite3"
    migrations_dir = Path(__file__).resolve().parents[1] / "workbench" / "migrations"
    conn = sqlite3.connect(str(db_path))
    conn.executescript((migrations_dir / "001_init.sql").read_text(encoding="utf-8"))
    conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    conn.execute("INSERT INTO schema_migrations VALUES (1, '2026-12-29T00:00:00+08:00')")
    conn.execute("INSERT INTO prompts(title, created_at, updated_at) VALUES ('旧提示词','t','t')")
    conn.execute(
        "INSERT INTO prompt_versions(prompt_id, version_no, positive, source, content_hash, created_at) VALUES (1,1,'p','manual','h','t')"
    )
    conn.execute(
        "INSERT INTO model_configs(key,display_name,backend_kind,enabled,is_default,capabilities_json,params_schema_json,"
        "default_params_json,backend_config_json,created_at,updated_at) VALUES "
        "('old-model','旧模型','http_json',1,1,'{\"modes\":[\"t2i\"]}','{}','{}','{}','t','t')"
    )
    conn.execute(
        "INSERT INTO generations(prompt_id,prompt_version_id,model_config_id,model_key,model_snapshot_json,"
        "prompt_positive_snapshot,params_json,mode,requested_n,task_key,status,created_at) VALUES "
        "(1,1,1,'old-model','{}','p','{}','t2i',1,'wb/1/v1/g1','succeeded','t')"
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("WB_HOME", str(home))
    monkeypatch.setenv("WB_DISABLE_KEYCHAIN", "1")
    settings = Settings.load(overrides={"disable_keychain": True})
    assert migrate(settings) == [2, 3]
    assert migrate(settings) == []
    conn = connect(settings)
    try:
        models = {r["key"]: r for r in conn.execute("SELECT * FROM model_configs")}
        assert "old-model" in models and models["old-model"]["is_default"] == 1
        assert [r["model_key"] for r in conn.execute("SELECT model_key FROM generations")] == ["old-model"]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        # 新后端种类与能力指派表可用
        conn.execute(
            "INSERT INTO model_configs(key,display_name,backend_kind,enabled,is_default,capabilities_json,"
            "params_schema_json,default_params_json,backend_config_json,created_at,updated_at) VALUES "
            "('new-openai','新','openai_compat',1,0,'{}','{}','{}','{}','t','t')"
        )
        conn.execute(
            "INSERT INTO capability_models(capability,model_key,updated_at) VALUES ('img2prompt','new-openai','t')"
        )
        assert conn.execute("SELECT model_key FROM capability_models WHERE capability='img2prompt'").fetchone()[0] == "new-openai"
    finally:
        conn.close()


# ---------------------------------------------------------------- 评审 P2/P3 回归（2026-12-29 第 1 轮修复）
def test_secrets_untrusted_file_not_overwritten(wb):
    import os

    with wb.client() as c:
        assert c.post("/api/models", json=_openai_payload(key="untrust-m1", base_url="http://127.0.0.1:9/v1")).status_code == 201
        assert c.post("/api/models", json=_openai_payload(key="untrust-m2", base_url="http://127.0.0.1:9/v1")).status_code == 201
        p = wb.home / "secrets.env"
        original = "A_KEY=aaaaaaaaaaaa\nB_KEY=bbbbbbbbbbbb\n"
        p.write_text(original, encoding="utf-8")
        os.chmod(str(p), 0o644)
        # 权限过宽：拒绝覆盖，不按空文件重写，原内容/权限不变
        r = c.put("/api/models/untrust-m1/secret", json={"value": "new-secret-value-1234"})
        assert r.status_code == 409, r.text
        err = r.json()["error"]
        assert err["code"] == "secret_store_untrusted"
        assert "权限" in err["message"] and "0600" in err["message"]
        assert p.read_text(encoding="utf-8") == original
        assert (p.stat().st_mode & 0o777) == 0o644
        assert "new-secret-value-1234" not in r.text
        # 修复为 0600 后正常保存，且保留其它 key 的行为不变
        os.chmod(str(p), 0o600)
        r2 = c.put("/api/models/untrust-m1/secret", json={"value": "new-secret-value-1234"})
        assert r2.status_code == 200, r2.text
        text = p.read_text(encoding="utf-8")
        assert "A_KEY=aaaaaaaaaaaa" in text and "B_KEY=bbbbbbbbbbbb" in text
        assert "MODEL_UNTRUST_M1_API_KEY=new-secret-value-1234" in text
        assert "new-secret-value-1234" not in r2.text

        # 符号链接：拒绝写入，保持符号链接与目标文件内容不变
        real = wb.tmp / "real-secrets-target.env"
        real_content = "C_KEY=cccccccccccc\n"
        real.write_text(real_content, encoding="utf-8")
        os.chmod(str(real), 0o600)
        p.unlink()
        os.symlink(str(real), str(p))
        r3 = c.put("/api/models/untrust-m2/secret", json={"value": "another-secret-5678"})
        assert r3.status_code == 409, r3.text
        assert r3.json()["error"]["code"] == "secret_store_untrusted"
        assert "符号链接" in r3.json()["error"]["message"]
        assert p.is_symlink()
        assert real.read_text(encoding="utf-8") == real_content
        # 评审第 1 轮 P3：运行期存储不可信时状态接口不再静默当未配置（409 明确信号）
        rg = c.get("/api/models/untrust-m2")
        assert rg.status_code == 409, rg.text
        assert rg.json()["error"]["code"] == "secret_store_untrusted"


def test_secret_masked_tail_thresholds(client):
    assert client.post("/api/models", json=_openai_payload(key="tail-model", base_url="http://127.0.0.1:9/v1")).status_code == 201
    cases = [
        ("abcd", None),  # 4 位：不显示尾号
        ("abcdefg", None),  # 7 位：不显示尾号
        ("abcdefgh", "gh"),  # 8 位：只显示末 2 位（不暴露末 4 位）
        ("abcdefghijk", "jk"),  # 11 位：末 2 位
        ("abcdefghijkl", "ijkl"),  # 12 位：末 4 位
        ("abcdefghijklmnop", "mnop"),
    ]
    for value, expected in cases:
        r = client.put("/api/models/tail-model/secret", json={"value": value})
        assert r.status_code == 200, (value, r.text)
        j = r.json()
        assert j["configured"] is True
        assert j["masked_tail"] == expected, (value, j)
        assert value not in r.text
        m = client.get("/api/models/tail-model").json()
        assert m["secret_configured"] is True and m["masked_tail"] == expected


def test_assigned_model_capability_and_kind_change_reports_incompatible(client, mock_http):
    payload = _openai_payload(key="cap-x", base_url=mock_http.url + "/v1", caps={"img2prompt": True, "chat_rewrite": False})
    assert client.post("/api/models", json=payload).status_code == 201
    assert client.put("/api/models/cap-x/secret", json={"value": "cap-x-secret-1234"}).status_code == 200
    assert client.put("/api/capabilities/img2prompt", json={"model_key": "cap-x"}).status_code == 200
    up = client.post("/api/uploads", files={"file": ("a.png", PNG, "image/png")}, data={"purpose": "img2prompt"}).json()

    # 1) 改能力：不再声明 img2prompt（改成 chat_rewrite，仍满足 openai_compat 能力非空）
    r = client.put("/api/models/cap-x", json={"capabilities": {"chat_rewrite": True, "img2prompt": False}})
    assert r.status_code == 200, r.text
    row = [x for x in client.get("/api/capabilities").json()["capabilities"] if x["capability"] == "img2prompt"][0]
    assert row["status"] == "incompatible"
    assert row["effective_model_key"] is None and row["options"] == []
    assert row["warning"] and "不再支持" in row["warning"] and "反推提示词" in row["warning"]
    blocked = client.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"})
    assert blocked.status_code == 409
    err = blocked.json()["error"]
    assert err["code"] == "model_unavailable"
    assert "不再支持" in err["message"] and "重新选择" in err["message"]
    assert mock_http.requests == []
    assert client.get("/api/img2prompt/history").json() == []

    # 2) 恢复 img2prompt 能力 → 重新 assigned
    r2 = client.put(
        "/api/models/cap-x",
        json={"capabilities": {"chat_rewrite": False, "img2prompt": True, "modes": []}},
    )
    assert r2.status_code == 200, r2.text
    row2 = [x for x in client.get("/api/capabilities").json()["capabilities"] if x["capability"] == "img2prompt"][0]
    assert row2["status"] == "assigned" and row2["effective_model_key"] == "cap-x"

    # 3) 改 kind 为 anthropic_proxy（仅支持 chat_rewrite）→ 再次 incompatible + 409
    r3 = client.put(
        "/api/models/cap-x",
        json={"backend_kind": "anthropic_proxy", "capabilities": {"chat_rewrite": True, "img2prompt": False}},
    )
    assert r3.status_code == 200, r3.text
    assert r3.json()["backend_kind"] == "anthropic_proxy"
    row3 = [x for x in client.get("/api/capabilities").json()["capabilities"] if x["capability"] == "img2prompt"][0]
    assert row3["status"] == "incompatible"
    blocked2 = client.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"})
    assert blocked2.status_code == 409 and blocked2.json()["error"]["code"] == "model_unavailable"
    assert mock_http.requests == []
    assert client.get("/api/img2prompt/history").json() == []


def test_quota_boundary_zero_negative_estimate_and_pending(wb, mock_http):
    png = make_png(6, 6)
    mock_http.route(
        "/generate",
        lambda req: (200, {"Content-Type": "application/json"}, {"data": [{"b64_json": base64.b64encode(png).decode()}]}),
    )
    # ---- 在途预占（worker 关闭：批次停留在 queued）----
    with wb.client(start_worker=False) as c0:
        p_fee = _http_img_payload(key="fee-http", url=mock_http.url + "/generate")
        assert c0.post("/api/models", json=p_fee).status_code == 201
        assert c0.put("/api/models/fee-http/secret", json={"value": "fee-secret-1234"}).status_code == 200
        p_zero = _http_img_payload(key="zero-http", url=mock_http.url + "/generate")
        p_zero["backend_config"]["pricing"] = {"unit_cny": 0}
        assert c0.post("/api/models", json=p_zero).status_code == 201
        assert c0.put("/api/models/zero-http/secret", json={"value": "zero-secret-1234"}).status_code == 200
        pid = _prompt(c0)
        assert c0.put("/api/system/quota", json={"enabled": True, "daily_cny": 0.08, "total_cny": None}).status_code == 200
        first = c0.post(
            "/api/generations",
            json={"prompt_id": pid, "model_key": "fee-http", "n": 1, "params": {"size": "1K"}, "client_token": "pend-1"},
        )
        assert first.status_code == 202, first.text
        gid1 = first.json()["generation_id"]
        st = c0.get("/api/system/quota").json()
        assert st["pending_cny"] == pytest.approx(0.05, abs=1e-6)
        # 第二单：已用(0)+在途预占(0.05)+本次预估(0.05) > 0.08 → 拦截
        second = c0.post(
            "/api/generations",
            json={"prompt_id": pid, "model_key": "fee-http", "n": 1, "params": {"size": "1K"}, "client_token": "pend-2"},
        )
        assert second.status_code == 409
        err = second.json()["error"]
        assert err["code"] == "blocked_quota"
        assert err["details"]["scope"] == "daily"
        assert err["details"]["pending_cny"] == pytest.approx(0.05, abs=1e-6)
        assert err["details"]["recorded_used"] == 0
        assert err["details"]["used"] == pytest.approx(0.05, abs=1e-6)
        assert "在途预占" in err["message"]
        # 上限降到 0.05：在途预占已占满，零估价模型也被拦（已用达到上限）
        assert c0.put("/api/system/quota", json={"enabled": True, "daily_cny": 0.05, "total_cny": None}).status_code == 200
        zero_sub = c0.post(
            "/api/generations",
            json={"prompt_id": pid, "model_key": "zero-http", "n": 1, "params": {"size": "1K"}, "client_token": "pend-zero"},
        )
        assert zero_sub.status_code == 409 and zero_sub.json()["error"]["code"] == "blocked_quota"
        # 取消排队批次 → 在途预占清零
        assert c0.post("/api/generations/%d/cancel" % gid1).status_code == 200
        assert c0.get("/api/system/quota").json()["pending_cny"] == 0

    # ---- 已记账边界 / 零与负估价 / est>0 边界 ----
    with wb.client() as c:
        p_neg = _http_img_payload(key="neg-http", url=mock_http.url + "/generate")
        p_neg["backend_config"]["pricing"] = {"unit_cny": -5}
        assert c.post("/api/models", json=p_neg).status_code == 201
        assert c.put("/api/models/neg-http/secret", json={"value": "neg-secret-1234"}).status_code == 200
        pid = _prompt(c)
        # 负估价被钳到 0
        est_neg = c.post("/api/generations/estimate", json={"prompt_id": pid, "model_key": "neg-http", "n": 1, "params": {"size": "1K"}})
        assert est_neg.status_code == 200, est_neg.text
        assert est_neg.json()["unit_cost_cny"] == 0.0 and est_neg.json()["est_total_cny"] == 0.0
        assert c.put("/api/system/quota", json={"enabled": True, "daily_cny": 0.20, "total_cny": None}).status_code == 200
        # 先完成 fee n=2 → 已记账 0.10
        r = c.post(
            "/api/generations",
            json={"prompt_id": pid, "model_key": "fee-http", "n": 2, "params": {"size": "1K"}, "client_token": "bnd-1"},
        )
        assert r.status_code == 202, r.text
        g = wait_for_generation(c, r.json()["generation_id"])
        assert g["status"] == "succeeded" and g["total_cost_cny"] == pytest.approx(0.10, abs=1e-6)
        # est>0 边界：0.10+0.05<=0.20 放行；0.15+0.05==0.20 仍放行（仅严格大于才拦）
        r2 = c.post(
            "/api/generations",
            json={"prompt_id": pid, "model_key": "fee-http", "n": 1, "params": {"size": "1K"}, "client_token": "bnd-2"},
        )
        assert r2.status_code == 202, r2.text
        assert wait_for_generation(c, r2.json()["generation_id"])["total_cost_cny"] == pytest.approx(0.05, abs=1e-6)
        r3 = c.post(
            "/api/generations",
            json={"prompt_id": pid, "model_key": "fee-http", "n": 1, "params": {"size": "1K"}, "client_token": "bnd-3"},
        )
        assert r3.status_code == 202, r3.text
        assert wait_for_generation(c, r3.json()["generation_id"])["total_cost_cny"] == pytest.approx(0.05, abs=1e-6)
        st = c.get("/api/system/quota").json()
        assert st["today_used_cny"] == pytest.approx(0.20, abs=1e-6)
        # 已用恰好等于上限：est>0 被拦
        r4 = c.post(
            "/api/generations",
            json={"prompt_id": pid, "model_key": "fee-http", "n": 1, "params": {"size": "1K"}, "client_token": "bnd-4"},
        )
        assert r4.status_code == 409 and r4.json()["error"]["code"] == "blocked_quota"
        # 已用恰好等于上限：est=0（零单价模型）也被拦
        r5 = c.post(
            "/api/generations",
            json={"prompt_id": pid, "model_key": "zero-http", "n": 1, "params": {"size": "1K"}, "client_token": "bnd-5"},
        )
        assert r5.status_code == 409
        e5 = r5.json()["error"]
        assert e5["code"] == "blocked_quota" and e5["details"]["scope"] == "daily"
        assert e5["details"]["used"] == pytest.approx(0.20, abs=1e-6) and e5["details"]["cap"] == 0.20
        # 负估价被钳到 0 后同样被拦（不会以负估价放行）
        r6 = c.post(
            "/api/generations",
            json={"prompt_id": pid, "model_key": "neg-http", "n": 1, "params": {"size": "1K"}, "client_token": "bnd-6"},
        )
        assert r6.status_code == 409 and r6.json()["error"]["code"] == "blocked_quota"
        # 预估接口同样返回 quota_block（est=0 且已用==上限）
        est_zero = c.post("/api/generations/estimate", json={"prompt_id": pid, "model_key": "zero-http", "n": 1, "params": {"size": "1K"}})
        assert est_zero.status_code == 200
        assert est_zero.json()["quota_block"]["scope"] == "daily"


def test_generation_capability_resolution_uses_default_params_mode(client, mock_http):
    png = make_png(5, 5)
    mock_http.route(
        "/generate",
        lambda req: (200, {"Content-Type": "application/json"}, {"data": [{"b64_json": base64.b64encode(png).decode()}]}),
    )
    p = _http_img_payload(key="edit-only", url=mock_http.url + "/generate")
    p["capabilities"] = {
        "modes": ["edit"],
        "max_n": 1,
        "supports_refs": True,
        "max_refs": 2,
        "supports_negative": False,
        "supports_seed": False,
    }
    p["params_schema"] = {
        "version": 1,
        "params": [
            {"key": "size", "type": "size", "default": "1K"},
            {"key": "n", "type": "integer", "min": 1, "max": 1, "default": 1},
            {"key": "mode", "type": "enum", "options": ["t2i", "edit"], "default": "edit"},
        ],
    }
    p["default_params"] = {"size": "1K", "n": 1, "mode": "edit"}
    assert client.post("/api/models", json=p).status_code == 201
    assert client.put("/api/models/edit-only/secret", json={"value": "edit-secret-1234"}).status_code == 200
    pid = _prompt(client)
    # 未传 mode：default_params.mode=edit 先参与能力解析（仅支持 edit 的模型应解析成功并进入 edit 校验）
    r = client.post("/api/generations/estimate", json={"prompt_id": pid, "model_key": "edit-only", "n": 1, "params": {}})
    assert r.status_code == 422, r.text
    assert "参考图" in r.json()["error"]["message"]
    up = client.post(
        "/api/uploads", files={"file": ("ref.png", png, "image/png")}, data={"purpose": "edit_ref"}
    ).json()
    r2 = client.post(
        "/api/generations/estimate",
        json={"prompt_id": pid, "model_key": "edit-only", "n": 1, "params": {}, "ref_upload_ids": [up["upload_id"]]},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["unit_cost_cny"] == 0.05 and r2.json()["est_total_cny"] == 0.05
