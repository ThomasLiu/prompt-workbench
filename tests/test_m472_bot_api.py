"""item 472 bot 权限与可见性（AC-75~AC-85；含 AC-65/80 的 bot 视角）。"""

from __future__ import annotations

import hashlib
import json
import sqlite3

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

REMOTE_A = "doubao-seedream-5-5-261028"


def _db(wb):
    conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
    conn.row_factory = sqlite3.Row
    return conn


def _state_snapshot(wb) -> dict:
    tables = (
        "projects", "folders", "setting_change_log", "folder_messages", "folder_drafts",
        "folder_finalized_versions", "review_requests", "review_request_items", "annotations",
        "generation_groups", "generations", "generation_items", "usage_ledger",
        "provider_configs", "model_configs", "audit_events", "app_settings",
    )
    conn = _db(wb)
    try:
        snap: dict = {}
        for t in tables:
            snap[t] = [dict(r) for r in conn.execute("SELECT * FROM %s ORDER BY rowid" % t).fetchall()]
        return snap
    finally:
        conn.close()


def test_ac75_bot_reads_all_records(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=2)
        pid, fid = ctx["pid"], ctx["fid"]
        iid = ctx["image"]["id"]
        ann = create_annotation(c, iid, "bot 可读批注")
        c.put("/api/wb/images/%d/good" % iid, json={"good": True, "note": "好"})
        c.post("/api/wb/images/%d/review/request" % iid, json={"note": "请主人看"}, headers=bot("助手甲"))
        r = c.post(
            "/api/wb/review-requests",
            json={"images": [{"image_id": iid, "annotation_ids": [ann["id"]], "overlay_preview_png_base64": __import__("base64").b64encode(make_png(8, 8)).decode()}]},
        )
        rr = r.json()["review_request"]
        c.post("/api/wb/images/%d/finalize" % ctx["items"][1]["id"])
        draft_msg, draft = make_draft(c, fid, assistant="管家", positive="草稿文本")
        h = bot("助手甲")
        before_ledger = c.get("/api/wb/usage/ledger").json()
        before_gen = c.get("/api/wb/generations").json()["total"]
        gets = [
            "/api/wb/projects",
            "/api/wb/projects/%d" % pid,
            "/api/wb/projects/%d/folders" % pid,
            "/api/wb/folders/%d" % fid,
            "/api/wb/folders/%d/counts" % fid,
            "/api/wb/folders/%d/messages" % fid,
            "/api/wb/folders/%d/drafts" % fid,
            "/api/wb/folders/%d/versions" % fid,
            "/api/wb/folders/%d/versions/current" % fid,
            "/api/wb/versions/%d" % ctx["version"]["id"],
            "/api/wb/models",
            "/api/wb/folders/%d/generation-panel" % fid,
            "/api/wb/folders/%d/generation-defaults" % fid,
            "/api/wb/folders/%d/generation-groups" % fid,
            "/api/wb/generation-groups/%d" % ctx["group_id"],
            "/api/wb/generation-groups/%d/progress" % ctx["group_id"],
            "/api/wb/generations/%d" % ctx["image"]["generation_id"],
            "/api/wb/generations",
            "/api/wb/images",
            "/api/wb/images/batch?ids=%d" % iid,
            "/api/wb/images/%d" % iid,
            "/api/wb/images/%d/file" % iid,
            "/api/wb/images/%d/annotations" % iid,
            "/api/wb/images/%d/overlay" % iid,
            "/api/wb/review-requests/%d" % rr["id"],
            "/api/wb/review-requests/%d/items/1/overlay" % rr["id"],
            "/api/wb/review/pending",
            "/api/wb/folders/%d/finalized" % fid,
            "/api/wb/search?q=橘猫",
            "/api/wb/usage/ledger",
            "/api/wb/usage/summary",
        ]
        for path in gets:
            rb = c.get(path, headers=h)
            assert rb.status_code == 200, (path, rb.text)
        # 记录内容与主人视角一致（详情 actions_allowed 因身份不同，剔除比较）
        owner_detail = c.get("/api/wb/images/%d" % iid).json()["image"]
        bot_detail = c.get("/api/wb/images/%d" % iid, headers=h).json()["image"]
        assert {k: v for k, v in bot_detail.items() if k != "actions_allowed"} == {
            k: v for k, v in owner_detail.items() if k != "actions_allowed"
        }
        assert bot_detail["actions_allowed"]["annotate"] is False  # bot 不可写批注
        # 读取零费用
        assert c.get("/api/wb/usage/ledger").json() == before_ledger
        assert c.get("/api/wb/generations").json()["total"] == before_gen
        # 服务商接口仍主人专属
        for path in ("/api/wb/providers", "/api/wb/providers/templates"):
            assert c.get(path, headers=h).status_code == 403


