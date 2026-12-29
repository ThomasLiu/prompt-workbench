"""M4 验收：上传校验/魔数/去重 + 反推（mock VLM，模型来自工作台模型配置 + 能力指派）run 流转、adopt 新条目/新版本、空输出/缺 key/超时/重试、工作台限额、同意声明。"""

from __future__ import annotations

import base64
import hashlib
import json
import time

import pytest

from conftest import wait_for_run
from testutil import make_jpeg_stub, make_png, make_webp_stub

PNG = make_png(12, 10, (120, 40, 200))
ZH_JSON = {
    "description": "雨夜老城区巷子插画",
    "positive": "雨夜老城区巷子，青石板路，暖黄灯笼，远处雾气中的招牌，电影感",
    "negative": "",
    "tags": [],
}
EN_TAGS_JSON = {
    "description": "rainy old town alley at night",
    "positive": "rainy alley, old town, warm lanterns, cinematic lighting",
    "negative": "blurry, lowres",
    "tags": ["rainy alley", "old town", "warm lanterns"],
}


def _upload(client, data: bytes, filename="street.png", purpose="img2prompt", content_type="image/png"):
    return client.post(
        "/api/uploads",
        files={"file": (filename, data, content_type)},
        data={"purpose": purpose},
    )


def _setup_vlm(mock_http, responder):
    state = {"calls": []}

    def handler(req):
        body = json.loads(req["body"].decode("utf-8"))
        idx = len(state["calls"])
        state["calls"].append({"body": body, "headers": req["headers"]})
        text = responder(body, idx)
        return (
            200,
            {"Content-Type": "application/json"},
            {
                "choices": [{"message": {"role": "assistant", "content": text}}],
                "usage": {"prompt_tokens": 900, "completion_tokens": 120},
                "model": "qwen3-vl-plus",
            },
        )

    mock_http.route("/compatible-mode/v1/chat/completions", handler)
    return state


