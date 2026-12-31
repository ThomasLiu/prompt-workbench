"""item 472 服务商与模型（AC-95~AC-100）。"""

from __future__ import annotations

import json
import os
import sqlite3
import time

import pytest

from fake_provider_server import TEST_API_KEY, setup_provider_server
from wb_helpers import (
    bot,
    create_provider_model,
    folder_with_version,
    images_of_group,
    submit_group,
    wait_group,
)

REMOTE_A = "doubao-seedream-5-5-261028"
MASKED_TAIL = TEST_API_KEY[-4:]


def _provider(c, template, *, name=None, base_url, api_key=TEST_API_KEY, run_test_pull=None):
    body = {"template": template, "base_url": base_url, "api_key": api_key}
    if name is not None:
        body["name"] = name
    if run_test_pull is not None:
        body["run_test_pull"] = run_test_pull
    return c.post("/api/wb/providers", json=body)


def test_ac95_templates_and_save_key_masked(wb, mock_http):
    setup_provider_server(mock_http)
    with wb.client() as c:
        t = c.get("/api/wb/providers/templates")
        assert t.status_code == 200, t.text
        templates = {x["id"]: x for x in t.json()["templates"]}
        assert set(templates.keys()) == {"volcengine", "minimax", "openai_compat"}
        assert templates["volcengine"]["label"] == "火山方舟"
        assert templates["volcengine"]["fetch_mode"] == "builtin_catalog"
        assert templates["volcengine"]["default_base_url"].startswith("https://ark.")
        assert templates["minimax"]["label"] == "MiniMax"
        assert templates["openai_compat"]["requires_base_url"] is True
        assert all(x["verified"] is False for x in templates.values())
        # 选模板只填 API key（+ openai 兼容填 base_url）
        assert _provider(c, "openai_compat", base_url="", run_test_pull=False).status_code == 422
        assert _provider(c, "openai_compat", base_url="").json()["error"]["code"] == "base_url_required"
        # api_key 校验
        for bad in ("", "   ", "abc", "has space key", "x" * 513):
            rb = _provider(c, "volcengine", name="坏key", base_url=mock_http.url, api_key=bad, run_test_pull=False)
            assert rb.status_code == 422, (bad, rb.text)
            assert rb.json()["error"]["code"] == "secret_invalid"
        assert _provider(c, "unknown", base_url=mock_http.url, run_test_pull=False).status_code == 422
        # 保存并测试并拉取（默认 run_test_pull=true）
        r = _provider(c, "volcengine", name="我的方舟", base_url=mock_http.url)
        assert r.status_code == 201, r.text
        body = r.json()
        p = body["provider"]
        assert p["template"] == "volcengine" and p["name"] == "我的方舟"
        assert p["secret"]["configured"] is True and p["secret"]["masked_tail"] == MASKED_TAIL
        assert p["secret"]["secret_source"] == "file"
        assert body["test"]["ok"] is True and body["test"]["status"] == "ok"
        assert body["pull"]["ok"] is True and body["pull"]["source"] == "builtin"
        assert body["secret"] == {"configured": True, "masked_tail": MASKED_TAIL}
        # 响应/列表不含明文 key
        assert TEST_API_KEY not in r.text
        listed = c.get("/api/wb/providers")
        assert listed.status_code == 200 and TEST_API_KEY not in listed.text
        pj = listed.json()["providers"][0]
        assert pj["secret"] == {"configured": True, "masked_tail": MASKED_TAIL, "secret_source": "file"}
        assert pj["last_test"]["ok"] is True and pj["last_test"]["status"] == "ok"
        assert pj["last_pull"]["ok"] is True and pj["last_pull"]["count"] >= 1
        # 缺省名取模板中文名；同模板重名 409
        r_mini = _provider(c, "minimax", base_url=mock_http.url)
        assert r_mini.status_code == 201 and r_mini.json()["provider"]["name"] == "MiniMax"
        r_dup = _provider(c, "minimax", base_url=mock_http.url)
        assert r_dup.status_code == 409 and r_dup.json()["error"]["code"] == "provider_name_taken"
        # 不测试时 test/pull 为 None
        r_quiet = _provider(c, "openai_compat", name="静默", base_url=mock_http.url, run_test_pull=False)
        assert r_quiet.status_code == 201 and r_quiet.json()["test"] is None and r_quiet.json()["pull"] is None
        # 服务商接口全部仅主人
        for method, path, payload in (
            ("GET", "/api/wb/providers/templates", None),
            ("GET", "/api/wb/providers", None),
            ("POST", "/api/wb/providers", {"template": "volcengine", "api_key": TEST_API_KEY}),
            ("PATCH", "/api/wb/providers/%d" % p["id"], {"name": "x"}),
            ("PUT", "/api/wb/providers/%d/key" % p["id"], {"api_key": TEST_API_KEY}),
            ("DELETE", "/api/wb/providers/%d/key" % p["id"], None),
            ("POST", "/api/wb/providers/%d/test" % p["id"], None),
            ("POST", "/api/wb/providers/%d/pull" % p["id"], None),
            ("GET", "/api/wb/providers/%d/candidates" % p["id"], None),
            ("POST", "/api/wb/providers/%d/models" % p["id"], {"selections": []}),
            ("POST", "/api/wb/models/auto-route/enable", {"enabled": True}),
            ("POST", "/api/wb/models/auto-route/test", None),
        ):
            rb = c.request(method, path, json=payload, headers=bot("助手甲"))
            assert rb.status_code == 403, (method, path, rb.text)
            assert rb.json()["error"]["code"] == "owner_only"