def test_ac76_bot_creates_and_finds_projects_folders(wb):
    with wb.client() as c:
        h = bot("助手甲")
        r = c.post("/api/wb/projects", json={"name": "bot项目"}, headers=h)
        assert r.status_code == 201, r.text
        pid = r.json()["project"]["id"]
        rf = c.post("/api/wb/projects/%d/folders" % pid, json={"name": "bot文件夹"}, headers=h)
        assert rf.status_code == 201
        fid = rf.json()["folder"]["id"]
        conn = _db(wb)
        try:
            prow = dict(conn.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone())
            assert prow["created_by"] == "助手甲"
            frow = dict(conn.execute("SELECT * FROM folders WHERE id=?", (fid,)).fetchone())
            assert frow["created_by"] == "助手甲"
        finally:
            conn.close()
        # 主人可见
        assert [p["id"] for p in c.get("/api/wb/projects").json()["items"]] == [pid]
        # bot 按名查找已有文件夹（A6）
        found = c.get("/api/wb/projects/%d/folders?name=bot文件夹" % pid, headers=h).json()["items"]
        assert len(found) == 1 and found[0]["id"] == fid
        assert c.get("/api/wb/projects/%d/folders?name=没有" % pid, headers=h).json()["items"] == []
        # 名称规则一致
        dup = c.post("/api/wb/projects", json={"name": "bot项目"}, headers=h)
        assert dup.status_code == 409 and dup.json()["error"]["code"] == "project_name_taken"
        dupf = c.post("/api/wb/projects/%d/folders" % pid, json={"name": "bot文件夹"}, headers=h)
        assert dupf.status_code == 409 and dupf.json()["error"]["code"] == "folder_name_taken"
        assert c.post("/api/wb/projects", json={"name": "   "}, headers=h).json()["error"]["code"] == "name_invalid"
        assert c.post("/api/wb/projects", json={"name": "x" * 51}, headers=h).json()["error"]["code"] == "name_invalid"


def test_ac77_assistant_messages_and_non_assistant_rejected(wb, mock_http):
    with wb.client() as c:
        pid = create_project(c, "P")["id"]
        fid1 = create_folder(c, pid, "F1")["id"]
        fid2 = create_folder(c, pid, "F2")["id"]
        c.put("/api/wb/settings/chat-assistant", json={"name": "管家"})
        # 主人向两个文件夹发消息，同一助手投递
        m1 = owner_post_message(c, fid1, "主人给 F1 的消息").json()["message"]
        m2 = owner_post_message(c, fid2, "主人给 F2 的消息").json()["message"]
        assert m1["delivery_status"] == "delivered" and m2["delivery_status"] == "delivered"
        # 助手可读人类消息
        inbox = c.get("/api/wb/folders/%d/messages" % fid1, headers=bot("管家")).json()["items"]
        assert any(m["body"] == "主人给 F1 的消息" for m in inbox)
        # 助手可向任意文件夹回帖/出草稿；人类可见可回
        r1 = assistant_post(c, fid1, "管家", body="F1 回复")
        r2 = assistant_post(c, fid2, "管家", body="F2 回复", draft={"positive": "F2 草稿"})
        assert r1.status_code == 201 and r2.status_code == 201 and r2.json()["draft"]["positive"] == "F2 草稿"
        human = c.get("/api/wb/folders/%d/messages" % fid1).json()["items"]
        assert any(m["sender_type"] == "assistant" and m["body"] == "F1 回复" for m in human)
        # 非对话助手 bot 不能作对话对象/不能回帖
        before = len(c.get("/api/wb/folders/%d/messages" % fid1).json()["items"])
        rb = assistant_post(c, fid1, "别的bot", body="不该出现")
        assert rb.status_code == 403 and rb.json()["error"]["code"] == "not_chat_assistant"
        assert len(c.get("/api/wb/folders/%d/messages" % fid1).json()["items"]) == before
        # 非助手 bot 仍可读
        assert c.get("/api/wb/folders/%d/messages" % fid1, headers=bot("别的bot")).status_code == 200


