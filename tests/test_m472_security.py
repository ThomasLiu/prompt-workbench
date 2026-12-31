"""item 472 安全：访问控制矩阵、写头/同源、token、重启持久化、无密钥泄漏（AC-101~AC-106）。"""

from __future__ import annotations

import json
import sqlite3

import pytest

from fake_provider_server import TEST_API_KEY, setup_provider_server
from testutil import make_png
from wb_helpers import (
    assistant_post,
    bot,
    create_annotation,
    create_folder,
    create_project,
    create_provider_model,
    folder_with_version,
    group_detail,
    images_of_group,
    make_draft,
    owner_post_message,
    quick_generated_image,
    submit_group,
    tok,
    wait_group,
)

BANNED_FRONTEND_WORDS = (
    "形象设计", "角色设计", "角色设定", "控制台", "商品卖点", "场景模式", "切换场景",
    "电商", "公众号", "海报",
    "额度", "限额", "上限", "剩余", "超额", "阈值", "余额", "配额", "预算", "blocked_quota", "quota",
    "绑定对话对象", "对应 Orca bot", "选择对话对象",
    "反推提示词", "查看额度", "额度用量",
)


def _call_name(dep) -> str:
    call = getattr(dep, "call", None)
    return getattr(call, "__name__", "")


def _has_actor_dependency(route) -> bool:
    dep = getattr(route, "dependant", None)
    if dep is None:
        return False
    stack = list(getattr(dep, "dependencies", []) or [])
    while stack:
        d = stack.pop()
        if _call_name(d) == "get_actor":
            return True
        stack.extend(getattr(d, "dependencies", []) or [])
    return False


def test_ac101_loopback_only_no_anonymous_routes(wb):
    with wb.client() as c:
        app = c.app
        wb_routes = [
            r for r in app.routes if getattr(r, "path", "").startswith("/api/wb")
        ]
        assert len(wb_routes) >= 70
        # 每个 /api/wb 路由都必须过身份依赖（无匿名/公开接口）
        for r in wb_routes:
            assert _has_actor_dependency(r), (getattr(r, "path", ""), sorted(getattr(r, "methods", set()) or []))
        # Host 白名单：非回环 Host 一律拒绝（API 与页面）
        for path in ("/", "/api/wb/projects", "/api/health", "/api/wb/folders/1/messages"):
            r = c.get(path, headers={"Host": "192.168.1.50:8765"})
            assert r.status_code == 400, (path, r.status_code)
            assert r.json()["error"]["code"] == "invalid_host"
        # 本机 Host 可达；旧 /api/system/quota 不再存在
        assert c.get("/api/wb/projects", headers={"Host": "127.0.0.1:8765"}).status_code == 200
        assert c.get("/api/system/quota").status_code == 404


def test_ac102_write_header_origin_checks(wb):
    with wb.client() as c:
        write_samples = [
            ("POST", "/api/wb/projects", {"name": "写头测试"}),
            ("PUT", "/api/wb/settings/chat-assistant", {"name": "管家"}),
            ("PUT", "/api/wb/settings/finalize-grants", {"mode": "all"}),
            ("POST", "/api/wb/folders/1/messages", {"body": "x", "client_token": "t"}),
            ("POST", "/api/wb/folders/1/finalize", {"draft_id": 1}),
            ("POST", "/api/wb/review-requests", {"images": []}),
            ("PUT", "/api/wb/images/1/good", {"good": True}),
            ("POST", "/api/wb/images/1/finalize", None),
            ("POST", "/api/wb/providers", {"template": "volcengine", "api_key": "x"}),
            ("POST", "/api/wb/models/auto-route/enable", {"enabled": True}),
        ]
        for method, path, payload in write_samples:
            # 缺 X-WB-Request → 400（先于任何业务校验）
            r_no = c.request(method, path, json=payload, headers={"X-WB-Request": "0"})
            assert r_no.status_code == 400, (method, path, r_no.text)
            assert r_no.json()["error"]["code"] == "missing_wb_request_header"
            # 跨源 Origin → 400
            r_origin = c.request(
                method, path, json=payload, headers={"Origin": "http://evil.example"}
            )
            assert r_origin.status_code == 400, (method, path, r_origin.text)
            assert r_origin.json()["error"]["code"] == "invalid_origin"
        # 同源 + 头 200/201
        r_ok = c.post(
            "/api/wb/projects",
            json={"name": "同源项目"},
            headers={"Origin": "http://127.0.0.1:8765"},
        )
        assert r_ok.status_code == 201, r_ok.text
        assert r_ok.headers.get("x-content-type-options") == "nosniff"
        # GET 跨站不可读：不返回 CORS 允许头（浏览器同源策略阻止跨站读取）
        r_get = c.get("/api/wb/projects", headers={"Origin": "http://evil.example"})
        assert r_get.status_code == 200
        assert "access-control-allow-origin" not in {k.lower() for k in r_get.headers.keys()}
        assert "access-control-allow-credentials" not in {k.lower() for k in r_get.headers.keys()}