def test_ac96_builtin_catalog_and_openai_pull(wb, mock_http):
    setup_provider_server(mock_http)
    with wb.client() as c:
        # 方舟内置目录
        r = _provider(c, "volcengine", name="方舟", base_url=mock_http.url)
        pj = r.json()
        cands = pj["pull"]["candidates"]
        assert any(x["remote_id"] == "doubao-seedream-5-5-261028" for x in cands)
        cat = [x for x in cands if x["remote_id"] == "doubao-seedream-5-5-261028"][0]
        assert cat["kind"] == "image"
        assert cat["capabilities_suggested"]["modes"] == ["t2i"]
        assert cat["capabilities_suggested"]["supports_refs"] is False
        assert cat["verified"] is False
        assert cat["unit_price_cents_suggested"] is None and cat["price_source_suggested"] is None
        assert cat["display_name_suggested"] == "Seedream 5.5"
        assert pj["test"]["status"] == "ok"
        # MiniMax 内置目录：生图/改图
        r_mini = _provider(c, "minimax", name="MiniMax", base_url=mock_http.url)
        mc = [x for x in r_mini.json()["pull"]["candidates"] if x["remote_id"] == "MiniMax-H3-Image"][0]
        assert mc["capabilities_suggested"]["modes"] == ["t2i", "edit"]
        assert mc["capabilities_suggested"]["supports_refs"] is True
        assert mc["verified"] is False
        assert "不阻塞" not in json.dumps(mc)  # 仅结构提示
    # openai_compat：GET {base}/models 列 data[].id
    setup_provider_server(
        mock_http,
        models=[
            {"id": "flux-1-schnell"},
            {"id": "seededit-3"},
            {"id": "text-embedding-3-small"},
            {"id": "gpt-image-1", "unit_price_cents": 37},
        ],
    )
    with wb.client() as c:
        r = _provider(c, "openai_compat", name="自定义", base_url=mock_http.url)
        assert r.status_code == 201, r.text
        pj = r.json()
        assert pj["pull"]["ok"] is True and pj["pull"]["source"] == "auto"
        cands = {x["remote_id"]: x for x in pj["pull"]["candidates"]}
        assert set(cands.keys()) == {"flux-1-schnell", "seededit-3", "text-embedding-3-small", "gpt-image-1"}
        assert cands["flux-1-schnell"]["kind"] == "image"
        assert cands["seededit-3"]["kind"] == "image"
        assert cands["seededit-3"]["capabilities_suggested"]["modes"] == ["t2i", "edit"]
        assert cands["seededit-3"]["capabilities_suggested"]["supports_refs"] is True
        assert cands["text-embedding-3-small"]["kind"] == "other"
        assert cands["gpt-image-1"]["unit_price_cents_suggested"] == 37
        assert cands["gpt-image-1"]["price_source_suggested"] == "provider_metadata"
        assert all(x["already_imported"] is False for x in cands.values())
        # 候选默认只列生图/改图，其余折叠/筛选
        pid = pj["provider"]["id"]
        only_image = c.get("/api/wb/providers/%d/candidates" % pid).json()
        assert {x["remote_id"] for x in only_image["candidates"]} == {"flux-1-schnell", "seededit-3", "gpt-image-1"}
        all_c = c.get("/api/wb/providers/%d/candidates?only=all" % pid).json()
        assert len(all_c["candidates"]) == 4
        assert only_image["source"] == "auto" and only_image["pulled_at"]
        # 未勾选不入库
        assert c.get("/api/wb/models").json()["models"] == []
    # 探针判定：openai 兼容 404 → failed provider_not_found
    setup_provider_server(mock_http)
    mock_http.route("/models", lambda req: (404, {}, {"error": {"message": "not found"}}))
    with wb.client() as c:
        r = _provider(c, "openai_compat", name="404兼容", base_url=mock_http.url)
        assert r.status_code == 201
        test = r.json()["test"]
        assert test["ok"] is False and test["status"] == "failed"
        assert test["error"]["code"] == "provider_not_found"
        assert test["error"]["message"] == "接口地址不存在，请检查 base URL（服务商返回 404）"
        assert r.json()["pull"]["ok"] is False and r.json()["pull"]["candidates"] == []
    # 内置目录模板 404 → unverified（不阻塞内置目录入库）
    with wb.client() as c:
        r = _provider(c, "volcengine", name="方舟404", base_url=mock_http.url)
        test = r.json()["test"]
        assert test["ok"] is False and test["status"] == "unverified"
        assert "未提供可用的 ¥0 列模型探针" in test["detail"]["note"]
        pull = r.json()["pull"]
        assert pull["ok"] is True and pull["source"] == "builtin" and pull["candidates"]
        pid = r.json()["provider"]["id"]
        imp = c.post("/api/wb/providers/%d/models" % pid, json={"selections": [{"remote_id": REMOTE_A}]})
        assert imp.status_code == 200, imp.text
        assert len(imp.json()["created"]) == 1