def test_ac78_bot_generation_and_idempotency(wb, mock_http):
    setup_provider_server(mock_http, models=[{"id": REMOTE_A, "unit_price_cents": 12}])
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        _p, key, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="bot模型", remote_id=REMOTE_A)
        # bot 用敲定版提交
        r = submit_group(c, fid, [{"model_key": key, "n": 2}], token="bot-final-1", as_bot="助手甲")
        assert r.status_code == 202, r.text
        body = r.json()
        gid = body["group"]["id"]
        assert body["group"]["initiator"] == {"type": "bot", "name": "助手甲"}
        assert body["group"]["prompt"]["source"] == "finalized" and body["group"]["prompt"]["owner_finalized"] is True
        wait_group(c, gid)
        d = group_detail(c, gid)
        b = d["batches"][0]["generation"]
        assert b["initiator"] == {"type": "bot", "name": "助手甲"}
        assert b["prompt_source"] == "finalized"
        img = d["batches"][0]["items"][0]
        assert img["initiator"] == {"type": "bot", "name": "助手甲"}
        # 幂等：同 client_token 重复 → 200 duplicate，不新建组/流水
        led_before = c.get("/api/wb/usage/ledger").json()["total"]
        r_dup = submit_group(c, fid, [{"model_key": key, "n": 2}], token="bot-final-1", as_bot="助手甲")
        assert r_dup.status_code == 200 and r_dup.json()["duplicate"] is True
        assert r_dup.json()["group"]["id"] == gid
        assert c.get("/api/wb/usage/ledger").json()["total"] == led_before
        # bot 用自己草稿提交（未经主人敲定）
        msg, draft = make_draft(c, fid, assistant="管家", positive="管家草稿正文")
        rb = submit_group(c, fid, [{"model_key": key, "n": 1}], prompt_source="bot_draft", draft_id=draft["id"], token="bot-draft-1", as_bot="管家")
        assert rb.status_code == 202, rb.text
        gb = rb.json()["group"]
        assert gb["prompt"]["source"] == "bot_draft" and gb["prompt"]["owner_finalized"] is False
        assert gb["prompt"]["label"] == "bot 草稿"
        gid2 = gb["id"]
        wait_group(c, gid2)
        b2 = group_detail(c, gid2)["batches"][0]["generation"]
        assert b2["prompt_source"] == "bot_draft" and b2["draft_id"] == draft["id"]
        assert b2["prompt_owner_finalized"] is False
        assert b2["prompt_positive_snapshot"] == "管家草稿正文"
        img2 = images_of_group(c, gid2)[0]
        assert img2["prompt_source"] == "bot_draft" and img2["prompt_version_label"] == "bot 草稿"
        assert img2["prompt_owner_finalized"] is False
        # 失败口径相同：默认沿用记忆更新（提交成功即记忆）
        defaults = c.get("/api/wb/folders/%d/generation-defaults" % fid).json()
        assert defaults["source"] == "folder" and defaults["items"] == [{"model_key": key, "n": 1}]