def test_ac103_token_mode(wb):
    with wb.client(token="tok-wb-472-abc") as c:
        # 无令牌 → 401
        assert c.get("/api/wb/projects").status_code == 401
        assert c.get("/api/wb/projects").json()["error"]["code"] == "unauthorized"
        # 有令牌（人类与 bot 同机制）
        h = {"X-WB-Token": "tok-wb-472-abc"}
        assert c.get("/api/wb/projects", headers=h).status_code == 200
        assert c.get("/api/wb/projects", headers={**h, **bot("助手甲")}).status_code == 200
        r = c.post("/api/wb/projects", json={"name": "令牌项目"}, headers=h)
        assert r.status_code == 201
        rb = c.post("/api/wb/projects", json={"name": "令牌bot项目"}, headers={**h, **bot("助手甲")})
        assert rb.status_code == 201
        # 错误令牌
        assert c.get("/api/wb/projects", headers={"X-WB-Token": "wrong"}).status_code == 401
        # bot 头不能替代令牌
        assert c.get("/api/wb/projects", headers=bot("助手甲")).status_code == 401
        # Bearer
        assert c.get("/api/wb/projects", headers={"Authorization": "Bearer tok-wb-472-abc"}).status_code == 200
        # ?token= 换 cookie
        r2 = c.get("/?token=tok-wb-472-abc")
        assert r2.status_code == 200
        assert c.get("/api/wb/projects").status_code == 200


def test_ac104_restart_persistence_all_new_tables(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=2)
        pid, fid = ctx["pid"], ctx["fid"]
        iid = ctx["image"]["id"]
        c.put("/api/wb/settings/chat-assistant", json={"name": "持久助手"})
        c.put("/api/wb/settings/finalize-grants", json={"mode": "list", "bots": ["助手甲"]})
        ann = create_annotation(c, iid, "持久批注")
        c.put("/api/wb/images/%d/good" % iid, json={"good": True, "note": "持久不错"})
        c.post("/api/wb/images/%d/review/request" % iid, json={"note": "持久待看"}, headers=bot("助手甲"))
        rr = c.post(
            "/api/wb/review-requests",
            json={"images": [{"image_id": iid, "annotation_ids": [ann["id"]], "overlay_preview_png_base64": __import__("base64").b64encode(make_png(8, 8)).decode()}]},
        ).json()["review_request"]
        c.post("/api/wb/images/%d/finalize" % ctx["items"][1]["id"])
        # 读取全量快照
        def snap(client):
            return {
                "projects": client.get("/api/wb/projects").json(),
                "project": client.get("/api/wb/projects/%d" % pid).json(),
                "folder": client.get("/api/wb/folders/%d" % fid).json(),
                "messages": client.get("/api/wb/folders/%d/messages" % fid).json(),
                "drafts": client.get("/api/wb/folders/%d/drafts" % fid).json(),
                "versions": client.get("/api/wb/folders/%d/versions" % fid).json(),
                "groups": client.get("/api/wb/folders/%d/generation-groups" % fid).json(),
                "group": client.get("/api/wb/generation-groups/%d" % ctx["group_id"]).json(),
                "image": client.get("/api/wb/images/%d" % iid).json(),
                "annotations": client.get("/api/wb/images/%d/annotations" % iid).json(),
                "finalized": client.get("/api/wb/folders/%d/finalized" % fid).json(),
                "settings": client.get("/api/wb/settings").json(),
                "providers": client.get("/api/wb/providers").json(),
                "models": client.get("/api/wb/models").json(),
                "defaults": client.get("/api/wb/folders/%d/generation-defaults" % fid).json(),
                "ledger": client.get("/api/wb/usage/ledger").json(),
                "summary": client.get("/api/wb/usage/summary").json(),
                "pending": client.get("/api/wb/review/pending").json(),
                "review_request": client.get("/api/wb/review-requests/%d" % rr["id"]).json(),
            }

        before = snap(c)
    with wb.client() as c2:
        after = snap(c2)
        for key in before:
            assert after[key] == before[key], key


