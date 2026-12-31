"""item 472 项目/文件夹/本机设置/访问控制（AC-1~AC-8、AC-65/77 相关 API 面）。"""

from __future__ import annotations

import sqlite3

import pytest

from wb_helpers import (
    assistant_post,
    bot,
    create_folder,
    create_project,
    folder_with_version,
    make_draft,
    owner_post_message,
    put_assistant,
    quick_generated_image,
    tok,
)


def test_ac1_project_create_validation_and_persist(wb):
    with wb.client() as c:
        r = c.post("/api/wb/projects", json={"name": "  示例项目  "})
        assert r.status_code == 201, r.text
        p = r.json()["project"]
        assert p["name"] == "示例项目"
        assert p["direct_url"] == "/p/%d" % p["id"]
        assert p["counts"] == {"folders": 0, "images": 0}
        # 同名（去空白后）→ 409
        r2 = c.post("/api/wb/projects", json={"name": "示例项目"})
        assert r2.status_code == 409 and r2.json()["error"]["code"] == "project_name_taken"
        # 空白 / 超长 → 422 name_invalid
        for bad in ("", "   ", "x" * 51):
            rb = c.post("/api/wb/projects", json={"name": bad})
            assert rb.status_code == 422, (bad, rb.text)
            assert rb.json()["error"]["code"] == "name_invalid"
        # 列表按创建升序
        p2 = create_project(c, "第二个项目")
        items = c.get("/api/wb/projects").json()["items"]
        assert [i["id"] for i in items] == [p["id"], p2["id"]]
    # 重启保留
    with wb.client() as c2:
        items = c2.get("/api/wb/projects").json()["items"]
        assert {i["name"] for i in items} == {"示例项目", "第二个项目"}


def test_ac2_folder_create_validation_and_persist(wb):
    with wb.client() as c:
        p1 = create_project(c, "项目甲")
        p2 = create_project(c, "项目乙")
        f1 = create_folder(c, p1["id"], "文件夹A")
        assert f1["direct_url"] == "/p/%d/f/%d" % (p1["id"], f1["id"])
        # 同项目重名 → 409
        r = c.post("/api/wb/projects/%d/folders" % p1["id"], json={"name": "文件夹A"})
        assert r.status_code == 409 and r.json()["error"]["code"] == "folder_name_taken"
        # 跨项目可同名
        f2 = create_folder(c, p2["id"], "文件夹A")
        assert f2["project_id"] == p2["id"]
        # 空白/超长
        for bad in ("", "  ", "y" * 51):
            rb = c.post("/api/wb/projects/%d/folders" % p1["id"], json={"name": bad})
            assert rb.status_code == 422 and rb.json()["error"]["code"] == "name_invalid"
        # 查找已有文件夹（按 name 精确、去空白）
        found = c.get("/api/wb/projects/%d/folders?name=  文件夹A " % p1["id"]).json()["items"]
        assert len(found) == 1 and found[0]["id"] == f1["id"]
        assert c.get("/api/wb/projects/%d/folders?name=nope" % p1["id"]).json()["items"] == []
        # 项目不存在 → 404
        assert c.get("/api/wb/projects/9999/folders").status_code == 404
        assert c.post("/api/wb/projects/9999/folders", json={"name": "x"}).json()["error"]["code"] == "project_not_found"
    with wb.client() as c2:
        assert len(c2.get("/api/wb/projects/%d/folders" % p1["id"]).json()["items"]) == 1