def test_ac79_pending_review_queue_badge_and_withdraw(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=2)
        a, b = [i["id"] for i in ctx["items"]]
        # 主人界面/接口无「请主人看」：调 F2/F3 → 403 bot_identity_required
        assert c.post("/api/wb/images/%d/review/request" % a, json={"note": "x"}).json()["error"]["code"] == "bot_identity_required"
        assert c.post("/api/wb/images/%d/review/withdraw" % a).json()["error"]["code"] == "bot_identity_required"
        # bot 标记（说明 ≤200）
        r = c.post("/api/wb/images/%d/review/request" % a, json={"note": "请看这张"}, headers=bot("助手甲"))
        assert r.status_code == 200 and r.json()["review"]["state"] == "pending_owner"
        c.post("/api/wb/images/%d/review/request" % b, json={"note": "还有这张"}, headers=bot("助手乙"))
        pend = c.get("/api/wb/review/pending").json()
        assert pend["total"] == 2 and pend["filtered_total"] == 2
        # 与不错正交：bot 标不错不改 review_state
        g = c.put("/api/wb/images/%d/good" % a, json={"good": True, "note": "bot 觉得好"}, headers=bot("助手甲"))
        assert g.status_code == 200
        assert g.json()["review"]["state"] == "pending_owner"
        assert g.json()["good"]["marked"] is True and g.json()["good"]["by"] == "助手甲"
        # 撤销仅置位者本人；撤销后出队、不错保留
        assert c.post("/api/wb/images/%d/review/withdraw" % b, headers=bot("助手甲")).status_code == 403
        wd = c.post("/api/wb/images/%d/review/withdraw" % a, headers=bot("助手甲"))
        assert wd.status_code == 200 and wd.json()["review"]["state"] == "none"
        pend2 = c.get("/api/wb/review/pending").json()
        assert pend2["total"] == 1
        d = c.get("/api/wb/images/%d" % a).json()["image"]
        assert d["good"]["marked"] is True and d["review"]["state"] == "none"
        # 重启保留待看队列
    with wb.client() as c2:
        pend3 = c2.get("/api/wb/review/pending").json()
        assert [im["id"] for gr in pend3["groups"] for fo in gr["folders"] for im in fo["images"]] == [b]


def test_ac80_owner_seen_returned_and_bot_finalize_not_seen(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=3)
        a, b, d = [i["id"] for i in ctx["items"]]
        # 主人已看
        c.post("/api/wb/images/%d/review/request" % a, json={"note": "请看一下"}, headers=bot("助手甲"))
        rs = c.post("/api/wb/images/%d/review/seen" % a)
        assert rs.status_code == 200 and rs.json()["review"]["state"] == "seen"
        assert rs.json()["review"]["decided_by"] == "主人"
        # 退回（≤200 字意见）
        c.post("/api/wb/images/%d/review/request" % b, json={"note": "请看"}, headers=bot("助手甲"))
        assert c.post("/api/wb/images/%d/review/return" % b, json={"note": "x" * 201}).status_code == 422
        rr = c.post("/api/wb/images/%d/review/return" % b, json={"note": "光影偏冷，请调暖"})
        assert rr.status_code == 200 and rr.json()["review"]["state"] == "returned"
        assert rr.json()["review"]["return_note"] == "光影偏冷，请调暖"
        # bot 可读已看/已退回与意见
        ba = c.get("/api/wb/images/%d" % a, headers=bot("助手甲")).json()["image"]["review"]
        bb = c.get("/api/wb/images/%d" % b, headers=bot("助手甲")).json()["image"]["review"]
        assert ba["state"] == "seen" and bb["state"] == "returned" and bb["return_note"] == "光影偏冷，请调暖"
        # 主人定稿/不错/批注 pending 图自动转已看
        c.post("/api/wb/images/%d/review/request" % a, headers=bot("助手甲"))  # seen 不可重开会被拒
        assert c.get("/api/wb/images/%d" % a).json()["image"]["review"]["state"] == "seen"
        # 授权 bot 定稿不视同已看
        c.post("/api/wb/images/%d/review/request" % d, json={"note": "请定稿"}, headers=bot("助手甲"))
        c.put("/api/wb/settings/finalize-grants", json={"mode": "list", "bots": ["助手甲"]})
        bf = c.post("/api/wb/images/%d/finalize" % d, headers=bot("助手甲"))
        assert bf.status_code == 200 and bf.json()["finalized"]["by"] == "助手甲"
        assert bf.json()["review"]["state"] == "pending_owner"
        # 仍留在待看队列并带 finalized 字段
        pend = c.get("/api/wb/review/pending").json()
        found = [im for gr in pend["groups"] for fo in gr["folders"] for im in fo["images"] if im["id"] == d][0]
        assert found["finalized"]["by"] == "助手甲"
        # 被退回的图已出队（returned 不在 pending_owner 队列）
        assert b not in [im["id"] for gr in pend["groups"] for fo in gr["folders"] for im in fo["images"]]