def test_ac97_import_enable_disable_retest_repull(wb, mock_http):
    setup_provider_server(mock_http, models=[{"id": REMOTE_A}, {"id": "flux-1-schnell"}])
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        r = _provider(c, "volcengine", name="方舟97", base_url=mock_http.url)
        pid = r.json()["provider"]["id"]
        # 勾选入库（只勾 1 个，另一个候选不入库）
        imp = c.post(
            "/api/wb/providers/%d/models" % pid,
            json={"selections": [{"remote_id": REMOTE_A, "display_name": "我的 Seedream"}]},
        )
        assert imp.status_code == 200, imp.text
        created = imp.json()["created"]
        assert len(created) == 1 and imp.json()["updated"] == [] and imp.json()["skipped"] == []
        m = created[0]
        assert m["key"] == "p%d-doubao-seedream-5-5-261028" % pid
        assert m["display_name"] == "我的 Seedream"
        assert m["backend_kind"] == "http_json" and m["model_source"] == "builtin"
        assert m["provider"] == "方舟97" and m["provider_name"] == "火山方舟"
        assert m["model_name"] == REMOTE_A
        assert m["capabilities"]["modes"] == ["t2i"]
        assert m["unit_price_cents"] is None and m["price_source"] is None
        assert m["price_display"] == "无单价记录"
        assert m["enabled"] is True and m["secret_configured"] is True
        key = m["key"]
        # 生成面板出现；未勾选的不出现
        panel = c.get("/api/wb/models").json()["models"]
        assert [x["key"] for x in panel] == [key]
        assert all("flux" not in x["key"] for x in panel)
        cands = c.get("/api/wb/providers/%d/candidates" % pid).json()["candidates"]
        by_id = {x["remote_id"]: x for x in cands}
        assert by_id[REMOTE_A]["already_imported"] is True and by_id[REMOTE_A]["model_key_if_imported"] == key
        # 入库后生成一批（停用前的历史）
        r_gen = submit_group(c, fid, [{"model_key": key, "n": 1}])
        gid = r_gen.json()["group"]["id"]
        wait_group(c, gid)
        iid = images_of_group(c, gid)[0]["id"]
        # 停用：面板不再出现，历史/详情/流水保留
        off = c.post("/api/wb/models/%s/enable" % key, json={"enabled": False})
        assert off.status_code == 200 and off.json()["model"]["enabled"] is False
        assert key not in [x["key"] for x in c.get("/api/wb/models").json()["models"]]
        det = c.get("/api/wb/images/%d" % iid).json()["image"]
        assert det["model"]["display_name"] == "我的 Seedream"
        assert c.get("/api/wb/images/%d" % iid).status_code == 200
        assert c.get("/api/wb/generations").json()["total"] == 1
        assert c.get("/api/wb/usage/ledger").json()["total"] == 1
        # 重新启用恢复可选
        on = c.post("/api/wb/models/%s/enable" % key, json={"enabled": True})
        assert on.status_code == 200 and key in [x["key"] for x in c.get("/api/wb/models").json()["models"]]
        # 重新测试（I12 模型 → 触发服务商探针并回写）
        t = c.post("/api/wb/models/%s/test" % key)
        assert t.status_code == 200, t.text
        assert t.json()["ok"] is True and t.json()["status"] == "ok" and t.json()["tested_at"]
        # 非服务商模型 → 409 model_not_provider
        assert c.post("/api/wb/models/auto-route/test").json()["error"]["code"] == "model_not_provider"
        # 重新测试服务商（I7）与重新拉取（I8）
        tp = c.post("/api/wb/providers/%d/test" % pid)
        assert tp.status_code == 200 and tp.json()["status"] == "ok"
        dp = c.post("/api/wb/providers/%d/pull" % pid)
        assert dp.status_code == 200 and dp.json()["ok"] is True and dp.json()["source"] == "builtin"
        assert dp.json()["pulled_at"]
        # 再次导入同一候选 → updated 幂等更新（不新建重复模型）
        imp2 = c.post(
            "/api/wb/providers/%d/models" % pid,
            json={"selections": [{"remote_id": REMOTE_A, "display_name": "改名 Seedream"}]},
        )
        assert imp2.status_code == 200 and imp2.json()["created"] == [] and len(imp2.json()["updated"]) == 1
        assert imp2.json()["updated"][0]["key"] == key and imp2.json()["updated"][0]["display_name"] == "改名 Seedream"
        assert len(c.get("/api/wb/generations").json()["total"] == 1 and c.get("/api/wb/models").json()["models"]) == 1
        # 停用状态与配置重启保留
        c.post("/api/wb/models/%s/enable" % key, json={"enabled": False})
    with wb.client() as c2:
        providers = c2.get("/api/wb/providers").json()["providers"]
        assert providers[0]["name"] == "方舟97" and providers[0]["secret"]["configured"] is True
        panel2 = c2.get("/api/wb/models").json()["models"]
        assert key not in [x["key"] for x in panel2]
        c2.post("/api/wb/models/%s/enable" % key, json={"enabled": True})
        m2 = [x for x in c2.get("/api/wb/models").json()["models"] if x["key"] == key][0]
        assert m2["display_name"] == "改名 Seedream" and m2["capabilities"]["modes"] == ["t2i"]