def test_ac3_folder_isolation_and_counts(wb):
    with wb.client() as c:
        pid = create_project(c, "项目")["id"]
        fid_a = create_folder(c, pid, "文件夹甲")["id"]
        fid_b = create_folder(c, pid, "文件夹乙")["id"]
        put_assistant(c, "管家")
        # 文件夹甲：一条对话 + 草稿 + 敲定 v1；文件夹乙：仅一条对话
        owner_post_message(c, fid_a, "今甲的消息")
        msg, draft = make_draft(c, fid_a, positive="甲的正向")
        r = c.post("/api/wb/folders/%d/finalize" % fid_a, json={"draft_id": draft["id"]})
        assert r.status_code == 201
        owner_post_message(c, fid_b, "今乙的消息")
        # 会话互不串
        ma = [m["body"] for m in c.get("/api/wb/folders/%d/messages" % fid_a).json()["items"]]
        mb = [m["body"] for m in c.get("/api/wb/folders/%d/messages" % fid_b).json()["items"]]
        assert "今甲的消息" in ma and "今乙的消息" not in ma
        assert "今乙的消息" in mb and "今甲的消息" not in mb
        # 草稿/版本互不串
        assert len(c.get("/api/wb/folders/%d/drafts" % fid_a).json()["items"]) == 1
        assert c.get("/api/wb/folders/%d/drafts" % fid_b).json()["items"] == []
        assert len(c.get("/api/wb/folders/%d/versions" % fid_a).json()["items"]) == 1
        assert c.get("/api/wb/folders/%d/versions/current" % fid_b).json()["version"] is None
        # 计数
        ca = c.get("/api/wb/folders/%d/counts" % fid_a).json()["counts"]
        cb = c.get("/api/wb/folders/%d/counts" % fid_b).json()["counts"]
        assert ca == {"images": 0, "finalized": 0, "pending_owner": 0, "groups": 0, "versions": 1, "drafts": 0}
        assert cb == {"images": 0, "finalized": 0, "pending_owner": 0, "groups": 0, "versions": 0, "drafts": 0}
        # 文件夹详情包含计数、当前版本、工作台级 chat_assistant_name（无绑定字段）
        det = c.get("/api/wb/folders/%d" % fid_a).json()["folder"]
        assert det["counts"]["versions"] == 1
        assert det["current_version"]["version_no"] == 1
        assert det["chat_assistant_name"] == "管家"
        assert "bound_bot" not in det and "assistant_binding" not in det and "chat_target" not in det
        # 项目详情内嵌文件夹摘要
        proj = c.get("/api/wb/projects/%d" % pid).json()
        assert {f["id"] for f in proj["folders"]} == {fid_a, fid_b}
        assert proj["project"]["counts"]["folders"] == 2


def test_ac4_rename_updates_display_and_url(wb):
    with wb.client() as c:
        p = create_project(c, "旧项目名")
        f = create_folder(c, p["id"], "旧文件夹名")
        r = c.patch("/api/wb/projects/%d" % p["id"], json={"name": "新项目名"})
        assert r.status_code == 200 and r.json()["project"]["name"] == "新项目名"
        assert r.json()["project"]["direct_url"] == "/p/%d" % p["id"]
        r2 = c.patch("/api/wb/folders/%d" % f["id"], json={"name": "新文件夹名"})
        assert r2.status_code == 200 and r2.json()["folder"]["name"] == "新文件夹名"
        assert r2.json()["folder"]["direct_url"] == "/p/%d/f/%d" % (p["id"], f["id"])
        det = c.get("/api/wb/folders/%d" % f["id"]).json()["folder"]
        assert det["name"] == "新文件夹名"
        assert det["project"]["name"] == "新项目名"
        # 重名冲突
        p2 = create_project(c, "另一个")
        r3 = c.patch("/api/wb/projects/%d" % p2["id"], json={"name": "新项目名"})
        assert r3.status_code == 409 and r3.json()["error"]["code"] == "project_name_taken"
        f2 = create_folder(c, p["id"], "另一个文件夹")
        r4 = c.patch("/api/wb/folders/%d" % f2["id"], json={"name": "新文件夹名"})
        assert r4.status_code == 409 and r4.json()["error"]["code"] == "folder_name_taken"
        # 按旧名查不到、新名可查
        assert c.get("/api/wb/projects/%d/folders?name=旧文件夹名" % p["id"]).json()["items"] == []
        assert len(c.get("/api/wb/projects/%d/folders?name=新文件夹名" % p["id"]).json()["items"]) == 1
        # 404
        assert c.patch("/api/wb/projects/9999", json={"name": "x"}).json()["error"]["code"] == "project_not_found"
        assert c.patch("/api/wb/folders/9999", json={"name": "x"}).json()["error"]["code"] == "folder_not_found"