def test_ac81_bot_reads_annotations_and_based_on_regenerate(wb, mock_http):
    setup_provider_server(
        mock_http,
        models=[{"id": REMOTE_A, "unit_price_cents": 12}, {"id": "gpt-image-1", "unit_price_cents": 20}],
    )
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        _p1, key_src, _m1 = create_provider_model(
            c, mock_http.url, template="openai_compat", name="源", remote_id=REMOTE_A,
            capabilities={"modes": ["t2i"], "max_n": 4, "supports_seed": True, "supports_negative": True, "sizes": ["1K", "2K"]},
        )
        r = submit_group(c, fid, [{"model_key": key_src, "n": 1, "params": {"size": "2K", "seed": 7}}], as_bot="助手甲")
        gid = r.json()["group"]["id"]
        wait_group(c, gid)
        sid = images_of_group(c, gid)[0]["id"]
        ann = create_annotation(c, sid, "批注：领带更稳重")
        h = bot("助手乙")
        # bot 可读任意图批注与提示词快照
        al = c.get("/api/wb/images/%d/annotations" % sid, headers=h).json()["items"]
        assert len(al) == 1 and al[0]["text"] == "批注：领带更稳重"
        det = c.get("/api/wb/images/%d" % sid, headers=h).json()["image"]
        assert det["prompt"]["positive"].startswith("一只戴红色围巾的橘猫")
        assert det["api_params"]["recorded"]["seed"] == 7
        # bot 提交基于某图再生成（来源/沿用/参考图开关）
        _p2, key_tgt, _m2 = create_provider_model(
            c, mock_http.url, template="openai_compat", name="目标", remote_id="gpt-image-1",
            capabilities={"modes": ["t2i"], "max_n": 4, "supports_seed": True, "supports_negative": True, "sizes": ["1024x1024"]},
        )
        rb = submit_group(
            c, fid, [{"model_key": key_tgt, "n": 1}],
            origin_type="based_on_image", source_image_id=sid,
            reuse_recorded_params=True, use_ref_image=False, as_bot="助手乙",
        )
        assert rb.status_code == 202, rb.text
        gid2 = rb.json()["group"]["id"]
        assert rb.json()["group"]["initiator"] == {"type": "bot", "name": "助手乙"}
        wait_group(c, gid2)
        b = group_detail(c, gid2)["batches"][0]["generation"]
        assert b["initiator"] == {"type": "bot", "name": "助手乙"}
        assert b["origin_type"] == "based_on_image" and b["source_image_id"] == sid
        assert b["api_params"]["reused_from_generation_id"] == gid
        # 不支持参考图的模型 → 422 ref_image_not_supported（bot 同样受校验）
        r_ref = submit_group(
            c, fid, [{"model_key": key_tgt, "n": 1}],
            origin_type="based_on_image", source_image_id=sid, use_ref_image=True, as_bot="助手乙",
        )
        assert r_ref.status_code == 422 and r_ref.json()["error"]["code"] == "ref_image_not_supported"