def test_ac98_invalid_key_error_no_leak_no_enable(wb, mock_http):
    setup_provider_server(mock_http, api_key=TEST_API_KEY)
    wrong_key = "sk-wrong-SENTINEL-472-abcdef123456"
    sentinel = "sk-wb472-SENTINEL-9f3c2a7e"
    with wb.client() as c:
        # 无效 key：服务商与 key 仍保存，测试失败并给可读原因，不含明文
        r = _provider(c, "openai_compat", name="错key", base_url=mock_http.url, api_key=wrong_key)
        assert r.status_code == 201, r.text
        assert wrong_key not in r.text
        pj = r.json()
        pid = pj["provider"]["id"]
        assert pj["provider"]["secret"]["configured"] is True
        test = r.json()["test"]
        assert test["ok"] is False and test["status"] == "failed"
        assert test["error"]["code"] == "provider_auth_failed"
        assert test["error"]["message"] == "API key 无效或无权限（服务商返回 401）"
        pull = r.json()["pull"]
        assert pull["ok"] is False and pull["candidates"] == []
        assert pull["error"]["code"] == "provider_auth_failed"
        # 未测通不启用任何模型：入库门禁 409 provider_not_verified
        imp = c.post("/api/wb/providers/%d/models" % pid, json={"selections": [{"remote_id": REMOTE_A}]})
        assert imp.status_code == 409 and imp.json()["error"]["code"] == "provider_not_verified"
        assert c.get("/api/wb/models").json()["models"] == []
        # 拉取/候选/列表错误消息均不含 key
        for text in (
            c.get("/api/wb/providers").text,
            c.get("/api/wb/providers/%d/candidates" % pid).text,
            c.post("/api/wb/providers/%d/test" % pid).text,
            c.post("/api/wb/providers/%d/pull" % pid).text,
        ):
            assert wrong_key not in text and sentinel not in text
        # 更换正确 key → 测试通过 → 入库可用
        put = c.put("/api/wb/providers/%d/key" % pid, json={"api_key": TEST_API_KEY})
        assert put.status_code == 200, put.text
        assert put.json()["secret"]["configured"] is True and put.json()["secret"]["masked_tail"] == MASKED_TAIL
        assert put.json()["test"]["status"] == "ok" and put.json()["pull"]["ok"] is True
        assert TEST_API_KEY not in put.text
        imp2 = c.post("/api/wb/providers/%d/models" % pid, json={"selections": [{"remote_id": REMOTE_A}]})
        assert imp2.status_code == 200 and len(imp2.json()["created"]) == 1
        # 哨兵 key 检索：日志 / export_dump / DB 均无明文
        log_text = (wb.home / "logs" / "workbench.log").read_text(encoding="utf-8")
        for k in (wrong_key, sentinel, TEST_API_KEY):
            assert k not in log_text
        from workbench.services.maintenance import export_dump

        out = wb.tmp / "dump-ac98.json"
        export_dump(c.app.state.settings, out)
        dump_text = out.read_text(encoding="utf-8")
        for k in (wrong_key, sentinel, TEST_API_KEY):
            assert k not in dump_text
        db_bytes = (wb.home / "workbench.sqlite3").read_bytes()
        for k in (wrong_key, sentinel, TEST_API_KEY):
            assert k.encode() not in db_bytes
    # 超时 → provider_timeout
    def slow_models(req):
        time.sleep(1.5)
        return 200, {}, {"data": []}
    mock_http.route("/models", slow_models)
    with wb.client(config_patch={"provider_http_timeout_s": 1.0}) as c:
        r = _provider(c, "openai_compat", name="超时", base_url=mock_http.url, run_test_pull=False)
        pid = r.json()["provider"]["id"]
        assert r.status_code == 201
        t = c.post("/api/wb/providers/%d/test" % pid)
        assert t.status_code == 200
        tj = t.json()
        assert tj["ok"] is False and tj["status"] == "failed"
        assert tj["error"]["code"] == "provider_timeout"
        assert tj["error"]["message"] == "连接服务商超时，请检查网络或稍后重试"
        assert TEST_API_KEY not in t.text