def _configure_caption(
    client,
    base_url,
    *,
    key="caption-model",
    token="dashscope-secret-xyz-001",
    model_name="qwen3-vl-plus",
    timeout_s=45,
    max_tokens=600,
    temperature=0.1,
    cost_in=0.01,
    cost_out=0.03,
    caps=None,
    secret=True,
    assign=True,
):
    capabilities = dict(caps or {"img2prompt": True, "max_n": 1})
    r = client.post(
        "/api/models",
        json={
            "key": key,
            "display_name": "反推模型",
            "backend_kind": "openai_compat",
            "enabled": True,
            "model_name": model_name,
            "capabilities": capabilities,
            "params_schema": {"version": 1, "params": []},
            "default_params": {},
            "backend_config": {
                "base_url": base_url,
                "max_tokens": max_tokens,
                "timeout_s": timeout_s,
                "temperature": temperature,
                "cost_cny_per_1k_in": cost_in,
                "cost_cny_per_1k_out": cost_out,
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


def test_upload_validation_dedupe_and_dimensions(client, wb):
    r = _upload(client, PNG, "street.png")
    assert r.status_code == 201, r.text
    up = r.json()
    assert up["mime"] == "image/png"
    assert up["bytes"] == len(PNG)
    assert up["width"] == 12 and up["height"] == 10
    assert up["sha256"] == hashlib.sha256(PNG).hexdigest()
    assert up["purpose"] == "img2prompt"
    assert up["deduplicated"] is False
    assert up["url"] == "/api/uploads/%d/file" % up["upload_id"]

    # 重复上传去重：同 id，不新增文件
    r2 = _upload(client, PNG, "another-name.png")
    assert r2.status_code == 201
    up2 = r2.json()
    assert up2["upload_id"] == up["upload_id"]
    assert up2["deduplicated"] is True
    files = [p for p in (wb.home / "uploads").iterdir() if p.is_file()]
    assert len(files) == 1
    assert (files[0].stat().st_mode & 0o777) == 0o600
    assert ((wb.home / "uploads").stat().st_mode & 0o777) == 0o700

    # 安全读回
    g = client.get(up["url"])
    assert g.status_code == 200
    assert g.content == PNG
    assert g.headers["content-type"] == "image/png"
    assert g.headers["x-content-type-options"] == "nosniff"
    assert "private" in g.headers["cache-control"]

    # JPEG / WebP 魔数与宽高解析
    jp = make_jpeg_stub(16, 12)
    rj = _upload(client, jp, "x.jpg", content_type="image/jpeg")
    assert rj.status_code == 201
    assert rj.json()["mime"] == "image/jpeg"
    assert rj.json()["width"] == 16 and rj.json()["height"] == 12
    wp = make_webp_stub(10, 6)
    rw = _upload(client, wp, "x.webp", content_type="image/webp")
    assert rw.status_code == 201
    assert rw.json()["mime"] == "image/webp"
    assert rw.json()["width"] == 10 and rw.json()["height"] == 6

    # 类型不符 → 415
    assert _upload(client, b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", "x.svg", content_type="image/svg+xml").status_code == 415
    assert _upload(client, PNG, "x.txt", content_type="text/plain").status_code == 415
    assert _upload(client, make_jpeg_stub(), "x.png", content_type="image/png").status_code == 415
    assert _upload(client, b"not an image", "x.png").status_code == 415
    assert _upload(client, b"", "empty.png").status_code == 415
    # purpose 非法 → 422
    assert _upload(client, make_png(3, 3), "ok.png", purpose="other").status_code == 422
    # 不存在的 file
    assert client.get("/api/uploads/99999/file").status_code == 404
    assert client.get("/api/uploads/abc/file").status_code == 422


def test_upload_too_large_413(wb):
    big = make_png(20, 20)
    with wb.client(config_patch={"upload_max_bytes": len(big) - 1}) as c:
        r = _upload(c, big, "big.png")
        assert r.status_code == 413
        err = r.json()["error"]
        assert err["code"] == "file_too_large"
        assert err["details"]["max_bytes"] == len(big) - 1


def test_img2prompt_run_adopt_new_and_existing(wb, mock_http):
    secret = "dashscope-secret-xyz-001"
    state = _setup_vlm(
        mock_http,
        lambda body, idx: (
            "```json\n" + json.dumps(ZH_JSON, ensure_ascii=False) + "\n```"
            if idx == 0
            else json.dumps(EN_TAGS_JSON, ensure_ascii=False)
        ),
    )
    with wb.client() as c:
        _configure_caption(c, mock_http.url + "/compatible-mode/v1", token=secret)
        up = _upload(c, PNG).json()
        r = c.post(
            "/api/img2prompt",
            json={"upload_id": up["upload_id"], "style": "zh_natural", "extra_instruction": "保留冷暖对比"},
        )
        assert r.status_code == 202, r.text
        rj = r.json()
        assert rj["status"] == "queued"
        run_id = rj["run_id"]

        run = wait_for_run(c, run_id)
        assert run["status"] == "succeeded", run
        assert run["parsed_positive"] == ZH_JSON["positive"]
        assert run["parsed_negative"] == ""
        assert run["parsed_tags"] == []
        assert run["description"] == ZH_JSON["description"]
        assert run["vlm_key"] == "caption-model"
        assert run["vlm_model"] == "qwen3-vl-plus"
        assert run["cost_cny"] == pytest.approx(0.0126, abs=1e-9)
        assert run["raw_output"]
        assert run["created_prompt_id"] is None and run["adopted"] is False
        assert run["finished_at"]
        # GET 同结果
        assert c.get("/api/img2prompt/%d" % run_id).json()["parsed_positive"] == ZH_JSON["positive"]

        # mock VLM 请求校验
        assert len(state["calls"]) == 1
        call = state["calls"][0]
        assert call["headers"]["authorization"] == "Bearer " + secret
        body = call["body"]
        assert body["model"] == "qwen3-vl-plus"
        assert body["temperature"] == 0.1
        msgs = body["messages"]
        assert msgs[0]["role"] == "system"
        assert "只描述图中可见事实" in msgs[0]["content"]
        assert "中文自然语言" in msgs[0]["content"]
        assert msgs[1]["role"] == "user"
        parts = msgs[1]["content"]
        assert isinstance(parts, list) and len(parts) == 2
        assert "保留冷暖对比" in parts[0]["text"]
        url = parts[1]["image_url"]["url"]
        assert url.startswith("data:image/png;base64,")
        assert base64.b64decode(url.split(",", 1)[1]) == PNG

        # adopt 新条目
        ad = c.post(
            "/api/img2prompt/%d/adopt" % run_id,
            json={"target": "new", "title": "雨夜巷子（反推）", "tags": ["反推", "场景"]},
        )
        assert ad.status_code == 201, ad.text
        adj = ad.json()
        pid = adj["prompt_id"]
        v1 = adj["version_id"]
        assert adj["version"]["version_no"] == 1
        assert adj["version"]["source"] == "img2prompt"
        assert adj["version"]["source_ref_id"] == str(run_id)
        assert adj["version"]["positive"] == ZH_JSON["positive"]
        detail = c.get("/api/prompts/%d" % pid).json()
        assert detail["prompt"]["title"] == "雨夜巷子（反推）"
        assert detail["prompt"]["tags"] == ["反推", "场景"]
        assert detail["prompt"]["head_version_id"] == v1
        assert detail["head_version"]["source"] == "img2prompt"
        done_run = c.get("/api/img2prompt/%d" % run_id).json()
        assert done_run["created_prompt_id"] == pid
        assert done_run["created_version_id"] == v1
        assert done_run["adopted"] is True
        assert done_run["created_version_no"] == 1

        # 第二次反推（en_tags）→ adopt 既有提示词新版本
        r2 = c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "en_tags"})
        assert r2.status_code == 202
        run2 = wait_for_run(c, r2.json()["run_id"])
        assert run2["status"] == "succeeded", run2
        assert run2["parsed_tags"] == EN_TAGS_JSON["tags"]
        assert run2["parsed_negative"] == "blurry, lowres"
        assert "English comma-separated tags" in state["calls"][1]["body"]["messages"][0]["content"]

        ad2 = c.post(
            "/api/img2prompt/%d/adopt" % run2["run_id"],
            json={"target": "existing", "prompt_id": pid, "parent_version_id": v1, "set_head": True},
        )
        assert ad2.status_code == 201, ad2.text
        v2 = ad2.json()["version"]
        assert v2["version_no"] == 2
        assert v2["parent_version_id"] == v1
        assert v2["source"] == "img2prompt"
        assert v2["source_ref_id"] == str(run2["run_id"])
        assert v2["positive"] == EN_TAGS_JSON["positive"]
        assert v2["negative"] == "blurry, lowres"
        assert c.get("/api/prompts/%d" % pid).json()["prompt"]["head_version_id"] == v2["id"]

        # 同一 run 再次 adopt → 409 already_adopted（P2-8 幂等）
        dup = c.post(
            "/api/img2prompt/%d/adopt" % run2["run_id"],
            json={"target": "existing", "prompt_id": pid, "parent_version_id": v1},
        )
        assert dup.status_code == 409
        assert dup.json()["error"]["code"] == "already_adopted"

        # adopt 参数错误（用一遍未采纳的新 run，已验证 adopted 的 run 会先返 409 already_adopted）
        r3 = c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"})
        run3 = wait_for_run(c, r3.json()["run_id"])
        assert run3["status"] == "succeeded"
        assert c.post("/api/img2prompt/99999/adopt", json={"target": "new"}).status_code == 404
        assert c.post("/api/img2prompt/%d/adopt" % run3["run_id"], json={"target": "weird"}).status_code == 422
        assert c.post("/api/img2prompt/%d/adopt" % run3["run_id"], json={"target": "existing"}).status_code == 422
        assert (
            c.post("/api/img2prompt/%d/adopt" % run3["run_id"], json={"target": "existing", "prompt_id": 99999}).status_code
            == 404
        )

        # 历史列表
        hist = c.get("/api/img2prompt/history?limit=20").json()
        assert len(hist) == 3
        assert hist[0]["run_id"] == run3["run_id"]
        assert hist[1]["run_id"] == run2["run_id"]
        assert hist[1]["upload_url"].startswith("/api/uploads/")
        assert hist[2]["adopted"] is True and hist[2]["positive_preview"]

        # 响应/日志不泄露密钥/base64
        hist_text = c.get("/api/img2prompt/history").text
        log_text = (wb.home / "logs" / "workbench.log").read_text(encoding="utf-8")
        assert secret not in hist_text and secret not in log_text
        assert "base64" not in log_text
        assert ZH_JSON["positive"] not in log_text

        # 非法 style / 不存在 upload
        assert c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "bad"}).status_code == 422
        assert c.post("/api/img2prompt", json={"upload_id": 99999, "style": "zh_natural"}).status_code == 404