def test_ac82_bot_forbidden_writes(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        fid, iid = ctx["fid"], ctx["image"]["id"]
        ann = create_annotation(c, iid, "已有批注")
        _msg, draft = make_draft(c, fid, positive="草稿")
        c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": draft["id"]})
        owner_msg = owner_post_message(c, fid, "主人消息").json()["message"]
        c.post("/api/wb/images/%d/finalize" % iid)
        _p = c.post(
            "/api/wb/providers",
            json={"template": "openai_compat", "name": "受保护", "base_url": mock_http.url, "api_key": TEST_API_KEY, "run_test_pull": False},
        ).json()["provider"]["id"]
        c.post("/api/wb/images/%d/review/request" % iid, headers=bot("助手甲"))
        h = bot("助手甲")
        before = _state_snapshot(wb)
        image_bytes = c.get("/api/wb/images/%d/file" % iid).content
        ledger_before = c.get("/api/wb/usage/ledger").json()
        attempts = [
            ("GET", "/api/wb/settings", None, "owner_only"),
            ("PUT", "/api/wb/settings/chat-assistant", {"name": "坏人"}, "owner_only"),
            ("PUT", "/api/wb/settings/finalize-grants", {"mode": "all"}, "owner_only"),
            ("POST", "/api/wb/folders/%d/messages/%d/retry" % (fid, owner_msg["id"]), {}, "owner_only"),
            ("PATCH", "/api/wb/drafts/%d" % draft["id"], {"positive": "篡改"}, "owner_only"),
            ("POST", "/api/wb/drafts/%d/discard" % draft["id"], {}, "owner_only"),
            ("POST", "/api/wb/folders/%d/finalize" % fid, {"draft_id": draft["id"]}, "owner_only"),
            ("POST", "/api/wb/images/%d/annotations" % iid, {"shape": "rect", "geometry": {"x": 0.1, "y": 0.1, "w": 0.1, "h": 0.1}, "text": "x"}, "owner_only"),
            ("PATCH", "/api/wb/annotations/%d" % ann["id"], {"text": "篡改"}, "owner_only"),
            ("DELETE", "/api/wb/annotations/%d" % ann["id"], None, "owner_only"),
            ("POST", "/api/wb/review-requests", {"images": []}, "owner_only"),
            ("POST", "/api/wb/images/%d/review/seen" % iid, None, "owner_only"),
            ("POST", "/api/wb/images/%d/review/return" % iid, {"note": "x"}, "owner_only"),
            ("GET", "/api/wb/images/%d/download" % iid, None, "owner_only"),
            ("GET", "/api/wb/folders/%d/finalized/export" % fid, None, "owner_only"),
            ("GET", "/api/wb/providers/templates", None, "owner_only"),
            ("GET", "/api/wb/providers", None, "owner_only"),
            ("POST", "/api/wb/providers", {"template": "volcengine", "api_key": TEST_API_KEY}, "owner_only"),
            ("PATCH", "/api/wb/providers/%d" % _p, {"name": "x"}, "owner_only"),
            ("PUT", "/api/wb/providers/%d/key" % _p, {"api_key": TEST_API_KEY}, "owner_only"),
            ("DELETE", "/api/wb/providers/%d/key" % _p, None, "owner_only"),
            ("POST", "/api/wb/providers/%d/test" % _p, None, "owner_only"),
            ("POST", "/api/wb/providers/%d/pull" % _p, None, "owner_only"),
            ("GET", "/api/wb/providers/%d/candidates" % _p, None, "owner_only"),
            ("POST", "/api/wb/providers/%d/models" % _p, {"selections": []}, "owner_only"),
            ("POST", "/api/wb/models/%s/enable" % ctx["model_key"], {"enabled": False}, "owner_only"),
            ("POST", "/api/wb/models/%s/test" % ctx["model_key"], None, "owner_only"),
            # 未授权 bot 定稿/取消定稿/批量 → finalize_not_authorized
            ("POST", "/api/wb/images/%d/finalize" % iid, None, "finalize_not_authorized"),
            ("DELETE", "/api/wb/images/%d/finalize" % iid, None, "finalize_not_authorized"),
            ("POST", "/api/wb/images/finalize-batch", {"image_ids": [iid]}, "finalize_not_authorized"),
            ("POST", "/api/wb/images/unfinalize-batch", {"image_ids": [iid]}, "finalize_not_authorized"),
        ]
        for method, path, payload, code in attempts:
            rr = c.request(method, path, json=payload, headers=h)
            assert rr.status_code == 403, (method, path, rr.text)
            assert rr.json()["error"]["code"] == code, (method, path, rr.json())
        after = _state_snapshot(wb)
        assert after == before
        assert c.get("/api/wb/images/%d/file" % iid).content == image_bytes
        assert c.get("/api/wb/usage/ledger").json() == ledger_before


def test_ac83_bot_initiator_labels_visibility(wb, mock_http):
    setup_provider_server(mock_http, models=[{"id": REMOTE_A, "unit_price_cents": 12}])
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        _p, key, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="可见模型", remote_id=REMOTE_A)
        c.put("/api/wb/settings/chat-assistant", json={"name": "管家"})
        owner_post_message(c, fid, "主人消息")
        msg, draft = make_draft(c, fid, assistant="管家", positive="管家草稿")
        r = submit_group(c, fid, [{"model_key": key, "n": 1}], as_bot="管家")
        gid = r.json()["group"]["id"]
        assert r.json()["group"]["initiator"] == {"type": "bot", "name": "管家"}
        wait_group(c, gid)
        # 同一文件夹互见：对话（主人/助手）、草稿、生成组/图片
        msgs = c.get("/api/wb/folders/%d/messages" % fid).json()["items"]
        assert {m["sender_type"] for m in msgs} >= {"owner", "assistant"}
        drafts = c.get("/api/wb/folders/%d/drafts" % fid).json()["items"]
        assert any(dd["author"] == "管家" and dd["author_type"] == "bot" for dd in drafts)
        img = images_of_group(c, gid)[0]
        assert img["initiator"] == {"type": "bot", "name": "管家"}
        d = c.get("/api/wb/images/%d" % img["id"]).json()["image"]
        assert d["initiator"] == {"type": "bot", "name": "管家"}
        b = group_detail(c, gid)["batches"][0]["generation"]
        assert b["initiator"] == {"type": "bot", "name": "管家"}
        before = {
            "msgs": c.get("/api/wb/folders/%d/messages" % fid).json()["items"],
            "groups": c.get("/api/wb/folders/%d/generation-groups" % fid).json()["items"],
            "image": d,
        }
    with wb.client() as c2:
        assert c2.get("/api/wb/folders/%d/messages" % fid).json()["items"] == before["msgs"]
        assert c2.get("/api/wb/folders/%d/generation-groups" % fid).json()["items"] == before["groups"]
        assert c2.get("/api/wb/images/%d" % img["id"]).json()["image"] == before["image"]