def test_ac99_secret_file_permissions_and_clear_confirm(wb, mock_http):
    setup_provider_server(mock_http)
    with wb.client() as c:
        ctx = folder_with_version(c)
        r = _provider(c, "volcengine", name="密钥方舟", base_url=mock_http.url)
        pid = r.json()["provider"]["id"]
        imp = c.post("/api/wb/providers/%d/models" % pid, json={"selections": [{"remote_id": REMOTE_A}]})
        key = imp.json()["created"][0]["key"]
        # 密钥只存只读密钥文件：0600 / 目录 0700；元数据不含密钥值
        sec_path = wb.home / "secrets.env"
        assert (sec_path.stat().st_mode & 0o777) == 0o600
        assert (wb.home.stat().st_mode & 0o777) == 0o700
        text = sec_path.read_text(encoding="utf-8")
        assert TEST_API_KEY in text
        assert "PROVIDER_VOLCENGINE_" in text and "_API_KEY=" in text
        meta_path = wb.home / "secret-meta.json"
        if meta_path.exists():
            assert (meta_path.stat().st_mode & 0o777) == 0o600
            assert TEST_API_KEY not in meta_path.read_text(encoding="utf-8")
        # DB 不含密钥值；provider_configs 只存引用名
        conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
        conn.row_factory = sqlite3.Row
        try:
            prow = dict(conn.execute("SELECT * FROM provider_configs WHERE id=?", (pid,)).fetchone())
            assert prow["secret_name"].startswith("PROVIDER_VOLCENGINE_") and prow["secret_name"].endswith("_API_KEY")
            assert TEST_API_KEY not in json.dumps(prow, ensure_ascii=False)
            mrow = dict(conn.execute("SELECT * FROM model_configs WHERE key=?", (key,)).fetchone())
            assert TEST_API_KEY not in json.dumps(mrow, ensure_ascii=False)
            assert "{{secret:" in mrow["backend_config_json"]
        finally:
            conn.close()
        # 清除 key（I6）：已入库模型保留但 secret_configured=false、生成面板不列、提交 → 409 model_secret_missing
        d = c.delete("/api/wb/providers/%d/key" % pid)
        assert d.status_code == 200 and d.json()["secret"] == {"configured": False, "masked_tail": None}
        sec_path_after = wb.home / "secrets.env"
        sec_text_after = sec_path_after.read_text(encoding="utf-8") if sec_path_after.exists() else ""
        assert TEST_API_KEY not in sec_text_after  # 清除后密钥文件不再含该 key 明文
        if sec_path_after.exists():
            assert (sec_path_after.stat().st_mode & 0o777) == 0o600
        provs = c.get("/api/wb/providers").json()["providers"]
        assert provs[0]["secret"]["configured"] is False and provs[0]["secret"]["masked_tail"] is None
        assert key not in [x["key"] for x in c.get("/api/wb/models").json()["models"]]
        r_sub = submit_group(c, ctx["fid"], [{"model_key": key, "n": 1}])
        assert r_sub.status_code == 409 and r_sub.json()["error"]["code"] == "model_secret_missing"
        # 更换/重新配置 key（I5）：恢复可用
        put = c.put("/api/wb/providers/%d/key" % pid, json={"api_key": "sk-replaced-key-2026-abcd", "run_test_pull": False})
        assert put.status_code == 200 and put.json()["secret"]["configured"] is True
        assert put.json()["secret"]["masked_tail"] == "abcd" and put.json()["test"] is None and put.json()["pull"] is None
        assert "sk-replaced-key-2026-abcd" not in put.text
        assert key in [x["key"] for x in c.get("/api/wb/models").json()["models"]]
        # 更换后再次测试并拉取
        put2 = c.put("/api/wb/providers/%d/key" % pid, json={"api_key": TEST_API_KEY})
        assert put2.status_code == 200 and put2.json()["test"]["status"] == "ok"