def test_ac105_no_key_leak_no_new_exposure(wb, mock_http):
    sentinel = "sk-wb472-AC105-SENTINEL-2a7e"
    setup_provider_server(mock_http, models=[{"id": "doubao-seedream-5-5-261028"}], api_key=sentinel)
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        r = c.post(
            "/api/wb/providers",
            json={"template": "openai_compat", "name": "哨兵105", "base_url": mock_http.url, "api_key": sentinel},
        )
        assert r.status_code == 201, r.text
        pid = r.json()["provider"]["id"]
        imp = c.post("/api/wb/providers/%d/models" % pid, json={"selections": [{"remote_id": "doubao-seedream-5-5-261028"}]})
        key = imp.json()["created"][0]["key"]
        sub = submit_group(c, fid, [{"model_key": key, "n": 1}])
        gid = sub.json()["group"]["id"]
        wait_group(c, gid)
        iid = images_of_group(c, gid)[0]["id"]
        paths = [
            "/api/wb/projects", "/api/wb/folders/%d" % fid, "/api/wb/folders/%d/messages" % fid,
            "/api/wb/folders/%d/drafts" % fid, "/api/wb/folders/%d/versions" % fid,
            "/api/wb/folders/%d/generation-panel" % fid, "/api/wb/generation-groups/%d" % gid,
            "/api/wb/generations", "/api/wb/images", "/api/wb/images/%d" % iid,
            "/api/wb/images/%d/annotations" % iid, "/api/wb/usage/ledger", "/api/wb/usage/summary",
            "/api/wb/models", "/api/wb/providers", "/api/wb/providers/%d/candidates" % pid,
            "/api/wb/search?q=a", "/api/wb/review/pending", "/api/system/info", "/api/health",
            "/api/models", "/api/reports/spend",
        ]
        for path in paths:
            rr = c.get(path)
            assert rr.status_code == 200, (path, rr.text)
            assert sentinel not in rr.text, path
        # 日志/导出/DB 无明文
        log_text = (wb.home / "logs" / "workbench.log").read_text(encoding="utf-8")
        assert sentinel not in log_text
        from workbench.services.maintenance import export_dump

        out = wb.tmp / "dump-ac105.json"
        export_dump(c.app.state.settings, out)
        assert sentinel not in out.read_text(encoding="utf-8")
        assert sentinel.encode() not in (wb.home / "workbench.sqlite3").read_bytes()
        # 无新增对外暴露面：路由表审查
        api_paths = set()
        for route in c.app.routes:
            path = getattr(route, "path", "")
            if path.startswith("/api/"):
                api_paths.add(path)
        assert "/api/system/quota" not in api_paths
        allowed_prefixes = (
            "/api/health", "/api/system/", "/api/prompts", "/api/threads", "/api/chat/", "/api/uploads",
            "/api/img2prompt", "/api/models", "/api/capabilities", "/api/generations", "/api/generation-items",
            "/api/reports/spend", "/api/openapi.json", "/api/wb/",
        )
        for path in api_paths:
            assert path.startswith(allowed_prefixes), path
        # 读取不触发服务商调用
        calls_before = len(mock_http.requests)
        for path in ("/api/wb/images/%d" % iid, "/api/wb/providers", "/api/wb/models", "/api/wb/usage/summary"):
            c.get(path)
        assert len(mock_http.requests) == calls_before