def test_ac84_bot_usage_ledger_and_initiator_summary(wb, mock_http):
    setup_provider_server(mock_http, models=[{"id": REMOTE_A, "unit_price_cents": 12}])
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        _p, key, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="用量模型", remote_id=REMOTE_A)
        r1 = submit_group(c, fid, [{"model_key": key, "n": 2}])
        wait_group(c, r1.json()["group"]["id"])
        r2 = submit_group(c, fid, [{"model_key": key, "n": 1}], as_bot="助手甲")
        wait_group(c, r2.json()["group"]["id"])
        rows = c.get("/api/wb/usage/ledger").json()["items"]
        bot_row = [r for r in rows if r["initiator"]["name"] == "助手甲"][0]
        assert bot_row["initiator"] == {"type": "bot", "name": "助手甲"}
        assert bot_row["amount_cents"] == 12
        assert any(r["initiator"] == {"type": "owner", "name": "主人"} for r in rows)
        s = c.get("/api/wb/usage/summary").json()
        init = {g["key"]: g for g in s["by_initiator"]}
        assert init["主人"]["amount_cents"] == 24 and init["主人"]["type"] == "owner"
        assert init["助手甲"]["amount_cents"] == 12 and init["助手甲"]["type"] == "bot"
        # 合计 = 流水之和
        assert s["totals"]["amount_cents"] == 36
        assert sum(g["amount_cents"] for g in s["by_initiator"]) == 36
        # 按发起方筛选
        only_bot = c.get("/api/wb/usage/summary?by=%s" % "助手甲").json()
        assert only_bot["totals"]["amount_cents"] == 12 and only_bot["totals"]["rows"] == 1