def test_ac100_price_priority_and_unpriced(wb, mock_http, monkeypatch):
    # ① 服务商元数据带价（provider_metadata）
    setup_provider_server(mock_http, models=[{"id": "gpt-image-1", "unit_price_cents": 37}, {"id": "flux-1-schnell"}])
    with wb.client() as c:
        r = _provider(c, "openai_compat", name="元数据价", base_url=mock_http.url)
        pid = r.json()["provider"]["id"]
        cands = {x["remote_id"]: x for x in r.json()["pull"]["candidates"]}
        assert cands["gpt-image-1"]["unit_price_cents_suggested"] == 37
        assert cands["gpt-image-1"]["price_source_suggested"] == "provider_metadata"
        assert cands["flux-1-schnell"]["unit_price_cents_suggested"] is None
        assert cands["flux-1-schnell"]["price_source_suggested"] is None
        # O9：入库不改价（请求体里带 unit_price_cents 被忽略）
        imp = c.post(
            "/api/wb/providers/%d/models" % pid,
            json={"selections": [{"remote_id": "gpt-image-1", "unit_price_cents": 999}, {"remote_id": "flux-1-schnell", "unit_price_cents": 888}]},
        )
        assert imp.status_code == 200, imp.text
        by_remote = {m["model_name"]: m for m in imp.json()["created"]}
        assert by_remote["gpt-image-1"]["unit_price_cents"] == 37
        assert by_remote["gpt-image-1"]["price_source"] == "provider_metadata"
        assert by_remote["gpt-image-1"]["price_display"] == "¥0.37 / 张"
        assert by_remote["flux-1-schnell"]["unit_price_cents"] is None
        assert by_remote["flux-1-schnell"]["price_source"] is None
        assert by_remote["flux-1-schnell"]["price_display"] == "无单价记录"
    # ② 内置单价表（BUILTIN_PRICE_TABLE）
    from workbench.services import provider_adapters

    monkeypatch.setitem(provider_adapters.BUILTIN_PRICE_TABLE, ("volcengine", REMOTE_A), 15)
    setup_provider_server(mock_http)
    with wb.client() as c:
        r = _provider(c, "volcengine", name="内置价", base_url=mock_http.url)
        assert r.status_code == 201, r.text
        cand = [x for x in r.json()["pull"]["candidates"] if x["remote_id"] == REMOTE_A][0]
        assert cand["unit_price_cents_suggested"] == 15 and cand["price_source_suggested"] == "builtin_table"
        pid = r.json()["provider"]["id"]
        imp = c.post("/api/wb/providers/%d/models" % pid, json={"selections": [{"remote_id": REMOTE_A}]})
        m = imp.json()["created"][0]
        assert m["unit_price_cents"] == 15 and m["price_source"] == "builtin_table"
        assert m["price_display"] == "¥0.15 / 张"
    # ③ 都没有 → 无单价记录（不阻止生成；用于预估与核算）
    monkeypatch.setitem(provider_adapters.BUILTIN_PRICE_TABLE, ("volcengine", REMOTE_A), None)
    provider_adapters.BUILTIN_PRICE_TABLE.pop(("volcengine", REMOTE_A), None)
    with wb.client() as c:
        ctx = folder_with_version(c)
        r = _provider(c, "volcengine", name="无价方舟", base_url=mock_http.url)
        assert r.status_code == 201
        pid = r.json()["provider"]["id"]
        cand = [x for x in r.json()["pull"]["candidates"] if x["remote_id"] == REMOTE_A][0]
        assert cand["unit_price_cents_suggested"] is None and cand["price_source_suggested"] is None
        imp = c.post("/api/wb/providers/%d/models" % pid, json={"selections": [{"remote_id": REMOTE_A}]})
        key = imp.json()["created"][0]["key"]
        assert imp.json()["created"][0]["unit_price_cents"] is None
        # 预估：无单价不计入金额并提示，不阻止提交
        est = c.post("/api/wb/folders/%d/generations/estimate" % ctx["fid"], json={"items": [{"model_key": key, "n": 2}]})
        assert est.status_code == 200
        ej = est.json()
        assert ej["est_total_cents"] is None and ej["unpriced_count"] == 1 and ej["total_count"] == 2
        assert any("无单价" in w for w in ej["warnings"])
        r_sub = submit_group(c, ctx["fid"], [{"model_key": key, "n": 2}])
        assert r_sub.status_code == 202
        gid = r_sub.json()["group"]["id"]
        wait_group(c, gid)
        led = c.get("/api/wb/usage/ledger?group=%d" % gid).json()["items"][0]
        assert led["unit_price_cents"] is None and led["amount_cents"] is None and led["amount_kind"] == "unpriced"
        s = c.get("/api/wb/usage/summary").json()
        assert s["totals"]["amount_cents"] == 0 and s["totals"]["unpriced_n"] == 2 and s["totals"]["unpriced_rows"] == 1