def test_ac106_owner_only_endpoints_three_state(wb, mock_http):
    setup_provider_server(mock_http, models=[{"id": "doubao-seedream-5-5-261028"}])
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=3)
        fid = ctx["fid"]
        i1, i2, i3 = [i["id"] for i in ctx["items"]]
        _m, draft = make_draft(c, fid, positive="草稿")
        _m2, draft2 = make_draft(c, fid, positive="草稿2")
        _m3, draft3 = make_draft(c, fid, positive="草稿3")
        ann = create_annotation(c, i1, "待改批注")
        owner_msg = owner_post_message(c, fid, "主人消息").json()["message"]
        c.post("/api/wb/images/%d/review/request" % i2, headers=bot("助手甲"))
        c.post("/api/wb/images/%d/review/request" % i3, headers=bot("助手甲"))

        def check(method, path, payload, owner_expect):
            # 1) 缺写头 → 400
            r0 = c.request(method, path, json=payload, headers={"X-WB-Request": ""})
            assert r0.status_code == 400, (method, path, r0.text)
            assert r0.json()["error"]["code"] == "missing_wb_request_header"
            # 2) bot 越权 → 403 owner_only
            r1 = c.request(method, path, json=payload, headers=bot("助手甲"))
            assert r1.status_code == 403, (method, path, r1.text)
            assert r1.json()["error"]["code"] == "owner_only"
            # 3) 主人合法 → 2xx（预期）
            r2 = c.request(method, path, json=payload)
            assert r2.status_code in owner_expect, (method, path, r2.status_code, r2.text)

        check("PUT", "/api/wb/settings/chat-assistant", {"name": "管家"}, (200,))
        check("PUT", "/api/wb/settings/finalize-grants", {"mode": "list", "bots": ["助手甲"]}, (200,))
        check("POST", "/api/wb/folders/%d/finalize" % fid, {"draft_id": draft["id"]}, (201,))
        check("PATCH", "/api/wb/drafts/%d" % draft2["id"], {"negative": "负向"}, (200,))
        check("POST", "/api/wb/drafts/%d/discard" % draft3["id"], {}, (200,))
        check(
            "POST", "/api/wb/images/%d/annotations" % i2,
            {"shape": "rect", "geometry": {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}, "text": "主人批注"},
            (201,),
        )
        check("PATCH", "/api/wb/annotations/%d" % ann["id"], {"text": "主人改批注"}, (200,))
        check(
            "POST", "/api/wb/review-requests",
            {"images": [{"image_id": i1, "annotation_ids": [ann["id"]], "overlay_preview_png_base64": __import__("base64").b64encode(make_png(8, 8)).decode()}]},
            (201,),
        )
        check("DELETE", "/api/wb/annotations/%d" % ann["id"], None, (200,))
        check("POST", "/api/wb/folders/%d/messages/%d/retry" % (fid, owner_msg["id"]), {}, (409,))  # owner 合法但已送达→409 非 403
        check("POST", "/api/wb/images/%d/review/seen" % i2, None, (200,))
        check("POST", "/api/wb/images/%d/review/return" % i3, {"note": "退回"}, (200,))
        # F1 不错标记主人+bot 均可（非 owner_only；bot 合法性见 AC-58/79）
        check("POST", "/api/wb/providers", {"template": "volcengine", "name": "三态方舟", "base_url": mock_http.url, "api_key": TEST_API_KEY}, (201,))
        provs = c.get("/api/wb/providers").json()["providers"]
        pid = [p for p in provs if p["name"] == "三态方舟"][0]["id"]
        check("PATCH", "/api/wb/providers/%d" % pid, {"name": "三态方舟2"}, (200,))
        check("PUT", "/api/wb/providers/%d/key" % pid, {"api_key": TEST_API_KEY, "run_test_pull": False}, (200,))
        check("POST", "/api/wb/providers/%d/test" % pid, None, (200,))
        check("POST", "/api/wb/providers/%d/pull" % pid, None, (200,))
        check("POST", "/api/wb/providers/%d/models" % pid, {"selections": [{"remote_id": "doubao-seedream-5-5-261028"}]}, (200,))
        imp_key = c.get("/api/wb/models").json()["models"][0]["key"]
        check("POST", "/api/wb/models/%s/enable" % imp_key, {"enabled": False}, (200,))
        check("POST", "/api/wb/models/%s/test" % imp_key, None, (200,))
        check("DELETE", "/api/wb/providers/%d/key" % pid, None, (200,))
        # GET 类主人专属：bot 403 owner_only，主人 200
        for path in (
            "/api/wb/settings", "/api/wb/providers", "/api/wb/providers/templates",
            "/api/wb/providers/%d/candidates" % pid, "/api/wb/images/%d/download" % i1,
            "/api/wb/folders/%d/finalized/export" % fid,
        ):
            rb = c.get(path, headers=bot("助手甲"))
            assert rb.status_code == 403, (path, rb.text)
            assert rb.json()["error"]["code"] == "owner_only"
        # 主人单张下载/导出合法 200（先定稿 i1）
        c.post("/api/wb/images/%d/finalize" % i1)
        assert c.get("/api/wb/images/%d/download" % i1).status_code == 200
        assert c.get("/api/wb/folders/%d/finalized/export" % fid).status_code == 200
        # F7/F8 主人合法 200；未授权 bot 403 finalize_not_authorized（授权后 200）
        c.put("/api/wb/settings/finalize-grants", json={"mode": "none"})
        rb_fin = c.post("/api/wb/images/%d/finalize" % i2, headers=bot("助手甲"))
        assert rb_fin.status_code == 403 and rb_fin.json()["error"]["code"] == "finalize_not_authorized"
        assert c.post("/api/wb/images/%d/finalize" % i2).status_code == 200
        c.put("/api/wb/settings/finalize-grants", json={"mode": "list", "bots": ["助手甲"]})
        assert c.post("/api/wb/images/%d/finalize" % i3, headers=bot("助手甲")).status_code == 200

    # 无头/跨源对 F7-F10 同样生效
    with wb.client() as c2:
        ctx = quick_generated_image(c2, mock_http, project_name="第二项目", folder_name="第二文件夹")
        iid = ctx["image"]["id"]
        for path, payload in (
            ("/api/wb/images/%d/finalize" % iid, None),
            ("/api/wb/images/finalize-batch", {"image_ids": [iid]}),
            ("/api/wb/images/unfinalize-batch", {"image_ids": [iid]}),
        ):
            r0 = c2.post(path, json=payload, headers={"X-WB-Request": ""})
            assert r0.status_code == 400 and r0.json()["error"]["code"] == "missing_wb_request_header"
        r_origin = c2.post("/api/wb/images/%d/finalize" % iid, headers={"Origin": "http://evil.example"})
        assert r_origin.status_code == 400 and r_origin.json()["error"]["code"] == "invalid_origin"
        r_bot = c2.post("/api/wb/images/%d/finalize" % iid, headers=bot("未授权bot"))
        assert r_bot.status_code == 403 and r_bot.json()["error"]["code"] == "finalize_not_authorized"


