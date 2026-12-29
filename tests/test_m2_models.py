"""M2 验收：模型配置（种子/校验/脱敏/http_json 新模型不改代码/raw_passthrough）+ 预算状态代理缓存。"""

from __future__ import annotations

import base64
import json
import os
import time

from testutil import make_png, wait_until


def _write_secret(wb, name: str, value: str):
    p = wb.home / "secrets.env"
    p.write_text("%s=%s\n" % (name, value), encoding="utf-8")
    os.chmod(str(p), 0o600)


def _http_json_payload(url: str, **overrides):
    payload = {
        "key": "mock-http",
        "display_name": "Mock HTTP 模型",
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
            "raw_passthrough": {"enabled": True, "label": "额外 JSON"},
        },
        "default_params": {"size": "1K", "n": 1, "steps": 20},
        "backend_config": {
            "url": url,
            "method": "POST",
            "timeout_s": 10,
            "headers": {
                "Authorization": "Bearer {{secret:MOCK_API_KEY}}",
                "Content-Type": "application/json",
            },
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
    payload.update(overrides)
    return payload


def test_seed_models_and_sanitized_list(client):
    models = client.get("/api/models").json()
    keys = {m["key"] for m in models}
    assert {"auto-route", "seedream-readonly"}.issubset(keys)
    auto = next(m for m in models if m["key"] == "auto-route")
    assert auto["is_default"] is True and auto["enabled"] is True
    assert auto["backend_kind"] == "paid_imagegen"
    assert auto["capabilities"]["supports_negative"] is False
    assert auto["params_schema"]["params"]
    ro = next(m for m in models if m["key"] == "seedream-readonly")
    assert ro["enabled"] is False and ro["is_default"] is False

    one = client.get("/api/models/auto-route").json()
    assert one["key"] == "auto-route"
    assert client.get("/api/models/nope").status_code == 404

    # 只读说明项不可执行
    pid = client.post("/api/prompts", json={"title": "x", "positive": "测试"}).json()["prompt"]["id"]
    r = client.post(
        "/api/generations",
        json={
            "prompt_id": pid,
            "model_key": "seedream-readonly",
            "n": 1,
            "params": {"size": "1.5K"},
            "client_token": "tok-ro-1",
        },
    )
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "model_disabled"


def test_http_json_model_no_code_change_end_to_end(client, wb, mock_http):
    secret_val = "super-secret-mock-value-123"
    _write_secret(wb, "MOCK_API_KEY", secret_val)
    png_bytes = make_png(12, 12, (20, 80, 160))
    mock_http.route(
        "/generate",
        lambda req: (200, {"Content-Type": "application/json"}, {"data": [{"b64_json": base64.b64encode(png_bytes).decode()}]}),
    )

    c = client.post("/api/models", json=_http_json_payload(mock_http.url + "/generate"))
    assert c.status_code == 201, c.text
    created = c.json()
    assert created["key"] == "mock-http"
    assert created["secret_names"] == ["MOCK_API_KEY"]
    # 响应里不得出现密钥明文（配置只有占位符）
    assert secret_val not in c.text

    # 列表 / 单条 都不含密钥值
    lst = client.get("/api/models")
    assert secret_val not in lst.text
    assert "{{secret:MOCK_API_KEY}}" in lst.text
    one = client.get("/api/models/mock-http")
    assert secret_val not in one.text
    assert one.json()["secret_names"] == ["MOCK_API_KEY"]

    pid = client.post(
        "/api/prompts", json={"title": "HTTP 测试", "positive": "一只白猫，工作室灯光"}
    ).json()["prompt"]["id"]

    # 估价（http_json 用 pricing 本地计算，不调 dry-run）
    est = client.post(
        "/api/generations/estimate",
        json={"prompt_id": pid, "model_key": "mock-http", "n": 2, "params": {"size": "1K", "steps": 30}},
    )
    assert est.status_code == 200, est.text
    ej = est.json()
    assert ej["unit_cost_cny"] == 0.05
    assert ej["est_total_cny"] == 0.1
    assert ej["provider"] == "http_json"

    # 提交：带 raw_passthrough + 高级参数
    sub = client.post(
        "/api/generations",
        json={
            "prompt_id": pid,
            "model_key": "mock-http",
            "n": 2,
            "params": {
                "size": "1K",
                "negative_prompt": "模糊",
                "steps": 30,
                "raw_passthrough": {"watermark": False, "seed": 42},
            },
            "client_token": "http-json-tok-1",
        },
    )
    assert sub.status_code == 202, sub.text
    gid = sub.json()["generation_id"]
    gen = wait_until(
        lambda: (
            lambda r: r.json() if r.status_code == 200 and r.json()["status"] in ("succeeded", "partial", "failed") else None
        )(client.get("/api/generations/%d" % gid)),
        timeout=10,
        desc="http_json generation 完成",
    )
    assert gen["status"] == "succeeded", gen
    assert len(gen["items"]) == 2
    for it in gen["items"]:
        assert it["status"] == "succeeded"
        assert it["mime"] == "image/png"
        assert it["cost_cny"] == 0.05
        assert it["output_rel_path"].startswith("outputs/")
        img = client.get("/api/generation-items/%d/image" % it["id"])
        assert img.status_code == 200
        assert img.content == png_bytes
        assert img.headers["content-type"].startswith("image/png")
        assert "private" in img.headers.get("cache-control", "")
    assert globals_sum(gen["items"]) == 0.1

    # mock HTTP 收到 2 次请求，模板替换 & secret 注入正确
    gen_reqs = [r for r in mock_http.requests if r["path_only"] == "/generate"]
    assert len(gen_reqs) == 2
    for req in gen_reqs:
        assert req["headers"]["authorization"] == "Bearer " + secret_val
        body = json.loads(req["body"].decode())
        assert body["model"] == "mock-img-v1"
        assert body["input"]["prompt"] == "一只白猫，工作室灯光"
        assert body["input"]["negative_prompt"] == "模糊"
        assert body["parameters"]["size"] == "1K"
        assert body["parameters"]["steps"] == 30
        assert body["parameters"]["n"] == 1  # 每张一次调用
        assert body["parameters"]["watermark"] is False
        assert body["parameters"]["seed"] == 42

    # 响应与日志中不含 secret / prompt 正文
    gen_text = client.get("/api/generations/%d" % gid).text
    assert secret_val not in gen_text
    log_path = wb.home / "logs" / "workbench.log"
    log_text = log_path.read_text(encoding="utf-8")
    assert secret_val not in log_text
    assert "一只白猫，工作室灯光" not in log_text
    # 上传/产物内也不含 secret（模型快照只存占位符）
    import sqlite3

    conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
    snap = conn.execute("SELECT model_snapshot_json FROM generations WHERE id=?", (gid,)).fetchone()[0]
    conn.close()
    assert secret_val not in snap
    assert "{{secret:MOCK_API_KEY}}" in snap

    # 模型测试连通：GET 到 mock 返回 200
    t = client.post("/api/models/mock-http/test")
    assert t.status_code == 200 and t.json()["ok"] is True

    # 生成历史 & 花费（工作台自有账本）
    spend = client.get("/api/reports/spend?days=30")
    assert spend.status_code == 200
    sj = spend.json()
    assert any(m["model_key"] == "mock-http" and m["cost_cny"] == 0.1 for m in sj["workbench_by_model"])
    assert sj["quota"]["today_used_cny"] == 0.1
    assert round(sj["workbench_usage"]["today"]["generation"], 4) == 0.1
    assert "budget" not in sj


def globals_sum(items):
    return round(sum(i["cost_cny"] for i in items), 4)


def test_unknown_params_and_raw_passthrough_guards(client, wb, mock_http):
    # 未知参数 → 422 model_param_unknown
    _write_secret(wb, "MOCK_API_KEY", "k-12345678")
    mock_http.route("/generate", lambda req: (200, {}, {"data": [{"b64_json": base64.b64encode(make_png()).decode()}]}))
    assert client.post("/api/models", json=_http_json_payload(mock_http.url + "/generate")).status_code == 201
    pid = client.post("/api/prompts", json={"title": "参数校验", "positive": "p"}).json()["prompt"]["id"]

    r = client.post(
        "/api/generations/estimate",
        json={"prompt_id": pid, "model_key": "mock-http", "params": {"size": "1K", "bogus": 1}},
    )
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "model_param_unknown"
    assert "bogus" in err["details"]["unknown"]
    assert "size" in err["details"]["allowed"]

    # 类型/范围校验
    r2 = client.post(
        "/api/generations/estimate",
        json={"prompt_id": pid, "model_key": "mock-http", "params": {"steps": 999}},
    )
    assert r2.status_code == 422 and r2.json()["error"]["code"] == "model_param_invalid"

    # raw_passthrough 仅允许开启的模型：paid auto-route 未开启 → 422
    r3 = client.post(
        "/api/generations",
        json={
            "prompt_id": pid,
            "model_key": "auto-route",
            "n": 1,
            "params": {"size": "1.5K"},
            "raw_passthrough": {"foo": "bar"},
            "client_token": "rp-paid-1",
        },
    )
    assert r3.status_code == 422
    assert r3.json()["error"]["code"] == "raw_passthrough_not_allowed"

    # raw_passthrough 覆盖保留字段 → 422
    r4 = client.post(
        "/api/generations/estimate",
        json={
            "prompt_id": pid,
            "model_key": "mock-http",
            "params": {"size": "1K", "raw_passthrough": {"model": "hack"}},
        },
    )
    assert r4.status_code == 422
    assert r4.json()["error"]["code"] == "raw_passthrough_invalid"

    # 非对象 → 422
    r5 = client.post(
        "/api/generations/estimate",
        json={"prompt_id": pid, "model_key": "mock-http", "params": {"size": "1K"}, "raw_passthrough": ["x"]},
    )
    assert r5.status_code == 422


def test_model_config_validation_rejects_secrets_and_bad_placeholders(client, mock_http):
    good = _http_json_payload(mock_http.url + "/generate")

    # 明文 Authorization → 422
    bad1 = json.loads(json.dumps(good))
    bad1["key"] = "bad-auth"
    bad1["backend_config"]["headers"]["Authorization"] = "Bearer sk-literal-secret-1234567890"
    r = client.post("/api/models", json=bad1)
    assert r.status_code == 422 and r.json()["error"]["code"] == "model_config_invalid"

    # 任何位置出现 sk- 明文 → 422
    bad2 = json.loads(json.dumps(good))
    bad2["key"] = "bad-sk"
    bad2["backend_config"]["headers"]["X-Extra"] = "sk-abcdef1234567890"
    r = client.post("/api/models", json=bad2)
    assert r.status_code == 422

    # 未声明参数的占位符 → 422
    bad3 = json.loads(json.dumps(good))
    bad3["key"] = "bad-ph"
    bad3["backend_config"]["body_template"]["parameters"]["oops"] = "{{param.not_declared}}"
    r = client.post("/api/models", json=bad3)
    assert r.status_code == 422 and r.json()["error"]["code"] == "model_config_invalid"

    # paid_imagegen 不允许开启 raw_passthrough
    bad4 = {
        "key": "paid-raw",
        "display_name": "paid raw",
        "backend_kind": "paid_imagegen",
        "capabilities": {"modes": ["t2i"], "max_n": 1},
        "params_schema": {
            "params": [{"key": "size", "type": "size", "default": "1.5K"}],
            "raw_passthrough": {"enabled": True},
        },
        "default_params": {"size": "1.5K"},
        "backend_config": {"paid_bot": "bot-12", "provider": "auto"},
    }
    r = client.post("/api/models", json=bad4)
    assert r.status_code == 422 and r.json()["error"]["code"] == "model_config_invalid"

    # 非法 key → 422
    bad5 = json.loads(json.dumps(good))
    bad5["key"] = "Bad Key!"
    r = client.post("/api/models", json=bad5)
    assert r.status_code == 422

    # 重复 key → 409
    assert client.post("/api/models", json=good).status_code == 201
    r = client.post("/api/models", json=good)
    assert r.status_code == 409 and r.json()["error"]["code"] == "model_key_exists"

    # 更新（PATCH 语义）与设默认、停用
    up = client.put("/api/models/mock-http", json={"display_name": "改名了"})
    assert up.status_code == 200 and up.json()["display_name"] == "改名了"
    assert up.json()["key"] == "mock-http"
    d = client.post("/api/models/mock-http/default")
    assert d.status_code == 200 and d.json()["is_default"] is True
    # 单默认约束：auto-route 不再 default
    models = {m["key"]: m for m in client.get("/api/models").json()}
    assert models["auto-route"]["is_default"] is False
    dis = client.post("/api/models/mock-http/disable", json={"enabled": False})
    assert dis.status_code == 200 and dis.json()["enabled"] is False


def test_paid_status_budget_proxy_and_cache_ttl(wb, fake_dir):
    with wb.client(config_patch={"paid_status_ttl_s": 30.0}) as c:
        r = c.get("/api/system/paid-status")
        assert r.status_code == 200
        d = r.json()
        assert d["diagnostic_only"] is True and d["optional_backend"] is True
        assert d["stale"] is False and d["error"] is None
        assert d["kill_active"] is False
        assert d["hard_stops"] == {}
        assert d["budget_summary"]["total_cap"] == 15.0
        assert d["budget_summary"]["daily_cap"] == 5.0
        assert d["budget_summary"]["per_bot"]["bot-12"]["daily_cap"] == 3.0
        assert d["status"]["home"] and d["budget"]["single_image_cap"] == 0.23
        assert fake_dir.count("status") == 1 and fake_dir.count("budget") == 1

        # TTL 内命中缓存
        r2 = c.get("/api/system/paid-status")
        assert r2.status_code == 200 and r2.json()["stale"] is False
        assert fake_dir.count("status") == 1 and fake_dir.count("budget") == 1

        # 覆盖 mock 输出可被解析
        fake_dir.set_behavior(
            status_override={"kill": {"active": True, "reason": "test kill"}, "hard_stops": {"seedream": {"reason": "overdue"}}},
            budget_override={"total_used": 1.5, "daily_used": 0.5},
        )
        r3 = c.get("/api/system/paid-status?force=true")
        d3 = r3.json()
        assert d3["kill_active"] is True and d3["kill_reason"] == "test kill"
        assert "seedream" in d3["hard_stops"]
        assert d3["budget_summary"]["total_used"] == 1.5
        assert fake_dir.count("status") == 2 and fake_dir.count("budget") == 2

    # TTL 过期后重新获取；失败时返回 stale 缓存
    fake_dir.reset()
    with wb.client(config_patch={"paid_status_ttl_s": 0.05}) as c2:
        r = c2.get("/api/system/paid-status")
        assert r.status_code == 200 and fake_dir.count("status") == 1
        time.sleep(0.1)
        r2 = c2.get("/api/system/paid-status")
        assert r2.status_code == 200 and fake_dir.count("status") == 2
        assert r2.json()["stale"] is False
        # 让 status 失败，budget 正常 → 返回 stale 快照 + error
        fake_dir.set_behavior(status_exit=10, status_message="boom")
        time.sleep(0.1)
        r3 = c2.get("/api/system/paid-status")
        d3 = r3.json()
        assert d3["stale"] is True
        assert d3["error"]
        assert d3["status"] is not None  # 旧快照仍在
        assert d3["status"]["home"]


def test_kill_endpoint_calls_paid_guard_and_refreshes(wb, fake_dir):
    with wb.client() as c:
        r = c.post("/api/system/kill", json={"reason": "test emergency"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["result"]["ok"] is True
        assert body["status"]["kill_active"] is True
        assert body["diagnostic_only"] is True
        kills = [x for x in fake_dir.calls() if x.get("sub") == "kill"]
        assert len(kills) == 1
        assert kills[0]["reason"] == "test emergency"
        assert kills[0]["as_owner"] is True