def test_provider_patch_import_skip_and_url_rewrite(wb, mock_http):
    setup_provider_server(mock_http, models=[{"id": REMOTE_A}, {"id": "flux-1-schnell"}])
    with wb.client() as c:
        r = _provider(c, "openai_compat", name="改配服务商", base_url=mock_http.url)
        assert r.status_code == 201, r.text
        pid = r.json()["provider"]["id"]
        # 勾选不存在候选 → skipped；enable=false 入库
        imp = c.post(
            "/api/wb/providers/%d/models" % pid,
            json={"selections": [{"remote_id": "ghost-model"}, {"remote_id": REMOTE_A}], "enable": False},
        )
        assert imp.status_code == 200, imp.text
        body = imp.json()
        assert [x["remote_id"] for x in body["skipped"]] == ["ghost-model"]
        assert body["skipped"][0]["reason"] == "candidate_not_found"
        assert len(body["created"]) == 1 and body["created"][0]["enabled"] is False
        key = body["created"][0]["key"]
        # 未启用不进入生成面板
        assert key not in [m["key"] for m in c.get("/api/wb/models").json()["models"]]
        # I4 改名 + 重名冲突
        _p2 = _provider(c, "openai_compat", name="另一个服务商", base_url=mock_http.url)
        other_pid = _p2.json()["provider"]["id"]
        dup = c.patch("/api/wb/providers/%d" % pid, json={"name": "另一个服务商"})
        assert dup.status_code == 409 and dup.json()["error"]["code"] == "provider_name_taken"
        pr = c.patch("/api/wb/providers/%d" % pid, json={"name": "改配服务商2", "enabled": False})
        assert pr.status_code == 200 and pr.json()["provider"]["name"] == "改配服务商2"
        assert pr.json()["provider"]["enabled"] is False
        # 改 base_url → 同步重写已入库模型 backend_config.url（同一事务）
        new_url = mock_http.url + "/v3"
        pr2 = c.patch("/api/wb/providers/%d" % pid, json={"base_url": new_url})
        assert pr2.status_code == 200 and pr2.json()["provider"]["base_url"] == new_url
        conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute("SELECT * FROM model_configs WHERE key=?", (key,)).fetchone()
            cfg = json.loads(row["backend_config_json"])
            assert cfg["url"] == new_url + "/images/generations"
            assert row["provider_config_id"] == pid
        finally:
            conn.close()
        # 非法 base_url / 非法 enabled / 不存在服务商
        assert c.patch("/api/wb/providers/%d" % pid, json={"base_url": "ftp://x"}).status_code == 422
        assert c.patch("/api/wb/providers/%d" % pid, json={"base_url": "ftp://x"}).json()["error"]["code"] == "base_url_required"
        assert c.patch("/api/wb/providers/9999", json={"name": "x"}).status_code == 404
        # I9 only 非法
        assert c.get("/api/wb/providers/%d/candidates?only=bogus" % pid).status_code == 422
        # 候选已导入状态随库更新
        cands = c.get("/api/wb/providers/%d/candidates" % pid).json()["candidates"]
        by_id = {x["remote_id"]: x for x in cands}
        assert by_id[REMOTE_A]["already_imported"] is True and by_id[REMOTE_A]["model_key_if_imported"] == key
        assert by_id["flux-1-schnell"]["already_imported"] is False
        other_cands = c.get("/api/wb/providers/%d/candidates" % other_pid).json()["candidates"]
        assert other_cands and all(x["already_imported"] is False for x in other_cands)