def test_f01_guard_before_validation_bot_403_owner_422(wb):
    """F01：守卫先于 FastAPI/Pydantic 参数校验——未授权 bot 带畸形参数仍 403（非 422）；主人同请求 422。"""
    with wb.client() as c:
        settings_before = c.get("/api/wb/settings").json()
        projects_before = c.get("/api/wb/projects").json()
        providers_before = c.get("/api/wb/providers").json()

        bot_owner_only = [
            ("GET", "/api/wb/settings?history_limit=abc", None),
            ("PUT", "/api/wb/settings/chat-assistant", {"name": 123}),
            ("PUT", "/api/wb/settings/finalize-grants", {"mode": 123}),
            ("POST", "/api/wb/providers", {"template": 123, "api_key": 1}),
            ("PATCH", "/api/wb/providers/notanint", {"name": 123}),
            ("PUT", "/api/wb/providers/notanint/key", {"api_key": 123}),
            ("DELETE", "/api/wb/providers/notanint/key", None),
            ("POST", "/api/wb/providers/notanint/test", None),
            ("POST", "/api/wb/providers/notanint/pull", None),
            ("GET", "/api/wb/providers/notanint/candidates?only=bogus", None),
            ("POST", "/api/wb/providers/notanint/models", {"selections": "bad"}),
            ("POST", "/api/wb/images/notanint/annotations", {"shape": "bad", "text": 123}),
            ("PATCH", "/api/wb/annotations/notanint", {"text": 123}),
            ("DELETE", "/api/wb/annotations/notanint", None),
            ("POST", "/api/wb/review-requests", {"images": "bad"}),
            ("POST", "/api/wb/folders/abc/messages/xyz/retry", {}),
            ("PATCH", "/api/wb/drafts/abc", {"positive": 123}),
            ("POST", "/api/wb/drafts/abc/discard", {}),
            ("POST", "/api/wb/folders/abc/finalize", {"draft_id": "x"}),
            ("POST", "/api/wb/images/notanint/review/seen", None),
            ("POST", "/api/wb/images/notanint/review/return", {"note": 123}),
            ("GET", "/api/wb/images/notanint/download", None),
            ("GET", "/api/wb/folders/abc/finalized/export", None),
            ("POST", "/api/wb/models/foo/enable", {"enabled": "zzz"}),
            ("POST", "/api/wb/models/foo/test", None),
        ]
        for method, path, payload in bot_owner_only:
            r = c.request(method, path, json=payload, headers=bot("越权bot"))
            assert r.status_code == 403, (method, path, r.text)
            assert r.json()["error"]["code"] == "owner_only", (method, path, r.text)
        # 定稿/取消定稿/批量定稿：未授权 bot 在参数校验前 403 finalize_not_authorized
        for method, path, payload in (
            ("POST", "/api/wb/images/notanint/finalize", None),
            ("DELETE", "/api/wb/images/notanint/finalize", None),
            ("POST", "/api/wb/images/finalize-batch", {"image_ids": "bad"}),
            ("POST", "/api/wb/images/unfinalize-batch", {"image_ids": "bad"}),
        ):
            r = c.request(method, path, json=payload, headers=bot("越权bot"))
            assert r.status_code == 403, (method, path, r.text)
            assert r.json()["error"]["code"] == "finalize_not_authorized", (method, path, r.text)
        # 仅 bot 可调的 F2/F3：主人（含畸形 body）→ 403 bot_identity_required
        for path, payload in (
            ("/api/wb/images/notanint/review/request", {"note": 123}),
            ("/api/wb/images/notanint/review/withdraw", None),
        ):
            r = c.post(path, json=payload)
            assert r.status_code == 403 and r.json()["error"]["code"] == "bot_identity_required", (path, r.text)
        # 非助手 bot 发消息：先于 body 校验 → 403 not_chat_assistant
        r = c.post("/api/wb/folders/abc/messages", json={"body": 123}, headers=bot("路人bot"))
        assert r.status_code == 403 and r.json()["error"]["code"] == "not_chat_assistant"
        # 以上 bot 请求无任何状态变更
        assert c.get("/api/wb/settings").json() == settings_before
        assert c.get("/api/wb/projects").json() == projects_before
        assert c.get("/api/wb/providers").json() == providers_before
        # 主人同一畸形请求仍需 422（参数校验仍生效）
        for method, path, payload in (
            ("GET", "/api/wb/settings?history_limit=abc", None),
            ("PUT", "/api/wb/settings/chat-assistant", {"name": 123}),
            ("PUT", "/api/wb/providers/notanint/key", {"api_key": 123}),
            ("POST", "/api/wb/images/notanint/annotations", {"shape": "rect", "text": "x"}),
            ("POST", "/api/wb/images/finalize-batch", {"image_ids": "bad"}),
            ("POST", "/api/wb/folders/abc/finalize", {"draft_id": "x"}),
            ("POST", "/api/wb/models/auto-route/enable", {"enabled": "zzz"}),
        ):
            r = c.request(method, path, json=payload)
            assert r.status_code == 422, (method, path, r.status_code, r.text)
            assert r.json()["error"]["code"] == "validation_error", (method, path, r.text)


