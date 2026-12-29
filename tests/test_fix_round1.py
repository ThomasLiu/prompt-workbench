"""回归测试：exit 17 超时→uncertain 及安全/一致性加固项。"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import socket
import time
import types

import pytest

from conftest import wait_for_generation, wait_for_run
from testutil import make_png

POSITIVE = "一只戴红色围巾的橘猫，雨夜霓虹街头，近景，电影感"


def _prompt(client, positive=POSITIVE, title="修复回归"):
    r = client.post("/api/prompts", json={"title": title, "positive": positive})
    assert r.status_code == 201, r.text
    d = r.json()
    return d["prompt"]["id"], d["head_version"]["id"]


def _submit(client, pid, token, n=1, params=None, model_key="auto-route", **extra):
    body = {
        "prompt_id": pid,
        "model_key": model_key,
        "n": n,
        "params": params if params is not None else {"size": "1.5K"},
        "client_token": token,
    }
    body.update(extra)
    return client.post("/api/generations", json=body)


def _write_secret(wb, name: str, value: str):
    p = wb.home / "secrets.env"
    p.write_text("%s=%s\n" % (name, value), encoding="utf-8")
    os.chmod(str(p), 0o600)


def _http_model_payload(url: str, key: str = "fix-http", raw_enabled: bool = True):
    return {
        "key": key,
        "display_name": "Fix HTTP 模型",
        "backend_kind": "http_json",
        "enabled": True,
        "is_default": False,
        "capabilities": {
            "modes": ["t2i"],
            "max_n": 2,
            "supports_negative": True,
            "supports_seed": False,
            "supports_refs": False,
            "max_refs": 0,
            "sizes": ["1K"],
        },
        "params_schema": {
            "version": 1,
            "groups": [
                {"id": "basic", "label": "基础", "params": ["size", "n"]},
                {"id": "advanced", "label": "高级", "collapsed": True, "params": ["negative_prompt", "steps"]},
            ],
            "params": [
                {"key": "size", "label": "尺寸", "type": "size", "default": "1K", "options": ["1K"]},
                {"key": "n", "label": "张数", "type": "integer", "min": 1, "max": 2, "default": 1},
                {"key": "negative_prompt", "label": "负向", "type": "textarea", "default": ""},
                {"key": "steps", "label": "步数", "type": "integer", "min": 1, "max": 50, "default": 20},
            ],
            "raw_passthrough": {"enabled": raw_enabled, "label": "额外 JSON"},
        },
        "default_params": {"size": "1K", "n": 1, "steps": 20},
        "backend_config": {
            "url": url,
            "method": "POST",
            "timeout_s": 10,
            "headers": {"Authorization": "Bearer {{secret:MOCK_API_KEY}}", "Content-Type": "application/json"},
            "body_template": {
                "model": "mock-img-v1",
                "input": {"prompt": "{{positive}}", "negative_prompt": "{{param.negative_prompt}}"},
                "parameters": {"size": "{{param.size}}", "steps": "{{param.steps}}", "n": "{{param.n}}"},
            },
            "passthrough_path": "parameters",
            "response": {"images_path": "data[].b64_json"},
            "pricing": {"unit_cny": 0.05},
            "daily_cap_cny": 5,
            "total_cap_cny": 20,
        },
    }


def _comfyui_payload(url: str, key: str = "fix-comfy", raw_enabled: bool = False):
    return {
        "key": key,
        "display_name": "Fix ComfyUI 模型",
        "backend_kind": "comfyui",
        "enabled": True,
        "is_default": False,
        "capabilities": {"modes": ["t2i"], "max_n": 2, "supports_negative": False, "supports_refs": False, "max_refs": 0},
        "params_schema": {
            "version": 1,
            "groups": [{"id": "basic", "label": "基础", "params": ["size", "steps", "n"]}],
            "params": [
                {"key": "size", "label": "尺寸", "type": "string", "default": "1K"},
                {"key": "steps", "label": "步数", "type": "integer", "min": 1, "max": 50, "default": 20},
                {"key": "n", "label": "张数", "type": "integer", "min": 1, "max": 2, "default": 1},
            ],
            "raw_passthrough": {"enabled": raw_enabled, "label": "额外 JSON"},
        },
        "default_params": {"size": "1K", "steps": 20, "n": 1},
        "backend_config": {
            "kind": "comfyui",
            "base_url": url,
            "timeout_s": 5,
            "poll_timeout_s": 2,
            "workflow_template": {
                "6": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
                "3": {"class_type": "KSampler", "inputs": {"steps": 10}},
            },
            "node_map": {
                "6": {"inputs": {"text": "{{positive}}"}},
                "3": {"inputs": {"steps": "{{param.steps}}"}},
            },
        },
    }


def _setup_llm(mock_http, monkeypatch, responder, usage=(120, 60)):
    state = {"calls": []}

    def handler(req):
        body = json.loads(req["body"].decode("utf-8"))
        idx = len(state["calls"])
        state["calls"].append({"body": body, "headers": req["headers"]})
        resp = {
            "content": [{"type": "text", "text": responder(body, idx)}],
            "usage": {"input_tokens": usage[0], "output_tokens": usage[1]},
            "model": "deepseek-v4.1-flash-1214",
        }
        return 200, {"Content-Type": "application/json"}, resp

    mock_http.route("/v1/messages", handler)
    return state


def _configure_chat(
    client,
    base_url,
    *,
    key="chat-model",
    token="mock-token-fix",
    model_name="claude-sonnet-5",
    timeout_s=60,
    secret=True,
    assign=True,
):
    r = client.post(
        "/api/models",
        json={
            "key": key,
            "display_name": "对话改写模型",
            "backend_kind": "anthropic_proxy",
            "enabled": True,
            "model_name": model_name,
            "capabilities": {"chat_rewrite": True, "img2prompt": False, "max_n": 1},
            "params_schema": {"version": 1, "params": []},
            "default_params": {},
            "backend_config": {
                "base_url": base_url,
                "max_tokens": 1200,
                "timeout_s": timeout_s,
                "cost_cny_per_1k_in": 0.002,
                "cost_cny_per_1k_out": 0.008,
            },
        },
    )
    assert r.status_code == 201, r.text
    if secret:
        rs = client.put("/api/models/%s/secret" % key, json={"value": token})
        assert rs.status_code == 200, rs.text
    if assign:
        ra = client.put("/api/capabilities/chat_rewrite", json={"model_key": key})
        assert ra.status_code == 200, ra.text
    return r.json()


def _configure_caption(client, base_url, *, key="caption-model", token="k-fix-caption", timeout_s=45, secret=True, assign=True):
    r = client.post(
        "/api/models",
        json={
            "key": key,
            "display_name": "反推模型",
            "backend_kind": "openai_compat",
            "enabled": True,
            "model_name": "qwen3-vl-plus",
            "capabilities": {"img2prompt": True, "max_n": 1},
            "params_schema": {"version": 1, "params": []},
            "default_params": {},
            "backend_config": {
                "base_url": base_url,
                "max_tokens": 600,
                "timeout_s": timeout_s,
                "temperature": 0.1,
                "cost_cny_per_1k_in": 0.01,
                "cost_cny_per_1k_out": 0.03,
            },
        },
    )
    assert r.status_code == 201, r.text
    if secret:
        rs = client.put("/api/models/%s/secret" % key, json={"value": token})
        assert rs.status_code == 200, rs.text
    if assign:
        ra = client.put("/api/capabilities/img2prompt", json={"model_key": key})
        assert ra.status_code == 200, ra.text
    return r.json()


def _patch_model(client, key, **backend_overrides):
    cur = client.get("/api/models/%s" % key).json()
    bc = dict(cur["backend_config"])
    bc.update(backend_overrides)
    r = client.put("/api/models/%s" % key, json={"backend_config": bc})
    assert r.status_code == 200, r.text


def _closed_local_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ============================================================ P1-1
@pytest.mark.parametrize(
    "msg",
    [
        "timed out（provider=minimax model=MiniMax-H3-Image task_key=wb/1/v1/g1）",
        "The read operation timed out",
        "operation timed out",
        "read timeout",
        "请求超时",
    ],
)
def test_p1_1_map_exit17_timeout_texts_uncertain(msg):
    from workbench.backends.paid_imagegen import map_exit

    status, code, _ = map_exit(17, {"message": msg, "code_name": "UPSTREAM_FAILURE_OR_MISSING_KEY"})
    assert status == "uncertain"
    assert code == "E_UPSTREAM"


def test_p1_1_map_exit17_non_timeout_still_failed():
    from workbench.backends.paid_imagegen import map_exit

    status, code, _ = map_exit(17, {"message": "HTTP 500 Internal Server Error", "code_name": "UPSTREAM_FAILURE_OR_MISSING_KEY"})
    assert status == "failed"
    assert code == "E_UPSTREAM"


def test_p1_1_real_timed_out_text_end_to_end(client, fake_dir):
    fake_dir.set_behavior(
        exit_code=17,
        stderr_message="timed out（provider=minimax model=MiniMax-H3-Image task_key=wb/live/v1/g1）",
    )
    pid, _ = _prompt(client)
    gid = _submit(client, pid, "p1-1-timed-out").json()["generation_id"]
    gen = wait_for_generation(client, gid)
    it = gen["items"][0]
    assert it["status"] == "uncertain"
    assert it["error_code"] == "E_UPSTREAM"
    assert "timed out" in it["error_message"]
    assert gen["status"] == "failed"


# ============================================================ P2-1 / P2-3
def test_p2_1_seedream_readonly_structural_and_update_preserves_provider(client, fake_dir):
    m = client.get("/api/models/seedream-readonly").json()
    assert m["provider"] == "seedream" and m["enabled"] is False
    # 仅改显示名：provider 必须保持 seedream
    up = client.put("/api/models/seedream-readonly", json={"display_name": "改名后的只读说明"})
    assert up.status_code == 200, up.text
    assert up.json()["provider"] == "seedream"
    assert up.json()["display_name"] == "改名后的只读说明"
    # 启用后仍结构性不可执行
    en = client.post("/api/models/seedream-readonly/disable", json={"enabled": True})
    assert en.status_code == 200
    assert en.json()["enabled"] is True and en.json()["provider"] == "seedream"
    pid, _ = _prompt(client)
    est = client.post(
        "/api/generations/estimate",
        json={"prompt_id": pid, "model_key": "seedream-readonly", "n": 1, "params": {"size": "1.5K"}},
    )
    assert est.status_code == 409
    assert est.json()["error"]["code"] == "model_not_executable"
    sub = _submit(client, pid, "p2-1-readonly", model_key="seedream-readonly")
    assert sub.status_code == 409
    assert sub.json()["error"]["code"] == "model_not_executable"
    assert [x for x in fake_dir.calls() if x["kind"] == "gen"] == []
    # 不允许把只读行改成 provider=auto
    bad = client.put("/api/models/seedream-readonly", json={"provider": "auto"})
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "model_config_invalid"


def test_p2_3_paid_provider_seedream_with_note_rejected(client):
    payload = {
        "key": "paid-seedream-note",
        "display_name": "带 note 的 seedream",
        "backend_kind": "paid_imagegen",
        "capabilities": {"modes": ["t2i"], "max_n": 1},
        "params_schema": {"version": 1, "params": [{"key": "size", "type": "size", "default": "1.5K"}]},
        "default_params": {"size": "1.5K"},
        "backend_config": {"paid_bot": "bot-12", "provider": "seedream", "note": "readonly 说明"},
    }
    r = client.post("/api/models", json=payload)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "model_config_invalid"

    auto = client.get("/api/models/auto-route").json()
    bc = dict(auto["backend_config"])
    bc["provider"] = "seedream"
    bc["note"] = "试图绕过"
    r2 = client.put("/api/models/auto-route", json={"backend_config": bc})
    assert r2.status_code == 422
    assert r2.json()["error"]["code"] == "model_config_invalid"
    assert client.get("/api/models/auto-route").json()["provider"] == "auto"


# ============================================================ P2-2
def test_p2_2_null_caps_accepted_and_legacy_null_safe(client, wb, mock_http):
    base = _http_model_payload(mock_http.url + "/generate")
    # 旧模型级限额字段收口：null / 缺省 = 不设限，允许保存
    for cap_key in ("daily_cap_cny", "total_cap_cny", "single_max_cny"):
        ok = json.loads(json.dumps(base))
        ok["key"] = "nullcap-" + cap_key
        ok["backend_config"][cap_key] = None
        r = client.post("/api/models", json=ok)
        assert r.status_code == 201, (cap_key, r.text)
        assert r.json()["backend_config"][cap_key] is None
    # 负值同样拒绝
    bad_neg = json.loads(json.dumps(base))
    bad_neg["key"] = "negcap"
    bad_neg["backend_config"]["daily_cap_cny"] = -1
    assert client.post("/api/models", json=bad_neg).status_code == 422

    # 历史脏数据（DB 里为 null）不产生默认限额、不拦截提交
    _write_secret(wb, "MOCK_API_KEY", "k-null-cap")
    png = make_png(8, 8)
    mock_http.route("/generate", lambda req: (200, {}, {"data": [{"b64_json": base64.b64encode(png).decode()}]}))
    assert client.post("/api/models", json=base).status_code == 201
    conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
    row = conn.execute("SELECT backend_config_json FROM model_configs WHERE key='fix-http'").fetchone()
    bc = json.loads(row[0])
    bc["daily_cap_cny"] = None
    bc["total_cap_cny"] = None
    bc["single_max_cny"] = None
    conn.execute("UPDATE model_configs SET backend_config_json=? WHERE key='fix-http'", (json.dumps(bc),))
    conn.commit()
    conn.close()
    pid, _ = _prompt(client)
    for i in range(3):
        sub = _submit(client, pid, "p2-2-legacy-%d" % i, n=1, params={"size": "1K"}, model_key="fix-http")
        assert sub.status_code == 202, sub.text
        gen = wait_for_generation(client, sub.json()["generation_id"])
        assert gen["status"] == "succeeded"


# ============================================================ P2-4
def test_p2_4_comfyui_raw_passthrough_rejected(client, mock_http):
    bad = _comfyui_payload(mock_http.url, key="comfy-raw-on", raw_enabled=True)
    r = client.post("/api/models", json=bad)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "model_config_invalid"

    ok = _comfyui_payload(mock_http.url, key="comfy-raw-off", raw_enabled=False)
    assert client.post("/api/models", json=ok).status_code == 201
    pid, _ = _prompt(client)
    est = client.post(
        "/api/generations/estimate",
        json={
            "prompt_id": pid,
            "model_key": "comfy-raw-off",
            "n": 1,
            "params": {"size": "1K", "steps": 20, "raw_passthrough": {"x": 1}},
        },
    )
    assert est.status_code == 422
    assert est.json()["error"]["code"] == "raw_passthrough_not_allowed"


# ============================================================ P2-5
def test_p2_5_rate_validation_and_sliding_window_throttle(wb, mock_http, monkeypatch):
    base = _http_model_payload(mock_http.url + "/generate")
    ok_model = json.loads(json.dumps(base))
    ok_model["key"] = "rate-ok"
    ok_model["backend_config"]["rate"] = {"max_per_minute": 6, "min_interval_s": 10, "max_concurrent": 1}
    with wb.client() as c:
        r = c.post("/api/models", json=ok_model)
        assert r.status_code == 201, r.text
        for i, bad_rate in enumerate(
            [
                {"max_per_minute": 0},
                {"min_interval_s": -1},
                {"max_concurrent": 0},
                {"unknown_field": 1},
            ]
        ):
            bad = json.loads(json.dumps(base))
            bad["key"] = "rate-bad-%d" % i
            bad["backend_config"]["rate"] = bad_rate
            rr = c.post("/api/models", json=bad)
            assert rr.status_code == 422, (bad_rate, rr.text)
            assert rr.json()["error"]["code"] == "model_config_invalid"

    # 直接单测队列限频：max_per_minute=1 时第二次调用需等到第 1 次满 60s
    import workbench.queue as qmod
    from workbench.config import Settings
    from workbench.queue import GenerationQueue

    settings = Settings.load(overrides=wb.config())
    q = GenerationQueue(settings, None)
    clock = {"t": 1000.0}
    sleeps: list[float] = []

    async def fake_sleep(d):
        sleeps.append(round(float(d), 3))
        clock["t"] += float(d)

    monkeypatch.setattr(qmod, "asyncio", types.SimpleNamespace(sleep=fake_sleep))
    monkeypatch.setattr(qmod, "time", types.SimpleNamespace(monotonic=lambda: clock["t"]))
    q._model_last_call["m"] = 1000.0
    q._model_call_times["m"] = [1000.0]
    snap = {"key": "m", "backend_config": {"rate": {"max_per_minute": 1}}}
    coro = q._throttle_http(snap)
    try:
        while True:
            coro.send(None)
    except StopIteration:
        pass
    assert sleeps, "max_per_minute 限频未触发等待"
    assert abs(sleeps[0] - 60.01) < 0.05
    assert clock["t"] >= 1060.0
    # 窗口已滑过：同 key 立即放行
    sleeps.clear()
    coro2 = q._throttle_http(snap)
    try:
        while True:
            coro2.send(None)
    except StopIteration:
        pass
    assert sleeps == []


# ============================================================ P2-6
def test_p2_6_backend_kind_change_blocked_while_generation_active(wb, mock_http):
    _write_secret(wb, "MOCK_API_KEY", "k-switch")
    with wb.client(start_worker=False) as c:
        http_payload = _http_model_payload(mock_http.url + "/generate", key="switch-model", raw_enabled=False)
        assert c.post("/api/models", json=http_payload).status_code == 201
        pid, _ = _prompt(c)
        sub = _submit(c, pid, "p2-6-active", n=1, params={"size": "1K"}, model_key="switch-model")
        assert sub.status_code == 202, sub.text
        gid = sub.json()["generation_id"]

        comfy = _comfyui_payload(mock_http.url, key="switch-model", raw_enabled=False)
        update_body = {
            "backend_kind": "comfyui",
            "backend_config": comfy["backend_config"],
            "params_schema": comfy["params_schema"],
            "default_params": {"size": "1K", "steps": 20, "n": 1},
        }
        r = c.put("/api/models/switch-model", json=update_body)
        assert r.status_code == 409, r.text
        assert r.json()["error"]["code"] == "model_in_use"
        assert r.json()["error"]["details"]["active_generations"] == 1
        # 取消排队批次后允许改
        cancel = c.post("/api/generations/%d/cancel" % gid)
        assert cancel.status_code == 200 and cancel.json()["status"] == "canceled"
        r2 = c.put("/api/models/switch-model", json=update_body)
        assert r2.status_code == 200, r2.text
        assert r2.json()["backend_kind"] == "comfyui"


# ============================================================ P2-7
def test_p2_7_invalid_json_retry_accumulates_cost(wb, mock_http, monkeypatch):
    state = _setup_llm(mock_http, monkeypatch, lambda body, idx: "not-json")
    with wb.client() as c:
        _configure_chat(c, mock_http.url)
        q = c.put("/api/system/quota", json={"enabled": True, "daily_cny": 0.001, "total_cny": None})
        assert q.status_code == 200, q.text
        pid, _ = _prompt(c)
        tid = c.post("/api/prompts/%d/threads" % pid, json={}).json()["id"]
        r = c.post("/api/threads/%d/messages" % tid, json={"content": "改亮一点"})
        assert r.status_code == 502
        assert r.json()["error"]["code"] == "llm_invalid_output"
        assert len(state["calls"]) == 2
        msgs = c.get("/api/threads/%d/messages" % tid).json()
        assert len(msgs) == 2
        a = msgs[-1]
        assert a["error"] == "invalid_json"
        # 每次 0.00072，重试一次应累加为 0.00144（tokens 也累加）
        assert a["cost_cny"] == pytest.approx(0.00144, abs=1e-9)
        assert a["tokens_in"] == 240 and a["tokens_out"] == 120
        # 累计费用已超过工作台日额度 0.001 → 下一条被 409 blocked_quota 拦截
        r2 = c.post("/api/threads/%d/messages" % tid, json={"content": "再来一次"})
        assert r2.status_code == 409
        assert r2.json()["error"]["code"] == "blocked_quota"
        assert r2.json()["error"]["details"]["scope"] == "daily"
        assert len(state["calls"]) == 2


# ============================================================ P2-8
def test_p2_8_chat_adopt_conflict_and_duplicate_rollback(client, wb, mock_http, monkeypatch):
    # 1) 重复内容（候选 == base）→ create_version 在事务内抛 409；adopted_version_id 不得被写、不新增版本
    _setup_llm(
        mock_http,
        monkeypatch,
        lambda body, idx: json.dumps({"reply": "未改动", "positive": POSITIVE, "negative": "", "note": ""}, ensure_ascii=False),
    )
    _configure_chat(client, mock_http.url)
    pid, v1 = _prompt(client)
    tid = client.post("/api/prompts/%d/threads" % pid, json={}).json()["id"]
    r = client.post("/api/threads/%d/messages" % tid, json={"content": "原样返回"})
    assert r.status_code == 200, r.text
    mid = r.json()["assistant_message"]["id"]
    ad = client.post("/api/chat/messages/%d/adopt" % mid, json={})
    assert ad.status_code == 409
    assert ad.json()["error"]["code"] == "duplicate_version"
    msgs = client.get("/api/threads/%d/messages" % tid).json()
    a = [m for m in msgs if m["id"] == mid][0]
    assert a["adopted_version_id"] is None
    detail = client.get("/api/prompts/%d" % pid).json()
    assert len(detail["versions"]) == 1
    assert detail["prompt"]["head_version_id"] == v1

    # 2) 已采纳标志被并发写入（DB 预置）→ adopt 先 409，且不产生孤儿版本
    _setup_llm(
        mock_http,
        monkeypatch,
        lambda body, idx: json.dumps(
            {"reply": "改好了", "positive": "一个全新的候选提示词", "negative": "", "note": ""}, ensure_ascii=False
        ),
    )
    r2 = client.post("/api/threads/%d/messages" % tid, json={"content": "换一个"})
    mid2 = r2.json()["assistant_message"]["id"]
    conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
    conn.execute("UPDATE chat_messages SET adopted_version_id=? WHERE id=?", (v1, mid2))
    conn.commit()
    conn.close()
    before = len(client.get("/api/prompts/%d" % pid).json()["versions"])
    ad2 = client.post("/api/chat/messages/%d/adopt" % mid2, json={})
    assert ad2.status_code == 409
    assert ad2.json()["error"]["code"] == "already_adopted"
    after = len(client.get("/api/prompts/%d" % pid).json()["versions"])
    assert after == before == 1


def test_p2_8_img2prompt_adopt_idempotent_no_extra_rows(wb, mock_http):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        text = json.dumps({"description": "d", "positive": "雨夜巷子，青石板路", "negative": "", "tags": []}, ensure_ascii=False)
        return 200, {}, {"choices": [{"message": {"role": "assistant", "content": text}}], "usage": {"prompt_tokens": 100, "completion_tokens": 20}, "model": "qwen3-vl-plus"}

    mock_http.route("/compatible-mode/v1/chat/completions", handler)
    with wb.client() as c:
        _configure_caption(c, mock_http.url + "/compatible-mode/v1", token="k-idem-1")
        png = make_png(6, 6)
        up = c.post("/api/uploads", files={"file": ("a.png", png, "image/png")}, data={"purpose": "img2prompt"}).json()
        run = wait_for_run(c, c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"}).json()["run_id"])
        assert run["status"] == "succeeded"
        ad1 = c.post("/api/img2prompt/%d/adopt" % run["run_id"], json={"target": "new", "title": "反推1"})
        assert ad1.status_code == 201
        pid = ad1.json()["prompt_id"]
        calls_before = calls["n"]
        # 重复 adopt 同一 run → 409 already_adopted，不新建提示词/版本，不覆盖 run 指向
        ad2 = c.post("/api/img2prompt/%d/adopt" % run["run_id"], json={"target": "new", "title": "反推2"})
        assert ad2.status_code == 409
        assert ad2.json()["error"]["code"] == "already_adopted"
        assert ad2.json()["error"]["details"]["created_prompt_id"] == pid
        ad3 = c.post("/api/img2prompt/%d/adopt" % run["run_id"], json={"target": "existing", "prompt_id": pid})
        assert ad3.status_code == 409 and ad3.json()["error"]["code"] == "already_adopted"
        prompts = c.get("/api/prompts").json()
        assert len(prompts) == 1 and prompts[0]["id"] == pid and prompts[0]["versions_count"] == 1
        run_after = c.get("/api/img2prompt/%d" % run["run_id"]).json()
        assert run_after["created_prompt_id"] == pid
        assert run_after["created_version_id"] == ad1.json()["version_id"]
        assert calls["n"] == calls_before


# ============================================================ P2-9
def test_p2_9_llm_unavailable_leaves_no_user_row_and_next_send_single_instruction(wb, mock_http, monkeypatch):
    closed = _closed_local_port()
    with wb.client() as c:
        _configure_chat(c, "http://127.0.0.1:%d" % closed)
        pid, _ = _prompt(c)
        tid = c.post("/api/prompts/%d/threads" % pid, json={}).json()["id"]
        r = c.post("/api/threads/%d/messages" % tid, json={"content": "把背景改蓝"})
        assert r.status_code == 502
        assert r.json()["error"]["code"] == "llm_unavailable"
        assert c.get("/api/threads/%d/messages" % tid).json() == []

        # 改成可用 mock LLM 后重发同一条指令：上下文中只出现一次，不应叠加成两条
        state = _setup_llm(
            mock_http,
            monkeypatch,
            lambda body, idx: json.dumps(
                {"reply": "把背景改为蓝色", "positive": "橘猫，蓝色背景", "negative": "", "note": ""}, ensure_ascii=False
            ),
        )
        _patch_model(c, "chat-model", base_url=mock_http.url)
        r2 = c.post("/api/threads/%d/messages" % tid, json={"content": "把背景改蓝"})
        assert r2.status_code == 200, r2.text
        assert len(state["calls"]) == 1
        msgs = state["calls"][0]["body"]["messages"]
        joined = "\n".join(m["content"] for m in msgs)
        assert joined.count("把背景改蓝") == 1
        stored = c.get("/api/threads/%d/messages" % tid).json()
        assert len(stored) == 2 and [m["role"] for m in stored] == ["user", "assistant"]


# ============================================================ P2-10
def test_p2_10_process_run_unexpected_exception_marks_failed(wb, mock_http, monkeypatch):
    mock_http.route("/compatible-mode/v1/chat/completions", lambda req: (200, {}, {}))
    monkeypatch.setattr("workbench.services.img2prompt.make_caption_adapter", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("adapter boom")))
    with wb.client() as c:
        _configure_caption(c, mock_http.url + "/compatible-mode/v1", token="k-boom")
        png = make_png(5, 5)
        up = c.post("/api/uploads", files={"file": ("a.png", png, "image/png")}, data={"purpose": "img2prompt"}).json()
        r = c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"})
        assert r.status_code == 202
        run = wait_for_run(c, r.json()["run_id"])
        assert run["status"] == "failed"
        assert "E_INTERNAL" in (run["error"] or "")
        assert run["finished_at"]


def test_p2_10_timeout_retry_has_no_json_retry_hint(wb, mock_http):
    state = {"texts": []}

    def slow(req):
        body = json.loads(req["body"].decode())
        state["texts"].append(body["messages"][1]["content"][0]["text"])
        time.sleep(0.35)
        return 200, {}, {
            "choices": [{"message": {"role": "assistant", "content": json.dumps({"positive": "x", "negative": "", "tags": []})}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }

    mock_http.route("/compatible-mode/v1/chat/completions", slow)
    with wb.client() as c:
        _configure_caption(c, mock_http.url + "/compatible-mode/v1", token="k-timeout-hint", timeout_s=0.1)
        png = make_png(5, 5)
        up = c.post("/api/uploads", files={"file": ("a.png", png, "image/png")}, data={"purpose": "img2prompt"}).json()
        run = wait_for_run(
            c,
            c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"}).json()["run_id"],
            timeout=6,
        )
        assert run["status"] == "failed"
        assert "E_TIMEOUT" in (run["error"] or "")
        assert len(state["texts"]) == 2
        assert "上次输出不是合法 JSON" not in state["texts"][1]
        assert state["texts"][0] == state["texts"][1]


def test_p2_10_startup_recovers_orphan_runs(wb, fake_dir):
    with wb.client(start_worker=False) as c:
        up = c.post("/api/uploads", files={"file": ("a.png", make_png(5, 5), "image/png")}, data={"purpose": "img2prompt"}).json()
    conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
    ts = "2026-12-29T00:00:00+08:00"
    cur = conn.execute(
        "INSERT INTO img2prompt_runs(upload_id, style, extra_instruction, vlm_key, vlm_model, status, cost_cny, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (up["upload_id"], "zh_natural", "", "dashscope-qwen-vl", "qwen3-vl-plus", "running", 0.0, ts),
    )
    rid_running = cur.lastrowid
    cur2 = conn.execute(
        "INSERT INTO img2prompt_runs(upload_id, style, extra_instruction, vlm_key, vlm_model, status, cost_cny, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (up["upload_id"], "zh_natural", "", "dashscope-qwen-vl", "qwen3-vl-plus", "queued", 0.0, ts),
    )
    rid_queued = cur2.lastrowid
    conn.commit()
    conn.close()
    with wb.client() as c2:
        for rid in (rid_running, rid_queued):
            run = c2.get("/api/img2prompt/%d" % rid).json()
            assert run["status"] == "failed"
            assert "E_RESTART" in (run["error"] or "")
            assert run["finished_at"]


# ============================================================ P2-11
def test_p2_11_wildcard_bind_with_token_allows_lan_hosts(wb):
    with wb.client(token="tok-wild-1", bind_host="0.0.0.0", bind_port=8765) as c:
        # 无 token：LAN Host 应走 401 鉴权，而不是 400 invalid_host
        r = c.get("/api/health", headers={"Host": "192.168.31.20:8765"})
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "unauthorized"
        r2 = c.get("/api/health", headers={"Host": "192.168.31.20:8765", "X-WB-Token": "tok-wild-1"})
        assert r2.status_code == 200
        r3 = c.get("/api/health", headers={"Host": "rebind.evil:8765", "X-WB-Token": "tok-wild-1"})
        assert r3.status_code == 200
    # 回环绑定 + 无 token：Host 白名单仍严格
    with wb.client() as c2:
        assert c2.get("/api/health", headers={"Host": "192.168.31.20:8765"}).status_code == 400
    # extra_allowed_hosts 配置真生效
    with wb.client(config_patch={"extra_allowed_hosts": ["myhost.local:8765"]}) as c3:
        assert c3.get("/api/health", headers={"Host": "myhost.local:8765"}).status_code == 200
        assert c3.get("/api/health", headers={"Host": "other.local:8765"}).status_code == 400


# ============================================================ P2-12
def test_p2_12_origin_https_rejected(client):
    r = client.post(
        "/api/prompts", json={"title": "https origin", "positive": "p"}, headers={"Origin": "https://127.0.0.1:8765"}
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_origin"
    ok = client.post(
        "/api/prompts", json={"title": "http origin", "positive": "p"}, headers={"Origin": "http://127.0.0.1:8765"}
    )
    assert ok.status_code == 201


# ============================================================ P2-13
def test_p2_13_subprocess_env_strips_paid_vars(client, fake_dir, monkeypatch):
    monkeypatch.setenv("OPC_PAID_KILL", "1")
    monkeypatch.setenv("OPC_PAID_HOME", "/tmp/evil-paid-home")
    monkeypatch.setenv("OPC_PAID_OWNER", "1")
    monkeypatch.setenv("OPC_PAID_DRY_RUN", "1")
    monkeypatch.setenv("OPC_PAID_BOT", "bot-7")
    pid, _ = _prompt(client)
    r = _submit(client, pid, "p2-13-env")
    assert r.status_code == 202, r.text
    gen = wait_for_generation(client, r.json()["generation_id"])
    assert gen["status"] == "succeeded"
    calls = fake_dir.calls()
    assert calls
    for call in calls:
        for k, v in call["env"].items():
            assert v is None, "%s 调用的 %s 未被清除: %r" % (call.get("kind"), k, v)


# ============================================================ P2-15
def test_p2_15_prompt_file_mode_0600_argv_and_cleanup(client, wb, fake_dir):
    pid, _ = _prompt(client)
    gid = _submit(client, pid, "p2-15-argv").json()["generation_id"]
    gen = wait_for_generation(client, gid)
    assert gen["status"] == "succeeded"
    gen_calls = [x for x in fake_dir.calls() if x["kind"] == "gen"]
    assert len(gen_calls) == 1
    call = gen_calls[0]
    argv = [str(a) for a in call["argv"]]
    assert "--prompt" not in argv
    assert not any(a.startswith("--prompt=") for a in argv)
    assert "--prompt-file" in argv
    assert call["prompt_file_exists_before"] is True
    assert call["prompt_file_mode"] == 0o600
    assert call["prompt_file"] and not os.path.exists(call["prompt_file"])
    assert list((wb.home / "tmp").glob("prompt-*.txt")) == []
    assert list((wb.home / "tmp" / "out").glob("*")) == []


def test_p2_15_http_json_missing_secret_zero_request(client, wb, mock_http):
    payload = _http_model_payload(mock_http.url + "/generate", key="nosecret-http")
    assert client.post("/api/models", json=payload).status_code == 201
    mock_http.route("/generate", lambda req: (200, {}, {"data": []}))
    pid, _ = _prompt(client)
    sub = _submit(client, pid, "p2-15-nosecret", n=1, params={"size": "1K"}, model_key="nosecret-http")
    # 无密钥：提交前明确中文错误、不建批次、不发任何网络请求
    assert sub.status_code == 409, sub.text
    err = sub.json()["error"]
    assert err["code"] == "model_secret_missing"
    assert "还没配置密钥" in err["message"] and "MOCK_API_KEY" in err["message"]
    assert client.get("/api/generations?prompt_id=%d" % pid).json() == []
    assert [r for r in mock_http.requests if r["path_only"] == "/generate"] == []


# ============================================================ P2-16
def test_p2_16_docs_disabled_openapi_available(client):
    assert client.get("/api/docs").status_code == 404
    assert client.get("/api/redoc").status_code == 404
    r = client.get("/api/openapi.json")
    assert r.status_code == 200
    assert "paths" in r.json()


# ============================================================ P2-17
def test_p2_17_execute_paid_cleans_tmp_files_on_post_save_exception(wb, fake_dir, monkeypatch):
    import workbench.queue as qmod
    from workbench.config import Settings
    from workbench.paid import PaidClient
    from workbench.queue import GenerationQueue

    settings = Settings.load(overrides=wb.config())
    settings.ensure_dirs()
    q = GenerationQueue(settings, PaidClient(settings))
    item = {"id": 1, "generation_id": 1, "idx": 1, "task_key": "wb/1/v1/g1"}
    snapshot = {"backend_config": {"paid_bot": "bot-12"}}

    def boom(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(qmod, "save_output_bytes", boom)
    with pytest.raises(RuntimeError):
        q._execute_paid(item, snapshot, {"size": "1.5K"}, "正向提示词", [], "t2i")
    assert list(settings.tmp_dir.glob("prompt-*.txt")) == []
    assert list((settings.tmp_dir / "out").glob("*")) == []