def test_def01_ac99_reconfigure_key_same_provider_base_url_and_no_duplicate(wb, mock_http):
    """DEF-01 / AC-99：清除 key 后可经同一服务商重配（PUT /key 可带 base_url）；不新建重复行；失败重试带新 base_url 生效。"""
    setup_provider_server(mock_http, models=[{"id": REMOTE_A, "unit_price_cents": 12}])
    with wb.client() as c:
        ctx = folder_with_version(c)
        r = _provider(c, "openai_compat", base_url=mock_http.url, api_key=TEST_API_KEY)
        assert r.status_code == 201, r.text
        pid = r.json()["provider"]["id"]
        base0 = r.json()["provider"]["base_url"]
        assert r.json()["provider"]["name"] == "OpenAI 兼容（自定义 base URL）"
        imp = c.post("/api/wb/providers/%d/models" % pid, json={"selections": [{"remote_id": REMOTE_A}]})
        assert imp.status_code == 200, imp.text
        key = imp.json()["created"][0]["key"]
        assert key in [m["key"] for m in c.get("/api/wb/models").json()["models"]]

        # 1) 清除 key → 未配置；模型不列；提交 409 model_secret_missing
        d = c.delete("/api/wb/providers/%d/key" % pid)
        assert d.status_code == 200 and d.json()["secret"] == {"configured": False, "masked_tail": None}
        provs = c.get("/api/wb/providers").json()["providers"]
        assert len(provs) == 1 and provs[0]["id"] == pid and provs[0]["secret"]["configured"] is False
        assert key not in [m["key"] for m in c.get("/api/wb/models").json()["models"]]
        r_sub = submit_group(c, ctx["fid"], [{"model_key": key, "n": 1}], version_id=ctx["version"]["id"])
        assert r_sub.status_code == 409 and r_sub.json()["error"]["code"] == "model_secret_missing"

        # 2) 未配置卡 [配置 API key] → PUT 同一服务商 /key（可带 base_url，与前端 DEF-01 修复一致）→ 模型恢复可用
        put = c.put("/api/wb/providers/%d/key" % pid, json={"api_key": TEST_API_KEY, "base_url": base0, "run_test_pull": True})
        assert put.status_code == 200, put.text
        assert put.json()["secret"]["configured"] is True and put.json()["test"]["status"] == "ok"
        assert put.json()["pull"]["ok"] is True
        provs2 = c.get("/api/wb/providers").json()["providers"]
        assert len(provs2) == 1 and provs2[0]["id"] == pid and provs2[0]["base_url"] == base0
        assert key in [m["key"] for m in c.get("/api/wb/models").json()["models"]]
        r_ok = submit_group(c, ctx["fid"], [{"model_key": key, "n": 1}], version_id=ctx["version"]["id"])
        assert r_ok.status_code == 202, r_ok.text
        wait_group(c, r_ok.json()["group"]["id"])
        assert images_of_group(c, r_ok.json()["group"]["id"])[0]["status"] == "succeeded"

        # 3) 再次清除/重配可重复，始终只有 1 条 provider（无重复行/无僵尸记录）
        assert c.delete("/api/wb/providers/%d/key" % pid).status_code == 200
        put2 = c.put("/api/wb/providers/%d/key" % pid, json={"api_key": TEST_API_KEY, "base_url": base0, "run_test_pull": True})
        assert put2.status_code == 200 and put2.json()["test"]["status"] == "ok"
        assert len(c.get("/api/wb/providers").json()["providers"]) == 1
        assert key in [m["key"] for m in c.get("/api/wb/models").json()["models"]]

        # 4) 失败重试带新 base_url 生效：先提交错误 base_url（测试失败，key 已存），再带正确 base_url 重试 → 成功并回写模型 URL
        bad_base = mock_http.url + "/badpath"
        put_bad = c.put("/api/wb/providers/%d/key" % pid, json={"api_key": TEST_API_KEY, "base_url": bad_base, "run_test_pull": True})
        assert put_bad.status_code == 200, put_bad.text
        assert put_bad.json()["secret"]["configured"] is True
        assert put_bad.json()["test"]["ok"] is False and put_bad.json()["test"]["status"] == "failed"
        assert put_bad.json()["pull"]["ok"] is False
        assert c.get("/api/wb/providers").json()["providers"][0]["base_url"] == bad_base
        # 带当前表单的新 base_url 重试（同一服务商）→ 成功
        put_retry = c.put("/api/wb/providers/%d/key" % pid, json={"api_key": TEST_API_KEY, "base_url": base0, "run_test_pull": True})
        assert put_retry.status_code == 200 and put_retry.json()["test"]["status"] == "ok"
        assert c.get("/api/wb/providers").json()["providers"][0]["base_url"] == base0
        conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
        conn.row_factory = sqlite3.Row
        try:
            mrow = conn.execute("SELECT backend_config_json FROM model_configs WHERE key=?", (key,)).fetchone()
            assert json.loads(mrow["backend_config_json"])["url"] == base0 + "/images/generations"
            assert conn.execute("SELECT COUNT(*) FROM provider_configs").fetchone()[0] == 1
        finally:
            conn.close()
        r_ok2 = submit_group(c, ctx["fid"], [{"model_key": key, "n": 1}])
        assert r_ok2.status_code == 202, r_ok2.text
        wait_group(c, r_ok2.json()["group"]["id"])
        assert images_of_group(c, r_ok2.json()["group"]["id"])[0]["status"] == "succeeded"

        # 5) PUT key 非法 base_url → 422 base_url_required 且不落任何变更（key 仍配置、base_url 不变）
        put_invalid = c.put("/api/wb/providers/%d/key" % pid, json={"api_key": "sk-new-but-invalid-base-1234", "base_url": "ftp://bad"})
        assert put_invalid.status_code == 422 and put_invalid.json()["error"]["code"] == "base_url_required"
        prov_now = c.get("/api/wb/providers").json()["providers"][0]
        assert prov_now["base_url"] == base0 and prov_now["secret"]["configured"] is True
        assert TEST_API_KEY in (wb.home / "secrets.env").read_text(encoding="utf-8")  # 旧 key 未被覆盖
        assert "sk-new-but-invalid-base-1234" not in (wb.home / "secrets.env").read_text(encoding="utf-8")
        # 6) POST 新建（名称缺省）撞既有同名 → 409 可读文案，且不新增 provider 行
        dup = _provider(c, "openai_compat", base_url=mock_http.url, api_key=TEST_API_KEY)
        assert dup.status_code == 409 and dup.json()["error"]["code"] == "provider_name_taken"
        msg = dup.json()["error"]["message"]
        assert "已存在同名服务商" in msg and "配置或更换 API key" in msg
        assert len(c.get("/api/wb/providers").json()["providers"]) == 1
        # 7) 不存在的服务商
        assert c.put("/api/wb/providers/9999/key", json={"api_key": TEST_API_KEY}).status_code == 404