def test_ac105_wb_file_routes_path_traversal_negative(wb, mock_http):
    """F17：/api/wb 文件路由（原图/overlay/下载/导出）路径穿越负例：../、绝对路径、符号链接、URL 编码。"""
    import base64
    import os

    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid, fid = ctx["image"]["id"], ctx["fid"]
        ann = create_annotation(c, iid, "穿越负例批注")
        rr = c.post(
            "/api/wb/review-requests",
            json={"images": [{"image_id": iid, "annotation_ids": [ann["id"]], "overlay_preview_png_base64": base64.b64encode(make_png(8, 8)).decode()}]},
        ).json()["review_request"]
        assert c.post("/api/wb/images/%d/finalize" % iid).status_code == 200

        def run_sql(sql, *args):
            conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
            try:
                conn.execute(sql, args)
                conn.commit()
            finally:
                conn.close()

        conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
        try:
            orig_rel = conn.execute("SELECT output_rel_path FROM generation_items WHERE id=?", (iid,)).fetchone()[0]
            orig_overlay = conn.execute(
                "SELECT overlay_rel_path FROM review_request_items WHERE review_request_id=? AND seq=1", (rr["id"],)
            ).fetchone()[0]
        finally:
            conn.close()
        assert orig_rel and orig_overlay
        # 1) ../ 相对穿越 / 绝对路径 / 复合穿越：原图、下载、导出均 400 invalid_path
        for bad in ("../../../../etc/passwd", "/etc/passwd", "outputs/../../../etc/passwd"):
            run_sql("UPDATE generation_items SET output_rel_path=? WHERE id=?", bad, iid)
            rf = c.get("/api/wb/images/%d/file" % iid)
            assert rf.status_code == 400 and rf.json()["error"]["code"] == "invalid_path", (bad, rf.text)
            assert "root:" not in rf.text
            rd = c.get("/api/wb/images/%d/download" % iid)
            assert rd.status_code == 400 and rd.json()["error"]["code"] == "invalid_path", (bad, rd.text)
            rexp = c.get("/api/wb/folders/%d/finalized/export" % fid)
            assert rexp.status_code == 400 and rexp.json()["error"]["code"] == "invalid_path", (bad, rexp.text)
        # 2) 符号链接逃逸（realpath 前缀校验）：不得读出库外文件
        outside = wb.tmp / "outside-secret-472.txt"
        outside.write_text("TOP-SECRET-OUTSIDE-472", encoding="utf-8")
        link = wb.home / "outputs" / "evil-472.png"
        if link.exists() or link.is_symlink():
            link.unlink()
        os.symlink(str(outside), str(link))
        run_sql("UPDATE generation_items SET output_rel_path=? WHERE id=?", "outputs/evil-472.png", iid)
        rf = c.get("/api/wb/images/%d/file" % iid)
        assert rf.status_code == 400 and rf.json()["error"]["code"] == "invalid_path"
        assert "TOP-SECRET-OUTSIDE-472" not in rf.text
        rd = c.get("/api/wb/images/%d/download" % iid)
        assert rd.status_code == 400 and "TOP-SECRET-OUTSIDE-472" not in rd.text
        # 恢复合法产物路径
        run_sql("UPDATE generation_items SET output_rel_path=? WHERE id=?", orig_rel, iid)
        assert c.get("/api/wb/images/%d/file" % iid).status_code == 200
        assert c.get("/api/wb/images/%d/download" % iid).status_code == 200
        # 3) overlay 路径穿越：按图片与按评审条目均 400，不泄露系统文件
        run_sql("UPDATE review_request_items SET overlay_rel_path=? WHERE review_request_id=?", "../../../../etc/passwd", rr["id"])
        ov = c.get("/api/wb/images/%d/overlay" % iid)
        assert ov.status_code == 400 and ov.json()["error"]["code"] == "invalid_path" and "root:" not in ov.text
        ov2 = c.get("/api/wb/review-requests/%d/items/1/overlay" % rr["id"])
        assert ov2.status_code == 400 and ov2.json()["error"]["code"] == "invalid_path" and "root:" not in ov2.text
        run_sql("UPDATE review_request_items SET overlay_rel_path=? WHERE review_request_id=?", orig_overlay, rr["id"])
        assert c.get("/api/wb/images/%d/overlay" % iid).status_code == 200
        # 4) URL 编码/畸形路径参数：不得匹配到有效路由或读出文件
        for path in (
            "/api/wb/images/..%2F..%2Fetc%2Fpasswd/file",
            "/api/wb/images/%2e%2e%2fetc%2fpasswd/file",
            "/api/wb/folders/..%2Fetc/finalized/export",
            "/api/wb/review-requests/..%2Fetc/items/1/overlay",
        ):
            r = c.get(path)
            assert r.status_code in (400, 404, 422), (path, r.status_code, r.text)
            assert "root:" not in r.text