def test_ac85_no_key_anywhere_bot_cannot_read_key(wb, mock_http):
    setup_provider_server(mock_http, models=[{"id": REMOTE_A, "unit_price_cents": 12}], api_key=TEST_API_KEY)
    sentinel = "sk-wb472-SENTINEL-SECRET-9f3c2a7e"
    with wb.client() as c:
        setup_provider_server(mock_http, models=[{"id": REMOTE_A, "unit_price_cents": 12}], api_key=sentinel)
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        r = c.post(
            "/api/wb/providers",
            json={"template": "openai_compat", "name": "哨兵", "base_url": mock_http.url, "api_key": sentinel},
        )
        assert r.status_code == 201, r.text
        pid = r.json()["provider"]["id"]
        imp = c.post("/api/wb/providers/%d/models" % pid, json={"selections": [{"remote_id": REMOTE_A}]})
        key = imp.json()["created"][0]["key"]
        r_sub = submit_group(c, fid, [{"model_key": key, "n": 1}])
        gid = r_sub.json()["group"]["id"]
        wait_group(c, gid)
        iid = images_of_group(c, gid)[0]["id"]
        ann = create_annotation(c, iid, "批注")
        all_texts = []
        for path in (
            "/api/wb/projects", "/api/wb/folders/%d" % fid, "/api/wb/folders/%d/messages" % fid,
            "/api/wb/folders/%d/drafts" % fid, "/api/wb/folders/%d/versions" % fid,
            "/api/wb/models", "/api/wb/folders/%d/generation-panel" % fid,
            "/api/wb/generation-groups/%d" % gid, "/api/wb/generations/%d" % r_sub.json()["generations"][0]["id"],
            "/api/wb/images/%d" % iid, "/api/wb/images/%d/annotations" % iid,
            "/api/wb/usage/ledger", "/api/wb/usage/summary", "/api/wb/providers",
            "/api/wb/providers/%d/candidates" % pid, "/api/system/info", "/api/models",
            "/api/wb/search?q=橘猫",
        ):
            rr = c.get(path)
            assert rr.status_code == 200, (path, rr.text)
            all_texts.append(rr.text)
        # 掩码尾号可见（仅主人），明文 key 处处不可见
        assert any(("2a7e") in t for t in all_texts)
        for t in all_texts:
            assert sentinel not in t
        # 日志 / 导出 dump 无明文
        log_text = (wb.home / "logs" / "workbench.log").read_text(encoding="utf-8")
        assert sentinel not in log_text
        from workbench.services.maintenance import export_dump

        out = wb.tmp / "dump-ac85.json"
        export_dump(c.app.state.settings, out)
        assert sentinel not in out.read_text(encoding="utf-8")
        # bot 无法读 key：服务商接口一律 403，其他响应也不含 key
        for path in ("/api/wb/providers", "/api/wb/providers/templates", "/api/wb/providers/%d/candidates" % pid):
            rb = c.get(path, headers=bot("助手甲"))
            assert rb.status_code == 403 and sentinel not in rb.text
        # bot 能读的记录里没有 key
        for path in ("/api/wb/images/%d" % iid, "/api/wb/generation-groups/%d" % gid, "/api/wb/usage/ledger"):
            rb = c.get(path, headers=bot("助手甲"))
            assert rb.status_code == 200 and sentinel not in rb.text