def test_img2prompt_no_model_missing_key_empty_invalid_timeout(wb, mock_http):
    state = _setup_vlm(mock_http, lambda body, idx: json.dumps(ZH_JSON, ensure_ascii=False))

    # 0) 没有任何可用反推模型：409 model_unavailable，明确中文错误，不发请求、不建 run
    with wb.client() as c0:
        up0 = _upload(c0, PNG).json()
        r0 = c0.post("/api/img2prompt", json={"upload_id": up0["upload_id"], "style": "zh_natural"})
        assert r0.status_code == 409
        err0 = r0.json()["error"]
        assert err0["code"] == "model_unavailable"
        assert "反推提示词" in err0["message"] and "能力指派" in err0["message"]
        assert state["calls"] == [] and mock_http.requests == []
        assert c0.get("/api/img2prompt/history").json() == []

    with wb.client() as c:
        base = mock_http.url + "/compatible-mode/v1"
        # 1) 有模型但未配置密钥：409 model_secret_missing，不发网络请求、不建 run
        _configure_caption(c, base, secret=False, assign=True)
        up = _upload(c, PNG).json()
        r = c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"})
        assert r.status_code == 409
        err = r.json()["error"]
        assert err["code"] == "model_secret_missing"
        assert "还没配置密钥" in err["message"] and "MODEL_CAPTION_MODEL_API_KEY" in err["message"]
        assert state["calls"] == [] and mock_http.requests == []
        assert c.get("/api/img2prompt/history").json() == []

        # 配置密钥后继续
        rs = c.put("/api/models/caption-model/secret", json={"value": "k-empty-test"})
        assert rs.status_code == 200, rs.text

        # 2) 空输出 → failed E_EMPTY_OUTPUT（重试 1 次）
        mock_http.clear()
        state2 = _setup_vlm(mock_http, lambda body, idx: "")
        r = c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"})
        assert r.status_code == 202, r.text
        run = wait_for_run(c, r.json()["run_id"])
        assert run["status"] == "failed"
        assert "E_EMPTY_OUTPUT" in run["error"]
        assert len(state2["calls"]) == 2

        # 3) 非法 JSON：重试 1 次后 failed；先坏后好则成功
        mock_http.clear()
        state3 = _setup_vlm(mock_http, lambda body, idx: "not-json-at-all")
        r = c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"})
        run = wait_for_run(c, r.json()["run_id"])
        assert run["status"] == "failed"
        assert "E_INVALID_OUTPUT" in run["error"]
        assert len(state3["calls"]) == 2
        assert "上次输出不是合法 JSON" in state3["calls"][1]["body"]["messages"][1]["content"][0]["text"]

        mock_http.clear()
        state4 = _setup_vlm(
            mock_http,
            lambda body, idx: "garbage" if idx == 0 else json.dumps(ZH_JSON, ensure_ascii=False),
        )
        r = c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"})
        run = wait_for_run(c, r.json()["run_id"])
        assert run["status"] == "succeeded"
        assert len(state4["calls"]) == 2

        # 4) 超时：重试 1 次后 failed（模型级 timeout_s）
        mock_http.clear()
        _patch_model(c, "caption-model", timeout_s=0.1)

        def slow(body, idx):
            time.sleep(0.35)
            return json.dumps(ZH_JSON, ensure_ascii=False)

        state5 = _setup_vlm(mock_http, slow)
        r = c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"})
        run = wait_for_run(c, r.json()["run_id"], timeout=6)
        assert run["status"] == "failed"
        assert "E_TIMEOUT" in run["error"] or "超时" in run["error"]
        assert len(state5["calls"]) == 2