def test_ac5_delete_folder_soft_keeps_images_and_url(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        fid = ctx["fid"]
        image = ctx["image"]
        iid = image["id"]
        assert image["folder"]["name"] == "文件夹甲"
        assert image["direct_url"] == "/p/%d/f/%d/i/%d" % (ctx["pid"], fid, iid)
        ledger_before = c.get("/api/wb/usage/ledger").json()["total"]
        r = c.delete("/api/wb/folders/%d" % fid)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["folder_id"] == fid and body["images_unfiled"] is True and body["ledger_unchanged"] is True
        # 文件夹列表/详情 404
        assert c.get("/api/wb/folders/%d" % fid).status_code == 404
        assert c.get("/api/wb/folders/%d" % fid).json()["error"]["message"].startswith("文件夹不存在或已删除")
        # 图片仍可打开、未归类
        det = c.get("/api/wb/images/%d" % iid)
        assert det.status_code == 200
        img = det.json()["image"]
        assert img["folder"] is None and img["project"] is None
        assert img["direct_url"] == "/i/%d" % iid
        assert c.get("/api/wb/images/%d/file" % iid).status_code == 200
        # 全部图片可按未归类筛选并搜索到
        assert iid in [i["id"] for i in c.get("/api/wb/images?tag=unclassified").json()["items"]]
        assert iid in [i["id"] for i in c.get("/api/wb/search?q=橘猫").json()["items"]]
        # 流水不变
        assert c.get("/api/wb/usage/ledger").json()["total"] == ledger_before
        led = c.get("/api/wb/usage/ledger").json()["items"][0]
        assert led["folder"] is not None and led["folder"]["name"] == "文件夹甲"  # 快照回退


def test_ac6_delete_project_soft(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        pid, fid, iid = ctx["pid"], ctx["fid"], ctx["image"]["id"]
        r = c.delete("/api/wb/projects/%d" % pid)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["project_id"] == pid
        assert body["deleted_folder_ids"] == [fid]
        assert body["images_preserved"] is True
        assert c.get("/api/wb/projects/%d" % pid).status_code == 404
        assert c.get("/api/wb/projects/%d" % pid).json()["error"]["message"].startswith("项目不存在或已删除")
        assert c.get("/api/wb/folders/%d" % fid).status_code == 404
        names = [p["name"] for p in c.get("/api/wb/projects").json()["items"]]
        assert "示例项目" not in names
        inc = [p["name"] for p in c.get("/api/wb/projects?include_deleted=true").json()["items"]]
        assert "示例项目" in inc
        # 图片仍在、未归类、可搜
        img = c.get("/api/wb/images/%d" % iid).json()["image"]
        assert img["folder"] is None and img["project"] is None
        assert iid in [i["id"] for i in c.get("/api/wb/images?tag=unclassified").json()["items"]]


def test_ac7_chat_assistant_single_global_setting(wb):
    with wb.client() as c:
        p = create_project(c, "P")
        f1 = create_folder(c, p["id"], "F1")["id"]
        f2 = create_folder(c, p["id"], "F2")["id"]
        # 未设置时 chat_assistant.name 为 null，不报错
        st = c.get("/api/wb/settings").json()
        assert st["chat_assistant"]["name"] is None
        assert c.get("/api/wb/folders/%d" % f1).json()["folder"]["chat_assistant_name"] is None
        # 设置一次 → 所有文件夹立即指向同一助手
        r = put_assistant(c, "管家")
        assert r["changed"] is True and r["chat_assistant"]["name"] == "管家"
        assert c.get("/api/wb/folders/%d" % f1).json()["folder"]["chat_assistant_name"] == "管家"
        assert c.get("/api/wb/folders/%d" % f2).json()["folder"]["chat_assistant_name"] == "管家"
        # 文件夹详情不含任何绑定字段
        det = c.get("/api/wb/folders/%d" % f2).json()["folder"]
        assert all(
            k == "chat_assistant_name" or ("bot" not in k.lower() and "assistant" not in k.lower()) for k in det
        )
        # 未设置/无效名称校验
        for bad in ("", "   ", "z" * 51):
            rb = c.put("/api/wb/settings/chat-assistant", json={"name": bad})
            assert rb.status_code == 422 and rb.json()["error"]["code"] == "name_invalid"
        # 改名：新消息发往新助手、历史 sender_name 不变（O6）
        msg, _draft = make_draft(c, f1, assistant="管家", positive="v1 草稿")
        assert msg["sender_name"] == "管家"
        put_assistant(c, "助手乙")
        m = c.get("/api/wb/folders/%d/messages" % f1).json()
        assert m["assistant_name"] == "助手乙"
        old = [x for x in m["items"] if x["sender_type"] == "assistant"][0]
        assert old["sender_name"] == "管家"
        # 新助手可回帖，旧助手不行
        assert assistant_post(c, f1, "助理乙", body="hi").status_code == 403
        assert assistant_post(c, f1, "助手乙", body="hi").status_code == 201
        # 设置历史
        hist = c.get("/api/wb/settings").json()["history"]
        assert hist[0]["action"] == "set_assistant" and hist[0]["subject"] == "助手乙"
    with wb.client() as c2:
        assert c2.get("/api/wb/settings").json()["chat_assistant"]["name"] == "助手乙"


def test_ac8_zero_cost_invariants(wb):
    with wb.client() as c:
        # 建/改名/删项目与文件夹不产生批次与流水
        p = create_project(c, "项目0")
        f = create_folder(c, p["id"], "文件夹0")
        c.patch("/api/wb/projects/%d" % p["id"], json={"name": "项目0改"})
        c.patch("/api/wb/folders/%d" % f["id"], json={"name": "文件夹0改"})
        c.delete("/api/wb/folders/%d" % f["id"])
        f2 = create_folder(c, p["id"], "文件夹1")
        c.delete("/api/wb/projects/%d" % p["id"])
        assert c.get("/api/wb/usage/ledger").json()["total"] == 0
        gens = c.get("/api/wb/generations").json()["total"]
        assert gens == 0
        # 设置读写也不产生流水
        put_assistant(c, "管家")
        c.put("/api/wb/settings/finalize-grants", json={"mode": "list", "bots": ["b1"]})
        assert c.get("/api/wb/usage/ledger").json()["total"] == 0


def test_finalize_grants_modes_and_history(wb):
    with wb.client() as c:
        st = c.get("/api/wb/settings").json()
        assert st["finalize_grants"]["mode"] == "none"
        assert st["finalize_grants"]["effective_bots"] == []
        # 名单授权
        r = c.put("/api/wb/settings/finalize-grants", json={"mode": "list", "bots": [" 助手甲 ", "助手甲", "助手乙"]})
        assert r.status_code == 200, r.text
        g = r.json()["finalize_grants"]
        assert g["mode"] == "list" and g["bots"] == ["助手甲", "助手乙"]
        assert g["effective_bots"] == ["助手甲", "助手乙"]
        # 非法 bot 名
        rb = c.put("/api/wb/settings/finalize-grants", json={"mode": "list", "bots": ["", "x" * 51]})
        assert rb.status_code == 422 and rb.json()["error"]["code"] == "invalid_bot_name"
        # 切 all：bots 保留但不生效（O8）
        r2 = c.put("/api/wb/settings/finalize-grants", json={"mode": "all"})
        assert r2.status_code == 200
        g2 = r2.json()["finalize_grants"]
        assert g2["mode"] == "all" and g2["bots"] == ["助手甲", "助手乙"]
        assert g2["effective_bots"] == ["*"]
        # bots 省略保留现名单
        r3 = c.put("/api/wb/settings/finalize-grants", json={"mode": "none"})
        g3 = r3.json()["finalize_grants"]
        assert g3["mode"] == "none" and g3["bots"] == ["助手甲", "助手乙"] and g3["effective_bots"] == []
        # 切回 list 恢复
        r4 = c.put("/api/wb/settings/finalize-grants", json={"mode": "list", "bots": ["助手甲"]})
        g4 = r4.json()["finalize_grants"]
        assert g4["effective_bots"] == ["助手甲"] and g4["bots"] == ["助手甲"]
        # 历史按动作记录、最新在前
        hist = c.get("/api/wb/settings").json()["history"]
        actions = [h["action"] for h in hist]
        assert "grant_bot" in actions and "revoke_bot" in actions
        assert "grant_all" in actions and "set_mode_none" in actions and "revoke_all" in actions
        ids = [h["id"] for h in hist]
        assert ids == sorted(ids, reverse=True)
        # 非法 mode
        bad = c.put("/api/wb/settings/finalize-grants", json={"mode": "everyone"})
        assert bad.status_code == 422
        # 历史只追加（不提供删改路由）
        assert c.delete("/api/wb/settings/history").status_code in (404, 405)


def test_ac72_not_found_messages_readable(wb):
    with wb.client() as c:
        for path, code in (
            ("/api/wb/projects/999", "project_not_found"),
            ("/api/wb/folders/999", "folder_not_found"),
            ("/api/wb/images/999", "image_not_found"),
            ("/api/wb/versions/999", "version_not_found"),
        ):
            r = c.get(path)
            assert r.status_code == 404, path
            err = r.json()["error"]
            assert err["code"] == code
            assert "不存在或已删除" in err["message"] or "不存在" in err["message"]
        # 未知页面路径一律 200 回 SPA（由前端渲染 NotFound）
        for page in ("/p/999", "/p/1/f/999", "/i/999", "/unknown-page"):
            r = c.get(page)
            assert r.status_code == 200 and "提示词工作台" in r.text


def test_bot_header_validation(wb):
    with wb.client() as c:
        # 空 / 超长 / 控制字符 → 400 invalid_bot_header
        for raw in ("", "   ", "x" * 51, "bad\x01bot"):
            r = c.get("/api/wb/projects", headers={"X-WB-Bot": raw.encode("utf-8")})
            assert r.status_code == 400, (raw, r.text)
            assert r.json()["error"]["code"] == "invalid_bot_header"
        # 合法 bot 可读项目列表
        assert c.get("/api/wb/projects", headers=bot("助手甲")).status_code == 200
        # bot 调主人专属接口 → 403 owner_only 且设置不变
        for method, path, payload in (
            ("GET", "/api/wb/settings", None),
            ("PUT", "/api/wb/settings/chat-assistant", {"name": "坏人"}),
            ("PUT", "/api/wb/settings/finalize-grants", {"mode": "all"}),
        ):
            r = c.request(method, path, json=payload, headers=bot("助手甲"))
            assert r.status_code == 403, (path, r.text)
            assert r.json()["error"]["code"] == "owner_only"
        st = c.get("/api/wb/settings").json()
        assert st["chat_assistant"]["name"] is None
        assert st["finalize_grants"]["mode"] == "none"