def test_img2prompt_quota_and_consent(wb, mock_http):
    state = _setup_vlm(mock_http, lambda body, idx: json.dumps(ZH_JSON, ensure_ascii=False))
    with wb.client() as c:
        _configure_caption(c, mock_http.url + "/compatible-mode/v1", token="k-cap-test-123")
        q = c.put("/api/system/quota", json={"enabled": True, "daily_cny": 0.01, "total_cny": None})
        assert q.status_code == 200, q.text
        up = _upload(c, PNG).json()
        r1 = c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"})
        assert r1.status_code == 202
        run1 = wait_for_run(c, r1.json()["run_id"])
        assert run1["status"] == "succeeded"
        assert run1["cost_cny"] > 0.01
        assert len(state["calls"]) == 1
        r2 = c.post("/api/img2prompt", json={"upload_id": up["upload_id"], "style": "zh_natural"})
        assert r2.status_code == 409
        err = r2.json()["error"]
        assert err["code"] == "blocked_quota"
        assert err["details"]["scope"] == "daily"
        assert err["details"]["cap"] == 0.01
        assert err["details"]["used"] == pytest.approx(0.0126, abs=1e-6)
        assert "今日额度已用完" in err["message"]
        # 被拦下时未建 run、未发网络请求
        assert len(c.get("/api/img2prompt/history").json()) == 1
        assert len(state["calls"]) == 1

        # 同意声明
        bad = c.post("/api/system/consent", json={"kind": "other", "accepted": True})
        assert bad.status_code == 422
        ok = c.post("/api/system/consent", json={"kind": "img2prompt", "accepted": True})
        assert ok.status_code == 200 and ok.json()["accepted"] is True
        info = c.get("/api/system/info")
        assert info.status_code == 200
        ij = info.json()
        assert ij["consent"]["img2prompt_at"]
        assert ij["definitions"]["quota"]["enabled"] is True
        m_info = [m for m in ij["models"] if m["key"] == "caption-model"][0]
        assert m_info["secret_configured"] is True
        assert m_info["masked_tail"] == "k-cap-test-123"[-4:]
        assert "k-cap-test-123" not in info.text
        assert ij["quota"]["today_used_cny"] == pytest.approx(0.0126, abs=1e-6)
