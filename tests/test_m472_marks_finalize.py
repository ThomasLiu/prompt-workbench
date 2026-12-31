"""item 472 标记、审阅状态机、定稿与导出（AC-58~AC-66）。"""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import zipfile

import pytest

from fake_provider_server import TEST_API_KEY, setup_provider_server
from wb_helpers import (
    assistant_post,
    bot,
    create_annotation,
    create_provider_model,
    create_project,
    create_folder,
    folder_with_version,
    group_detail,
    images_of_group,
    make_draft,
    quick_generated_image,
    submit_group,
    tok,
    wait_group,
)


def _set_grants(c, mode, bots=None):
    payload = {"mode": mode}
    if bots is not None:
        payload["bots"] = bots
    r = c.put("/api/wb/settings/finalize-grants", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def _audit_rows(wb, action):
    conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM audit_events WHERE action=? ORDER BY id", (action,)).fetchall()]
    finally:
        conn.close()


def test_ac58_good_and_note(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid = ctx["image"]["id"]
        r = c.put("/api/wb/images/%d/good" % iid, json={"good": True, "note": "构图不错"})
        assert r.status_code == 200, r.text
        g = r.json()["good"]
        assert g["marked"] is True and g["note"] == "构图不错" and g["by"] == "主人" and g["at"]
        assert r.json()["image_id"] == iid
        # 各视图可见：详情 / 全部图片 / 批次
        d = c.get("/api/wb/images/%d" % iid).json()["image"]
        assert d["good"] == g
        listed = c.get("/api/wb/images").json()["items"]
        assert [i for i in listed if i["id"] == iid][0]["good"] == g
        # 备注上限 200
        r_long = c.put("/api/wb/images/%d/good" % iid, json={"good": True, "note": "x" * 201})
        assert r_long.status_code == 422 and r_long.json()["error"]["code"] == "note_too_long"
        assert c.put("/api/wb/images/%d/good" % iid, json={"good": True, "note": "x" * 200}).status_code == 200
        # bot 可标记（记录 bot 名）
        rb = c.put("/api/wb/images/%d/good" % iid, json={"good": True, "note": "bot 也说好"}, headers=bot("助手甲"))
        assert rb.status_code == 200 and rb.json()["good"]["by"] == "助手甲"
        # 取消不错
        r2 = c.put("/api/wb/images/%d/good" % iid, json={"good": False})
        assert r2.status_code == 200
        assert r2.json()["good"] == {"marked": False, "note": "", "by": None, "at": None}
        # 重新标记后重启保留
        c.put("/api/wb/images/%d/good" % iid, json={"good": True, "note": "持久化"})
    with wb.client() as c2:
        d2 = c2.get("/api/wb/images/%d" % iid).json()["image"]
        assert d2["good"]["marked"] is True and d2["good"]["note"] == "持久化"


def test_ac59_good_filter_and_count(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=2)
        a, b = [i["id"] for i in ctx["items"]]
        c.put("/api/wb/images/%d/good" % a, json={"good": True, "note": "好"})
        r = c.get("/api/wb/images?tag=good").json()
        assert [i["id"] for i in r["items"]] == [a]
        assert r["facets"]["good"] == 1 and r["facets"]["total"] == 2
        assert r["total"] == 1
        # 取消后消失
        c.put("/api/wb/images/%d/good" % a, json={"good": False})
        r2 = c.get("/api/wb/images?tag=good").json()
        assert r2["items"] == [] and r2["facets"]["good"] == 0
        # 失败图不提供「不错」（409）
        ctrl = setup_provider_server(mock_http, models=[{"id": "gpt-image-1"}], fail_models=["gpt-image-1"])
        _p, key_fail, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="失败", remote_id="gpt-image-1")
        r_sub = submit_group(c, ctx["fid"], [{"model_key": key_fail, "n": 1}], version_id=ctx["version"]["id"])
        wait_group(c, r_sub.json()["group"]["id"])
        failed = images_of_group(c, r_sub.json()["group"]["id"])[0]
        rf = c.put("/api/wb/images/%d/good" % failed["id"], json={"good": True})
        assert rf.status_code == 409 and rf.json()["error"]["code"] == "image_not_success"
        # facets 只统计成功标记
        assert c.get("/api/wb/images").json()["facets"]["good"] == 0


def test_ac60_finalize_owner_and_authorized_bot(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=2)
        a, b = [i["id"] for i in ctx["items"]]
        # 主人单张定稿
        r = c.post("/api/wb/images/%d/finalize" % a)
        assert r.status_code == 200, r.text
        j = r.json()
        assert j["changed"] is True and j["image_id"] == a
        assert j["finalized"]["by"] == "主人" and j["finalized"]["by_type"] == "owner" and j["finalized"]["at"]
        # 已定稿幂等
        r2 = c.post("/api/wb/images/%d/finalize" % a)
        assert r2.status_code == 200 and r2.json()["changed"] is False
        # 不移动不改归属与标记
        d = c.get("/api/wb/images/%d" % a).json()["image"]
        assert d["folder"]["id"] == ctx["fid"] and d["direct_url"].startswith("/p/%d/f/" % ctx["pid"])
        c.put("/api/wb/images/%d/good" % a, json={"good": True, "note": "好"})
        # 授权 bot 定稿（按 bot 名）
        _set_grants(c, "list", ["助手甲"])
        rb = c.post("/api/wb/images/%d/finalize" % b, headers=bot("助手甲"))
        assert rb.status_code == 200, rb.text
        assert rb.json()["finalized"]["by"] == "助手甲" and rb.json()["finalized"]["by_type"] == "bot"
        # 未授权 bot → 403 且状态不变
        ctx2 = quick_generated_image(c, mock_http, project_name="P2", folder_name="F2")
        cid = ctx2["image"]["id"]
        before = c.get("/api/wb/images/%d" % cid).json()["image"]
        audit_before = len(_audit_rows(wb, "image.finalize"))
        rb2 = c.post("/api/wb/images/%d/finalize" % cid, headers=bot("助手乙"))
        assert rb2.status_code == 403 and rb2.json()["error"]["code"] == "finalize_not_authorized"
        after = c.get("/api/wb/images/%d" % cid).json()["image"]
        assert after["finalized"] is None and after["review"] == before["review"]
        assert len(_audit_rows(wb, "image.finalize")) == audit_before
        # 批量定稿（跨文件夹）：用户可多张
        r_batch = c.post("/api/wb/images/finalize-batch", json={"image_ids": [cid, a]})
        assert r_batch.status_code == 200
        assert set(r_batch.json()["finalized"]) == {cid, a} and r_batch.json()["skipped"] == []
        # 定稿人/时间审计
        rows = _audit_rows(wb, "image.finalize")
        assert any(json.loads(r["detail_json"]).get("actor") == "助手甲" for r in rows)
        assert any(json.loads(r["detail_json"]).get("actor") == "主人" for r in rows)


def test_ac61_finalized_page_fields(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=2)
        fid = ctx["fid"]
        a, b = [i["id"] for i in ctx["items"]]
        # 空定稿页
        empty = c.get("/api/wb/folders/%d/finalized" % fid).json()
        assert empty["items"] == [] and empty["total"] == 0
        c.post("/api/wb/images/%d/finalize" % a)
        c.post("/api/wb/images/%d/finalize" % b)
        page = c.get("/api/wb/folders/%d/finalized" % fid).json()
        assert page["total"] == 2 and len(page["items"]) == 2
        # 按 finalized_at DESC, id DESC → 同秒定稿时 id 大者在前
        assert [i["id"] for i in page["items"]] == [b, a]
        for item in page["items"]:
            # 缩略图(image_url)/提示词版本/模型/生成时间/定稿时间/定稿人
            assert item["image_url"] == "/api/wb/images/%d/file" % item["id"]
            assert item["prompt_version_label"] == "v1"
            assert item["model_display_name"]
            assert item["generated_at"]
            assert item["finalized"]["at"] and item["finalized"]["by"] == "主人"
        # 分页
        p1 = c.get("/api/wb/folders/%d/finalized?limit=1&offset=0" % fid).json()
        assert p1["has_more"] is True and len(p1["items"]) == 1
        p2 = c.get("/api/wb/folders/%d/finalized?limit=1&offset=1" % fid).json()
        assert p2["has_more"] is False and p2["items"][0]["id"] == a
        # 可进详情/对比
        assert c.get("/api/wb/images/%d" % a).status_code == 200
        assert len(c.get("/api/wb/images/batch?ids=%d,%d" % (a, b)).json()["items"]) == 2
        # 文件夹不存在 → 404
        assert c.get("/api/wb/folders/9999/finalized").status_code == 404


def test_ac62_unfinalize_keeps_image_and_marks(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        fid, iid = ctx["fid"], ctx["image"]["id"]
        ann = create_annotation(c, iid, "批注保留")
        c.put("/api/wb/images/%d/good" % iid, json={"good": True, "note": "好"})
        c.post("/api/wb/images/%d/finalize" % iid)
        led_before = c.get("/api/wb/usage/ledger").json()
        r = c.delete("/api/wb/images/%d/finalize" % iid)
        assert r.status_code == 200
        assert r.json()["changed"] is True and r.json()["finalized"] is None
        # 未定稿再取消 → changed false 幂等
        r2 = c.delete("/api/wb/images/%d/finalize" % iid)
        assert r2.status_code == 200 and r2.json()["changed"] is False
        # 其他标记与流水不变；图仍在历史/全部图片
        d = c.get("/api/wb/images/%d" % iid).json()["image"]
        assert d["finalized"] is None
        assert d["good"]["marked"] is True and d["good"]["note"] == "好"
        assert d["annotation_count"] == 1
        assert c.get("/api/wb/usage/ledger").json() == led_before
        assert iid in [i["id"] for i in c.get("/api/wb/images").json()["items"]]
        assert c.get("/api/wb/folders/%d/finalized" % fid).json()["total"] == 0
        # 授权 bot 也可取消定稿；审计记录操作人
        _set_grants(c, "list", ["助手甲"])
        c.post("/api/wb/images/%d/finalize" % iid, headers=bot("助手甲"))
        rb = c.delete("/api/wb/images/%d/finalize" % iid, headers=bot("助手甲"))
        assert rb.status_code == 200 and rb.json()["changed"] is True
        rows = _audit_rows(wb, "image.unfinalize")
        assert any(json.loads(r["detail_json"]).get("actor") == "助手甲" for r in rows)
        # 未授权 bot 取消定稿 → 403
        _set_grants(c, "none")
        assert c.delete("/api/wb/images/%d/finalize" % iid, headers=bot("助手甲")).status_code == 403
        # 批量取消定稿
        c.post("/api/wb/images/finalize-batch", json={"image_ids": [iid]})
        ru = c.post("/api/wb/images/unfinalize-batch", json={"image_ids": [iid]})
        assert ru.status_code == 200 and ru.json()["unfinalized"] == [iid] and ru.json()["skipped"] == []


def test_ac63_non_success_and_mixed_batch_finalize(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=2)
        a, b = [i["id"] for i in ctx["items"]]
        ctrl = setup_provider_server(mock_http, models=[{"id": "gpt-image-1"}], fail_models=["gpt-image-1"])
        _p, key_fail, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="失败", remote_id="gpt-image-1")
        r_sub = submit_group(c, ctx["fid"], [{"model_key": key_fail, "n": 1}], version_id=ctx["version"]["id"])
        wait_group(c, r_sub.json()["group"]["id"])
        failed = images_of_group(c, r_sub.json()["group"]["id"])[0]["id"]
        # 批量混有失败图与不存在 id：只成功图生效并提示
        r = c.post("/api/wb/images/finalize-batch", json={"image_ids": [a, failed, 999999, b]})
        assert r.status_code == 200, r.text
        j = r.json()
        assert j["finalized"] == [a, b]
        reasons = {s["image_id"]: s["reason"] for s in j["skipped"]}
        assert reasons == {failed: "image_not_success", 999999: "image_not_found"}
        # 单张失败图不能定稿
        assert c.post("/api/wb/images/%d/finalize" % failed).status_code == 409
        # 批量参数校验
        assert c.post("/api/wb/images/finalize-batch", json={"image_ids": []}).status_code == 422
        assert c.post("/api/wb/images/finalize-batch", json={"image_ids": list(range(1, 202))}).status_code == 422
        # 批量取消：跳过非成功图
        ru = c.post("/api/wb/images/unfinalize-batch", json={"image_ids": [a, failed, 999999]})
        assert ru.status_code == 200 and ru.json()["unfinalized"] == [a]
        assert {s["image_id"]: s["reason"] for s in ru.json()["skipped"]} == {failed: "image_not_success", 999999: "image_not_found"}


def test_ac64_export_zip_manifest_and_no_overwrite_single_download(wb, mock_http):
    setup_provider_server(mock_http, models=[{"id": "doubao-seedream-5-5-261028", "unit_price_cents": 12}])
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid, pid = ctx["fid"], ctx["pid"]
        _p, key, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="导出模型", remote_id="doubao-seedream-5-5-261028")
        r = submit_group(c, fid, [{"model_key": key, "n": 2}])
        gid = r.json()["group"]["id"]
        wait_group(c, gid)
        imgs = images_of_group(c, gid)
        a, b = [i["id"] for i in imgs]
        # 无定稿图 → 404
        r_none = c.get("/api/wb/folders/%d/finalized/export" % fid)
        assert r_none.status_code == 404 and r_none.json()["error"]["code"] == "no_finalized_images"
        c.post("/api/wb/images/finalize-batch", json={"image_ids": [a, b]})
        orig_a = c.get("/api/wb/images/%d/file" % a).content
        orig_b = c.get("/api/wb/images/%d/file" % b).content
        # 导出 zip
        r = c.get("/api/wb/folders/%d/finalized/export" % fid)
        assert r.status_code == 200, r.text
        assert r.headers["content-type"] == "application/zip"
        cd = r.headers.get("content-disposition", "")
        assert "attachment" in cd and "%E5%AE%9A%E7%A8%BF%E9%9B%86" in cd  # 「定稿集」URL 编码
        data = r.content
        zf = zipfile.ZipFile(io.BytesIO(data))
        names = zf.namelist()
        assert "manifest.json" in names
        image_names = [n for n in names if n.startswith("images/")]
        assert len(image_names) == 2
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["count"] == 2
        assert manifest["project"] == {"id": pid, "name": "示例项目"}
        assert manifest["folder"] == {"id": fid, "name": "文件夹甲"}
        assert manifest["exported_at"]
        # 原图字节一致
        by_iid = {img["image_id"]: img for img in manifest["images"]}
        for iid, orig in ((a, orig_a), (b, orig_b)):
            entry = by_iid[iid]
            assert entry["filename"].startswith("images/")
            assert entry["filename"].endswith(".png")
            assert zf.read(entry["filename"]) == orig
            # 清单字段齐全
            for key_name in (
                "filename", "image_id", "project", "folder", "prompt", "prompt_version",
                "prompt_owner_finalized", "model", "model_key", "provider", "api_params",
                "generated_at", "finalized_at", "finalized_by", "finalized_by_type",
                "unit_price_cents", "amount_cents", "amount_display",
            ):
                assert key_name in entry, key_name
            assert entry["prompt"].startswith("一只戴红色围巾的橘猫")
            assert entry["prompt_version"] == "v1" and entry["prompt_owner_finalized"] is True
            assert entry["model"] and entry["model_key"] == key and entry["provider"] == "OpenAI 兼容"
            assert entry["finalized_by"] == "主人" and entry["finalized_by_type"] == "owner"
            assert entry["unit_price_cents"] == 12 and entry["amount_cents"] == 24
            assert entry["amount_display"] == "¥0.24"
        # zip 内不含任何密钥/secret_name
        for n in names:
            assert TEST_API_KEY.encode() not in zf.read(n)
            assert b"PROVIDER_" not in zf.read(n)
        # 重名不覆盖：再次导出得到 -1 文件，旧文件保留
        r2 = c.get("/api/wb/folders/%d/finalized/export" % fid)
        assert r2.status_code == 200
        cd2 = r2.headers.get("content-disposition", "")
        assert cd2 != cd and "-1.zip" in cd2
        exports = list((wb.home / "exports").glob("*.zip"))
        assert len(exports) == 2 and all(p.exists() for p in exports)
        # 单张下载（字节一致、attachment 文件名）；仅主人
        rd = c.get("/api/wb/images/%d/download" % a)
        assert rd.status_code == 200 and rd.content == orig_a
        assert "attachment" in rd.headers.get("content-disposition", "")
        assert ".png" in rd.headers.get("content-disposition", "")
        rb = c.get("/api/wb/images/%d/download" % a, headers=bot("助手甲"))
        assert rb.status_code == 403 and rb.json()["error"]["code"] == "owner_only"
        rb2 = c.get("/api/wb/folders/%d/finalized/export" % fid, headers=bot("助手甲"))
        assert rb2.status_code == 403 and rb2.json()["error"]["code"] == "owner_only"
        # 导出/下载不改流水
        assert c.get("/api/wb/usage/ledger").json()["total"] == 1
        # 文件夹不存在 → 404
        assert c.get("/api/wb/folders/9999/finalized/export").status_code == 404


def test_ac65_finalize_grants_matrix(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=3)
        ids = [i["id"] for i in ctx["items"]]
        # 默认 none：bot 一律 403，状态不变
        r0 = c.post("/api/wb/images/%d/finalize" % ids[0], headers=bot("助手甲"))
        assert r0.status_code == 403 and r0.json()["error"]["code"] == "finalize_not_authorized"
        assert "本机设置" in r0.json()["error"]["message"]
        assert c.get("/api/wb/images/%d" % ids[0]).json()["image"]["finalized"] is None
        # list：仅名单内可定稿
        _set_grants(c, "list", ["助手甲"])
        assert c.post("/api/wb/images/%d/finalize" % ids[0], headers=bot("助手乙")).status_code == 403
        assert c.post("/api/wb/images/%d/finalize" % ids[0], headers=bot("助手甲")).status_code == 200
        # all：全部 bot
        _set_grants(c, "all")
        r_all = c.post("/api/wb/images/%d/finalize" % ids[1], headers=bot("任意bot"))
        assert r_all.status_code == 200 and r_all.json()["finalized"]["by"] == "任意bot"
        # 撤销后立即生效且已定稿保持
        _set_grants(c, "list", ["助手甲"])
        r_revoked = c.post("/api/wb/images/%d/finalize" % ids[2], headers=bot("任意bot"))
        assert r_revoked.status_code == 403
        _set_grants(c, "list", [])
        r_revoked2 = c.post("/api/wb/images/%d/finalize" % ids[2], headers=bot("助手甲"))
        assert r_revoked2.status_code == 403
        assert c.get("/api/wb/images/%d" % ids[0]).json()["image"]["finalized"]["by"] == "助手甲"
        assert c.get("/api/wb/images/%d" % ids[1]).json()["image"]["finalized"]["by"] == "任意bot"
        # 授权仅主人可改；不扩展其他操作
        assert c.put("/api/wb/settings/finalize-grants", json={"mode": "all"}, headers=bot("助手甲")).status_code == 403
        _set_grants(c, "list", ["助手甲"])
        for method, path, body in (
            ("POST", "/api/wb/images/%d/annotations" % ids[2], {"shape": "rect", "geometry": {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}, "text": "x"}),
            ("GET", "/api/wb/images/%d/download" % ids[2], None),
            ("GET", "/api/wb/folders/%d/finalized/export" % ctx["fid"], None),
            ("POST", "/api/wb/folders/%d/finalize" % ctx["fid"], {"draft_id": 1}),
            ("PATCH", "/api/wb/drafts/1", {"positive": "x"}),
            ("GET", "/api/wb/settings", None),
        ):
            rr = c.request(method, path, json=body, headers=bot("助手甲"))
            assert rr.status_code == 403, (method, path, rr.text)
            assert rr.json()["error"]["code"] == "owner_only", (method, path, rr.text)
        # 授权 bot 不能自助授权/读取设置
        assert c.get("/api/wb/settings", headers=bot("助手甲")).status_code == 403
        # 批量定稿未授权 bot → 403
        assert c.post("/api/wb/images/finalize-batch", json={"image_ids": [ids[2]]}, headers=bot("助手甲")).status_code == 200
        _set_grants(c, "none")
        assert c.post("/api/wb/images/finalize-batch", json={"image_ids": [ids[2]]}, headers=bot("助手甲")).status_code == 403


def test_ac66_zero_side_effects_marks_finalize_export(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=2)
        fid = ctx["fid"]
        a, b = [i["id"] for i in ctx["items"]]
        orig_bytes = {iid: c.get("/api/wb/images/%d/file" % iid).content for iid in (a, b)}
        before = {
            "ledger": c.get("/api/wb/usage/ledger").json(),
            "gens": c.get("/api/wb/generations").json()["total"],
            "batch": {k: v for k, v in c.get("/api/wb/generations/%d" % ctx["image"]["generation_id"]).json()["generation"].items() if k not in ("items",)},
        }
        c.put("/api/wb/images/%d/good" % a, json={"good": True, "note": "n"})
        c.post("/api/wb/images/%d/finalize" % a)
        c.post("/api/wb/images/finalize-batch", json={"image_ids": [b]})
        c.get("/api/wb/folders/%d/finalized/export" % fid)
        c.get("/api/wb/images/%d/download" % a)
        c.delete("/api/wb/images/%d/finalize" % a)
        after = {
            "ledger": c.get("/api/wb/usage/ledger").json(),
            "gens": c.get("/api/wb/generations").json()["total"],
            "batch": {k: v for k, v in c.get("/api/wb/generations/%d" % ctx["image"]["generation_id"]).json()["generation"].items() if k not in ("items",)},
        }
        assert after == before
        for iid, data in orig_bytes.items():
            assert c.get("/api/wb/images/%d/file" % iid).content == data


def test_review_state_machine_full(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=2)
        fid = ctx["fid"]
        a, b = [i["id"] for i in ctx["items"]]
        # 初始队列空
        pend = c.get("/api/wb/review/pending").json()
        assert pend["total"] == 0 and pend["groups"] == []
        # 主人调 F2/F3 → 403 bot_identity_required
        assert c.post("/api/wb/images/%d/review/request" % a, json={"note": "x"}).json()["error"]["code"] == "bot_identity_required"
        assert c.post("/api/wb/images/%d/review/withdraw" % a).json()["error"]["code"] == "bot_identity_required"
        # bot 请主人看（说明 ≤200）
        r_long = c.post("/api/wb/images/%d/review/request" % a, json={"note": "x" * 201}, headers=bot("助手甲"))
        assert r_long.status_code == 422 and r_long.json()["error"]["code"] == "note_too_long"
        r = c.post("/api/wb/images/%d/review/request" % a, json={"note": "请主人看看这张"}, headers=bot("助手甲"))
        assert r.status_code == 200, r.text
        rv = r.json()["review"]
        assert rv["state"] == "pending_owner" and rv["note"] == "请主人看看这张"
        assert rv["requested_by"] == "助手甲" and rv["requested_at"]
        # 幂等：再次请求更新说明，保留 requested_by
        r_idem = c.post("/api/wb/images/%d/review/request" % a, json={"note": "再补充一句"}, headers=bot("助手甲"))
        assert r_idem.status_code == 200 and r_idem.json()["review"]["state"] == "pending_owner"
        assert r_idem.json()["review"]["note"] == "再补充一句" and r_idem.json()["review"]["requested_by"] == "助手甲"
        # 队列角标与分组
        pend = c.get("/api/wb/review/pending").json()
        assert pend["total"] == 1 and pend["filtered_total"] == 1
        g0 = pend["groups"][0]
        assert g0["project"]["name"] == "示例项目" and g0["folders"][0]["folder"]["name"] == "文件夹甲"
        assert [i["id"] for i in g0["folders"][0]["images"]] == [a]
        # 按 folder/project 过滤
        assert c.get("/api/wb/review/pending?folder_id=%d" % fid).json()["filtered_total"] == 1
        assert c.get("/api/wb/review/pending?folder_id=9999").json()["filtered_total"] == 0
        assert c.get("/api/wb/review/pending?folder_id=9999").json()["total"] == 1
        # 其他 bot 撤销 → 403 not_review_requester；本人撤销 → none
        r_other = c.post("/api/wb/images/%d/review/withdraw" % a, headers=bot("助手乙"))
        assert r_other.status_code == 403 and r_other.json()["error"]["code"] == "not_review_requester"
        r_wd = c.post("/api/wb/images/%d/review/withdraw" % a, headers=bot("助手甲"))
        assert r_wd.status_code == 200 and r_wd.json()["review"]["state"] == "none"
        assert c.get("/api/wb/review/pending").json()["total"] == 0
        # 非待看撤销 → 409 review_not_pending
        r_wd2 = c.post("/api/wb/images/%d/review/withdraw" % a, headers=bot("助手甲"))
        assert r_wd2.status_code == 409 and r_wd2.json()["error"]["code"] == "review_not_pending"
        # returned 可由任意 bot 重开 → pending_owner（清退回意见）
        c.post("/api/wb/images/%d/review/request" % a, json={"note": "请看看"}, headers=bot("助手甲"))
        r_ret = c.post("/api/wb/images/%d/review/return" % a, json={"note": "光影不对"})
        assert r_ret.status_code == 200
        assert r_ret.json()["review"]["state"] == "returned" and r_ret.json()["review"]["return_note"] == "光影不对"
        assert r_ret.json()["review"]["decided_by"] == "主人"
        # 仅主人可已看/退回
        assert c.post("/api/wb/images/%d/review/seen" % a, headers=bot("助手乙")).json()["error"]["code"] == "owner_only"
        assert c.post("/api/wb/images/%d/review/return" % a, json={"note": "x"}, headers=bot("助手乙")).json()["error"]["code"] == "owner_only"
        r_reopen = c.post("/api/wb/images/%d/review/request" % a, json={"note": "改好了请再看"}, headers=bot("助手乙"))
        assert r_reopen.status_code == 200
        assert r_reopen.json()["review"]["state"] == "pending_owner"
        assert r_reopen.json()["review"]["return_note"] == ""
        assert r_reopen.json()["review"]["requested_by"] == "助手乙"
        # 主人已看 → seen；seen 幂等；none 已看 → 409
        r_seen = c.post("/api/wb/images/%d/review/seen" % a)
        assert r_seen.status_code == 200 and r_seen.json()["review"]["state"] == "seen"
        assert r_seen.json()["review"]["decided_by"] == "主人"
        assert c.post("/api/wb/images/%d/review/seen" % a).json()["review"]["state"] == "seen"
        # seen 不可被 bot 重开
        r_reopen_seen = c.post("/api/wb/images/%d/review/request" % a, headers=bot("助手乙"))
        assert r_reopen_seen.status_code == 409 and r_reopen_seen.json()["error"]["code"] == "review_seen_cannot_reopen"
        assert c.post("/api/wb/images/%d/review/seen" % b).json()["error"]["code"] == "review_not_pending"
        assert c.post("/api/wb/images/%d/review/return" % b, json={"note": "x"}).json()["error"]["code"] == "review_not_pending"
        # 主人对 pending_owner 图做 不错/批注/定稿 → 自动转 seen
        c.post("/api/wb/images/%d/review/request" % b, headers=bot("助手乙"))
        assert c.post("/api/wb/images/%d/review/seen" % b).json()["review"]["state"] == "seen"
        # 用新图测试 不错→seen、批注→seen、定稿→seen
        ctx2 = quick_generated_image(c, mock_http, project_name="P2", folder_name="F2", n=3)
        x, y, z = [i["id"] for i in ctx2["items"]]
        for iid in (x, y, z):
            c.post("/api/wb/images/%d/review/request" % iid, headers=bot("助手甲"))
        assert c.put("/api/wb/images/%d/good" % x, json={"good": True}).json()["review"]["state"] == "seen"
        assert create_annotation(c, y, "批注") and c.get("/api/wb/images/%d" % y).json()["image"]["review"]["state"] == "seen"
        assert c.post("/api/wb/images/%d/finalize" % z).json()["review"]["state"] == "seen"
        # 授权 bot 定稿 pending_owner 图 → review_state 不变（AC-65/80）
        ctx3 = quick_generated_image(c, mock_http, project_name="P3", folder_name="F3")
        w = ctx3["image"]["id"]
        c.post("/api/wb/images/%d/review/request" % w, headers=bot("助手甲"))
        _set_grants(c, "list", ["助手甲"])
        rf = c.post("/api/wb/images/%d/finalize" % w, headers=bot("助手甲"))
        assert rf.status_code == 200
        assert rf.json()["finalized"]["by"] == "助手甲"
        assert rf.json()["review"]["state"] == "pending_owner"  # 仍留队待主人确认已看
        pend = c.get("/api/wb/review/pending").json()
        assert any(
            im["id"] == w and im["finalized"]["by"] == "助手甲"
            for gr in pend["groups"]
            for fo in gr["folders"]
            for im in fo["images"]
        )
        # bot 可读已看/已退回与意见
        assert c.get("/api/wb/images/%d" % a, headers=bot("助手乙")).json()["image"]["review"]["state"] == "seen"
    # 重启保留待看队列
    with wb.client() as c2:
        pend2 = c2.get("/api/wb/review/pending").json()
        assert any(
            im["id"] == w
            for gr in pend2["groups"]
            for fo in gr["folders"]
            for im in fo["images"]
        )
        assert c2.get("/api/wb/images/%d" % w).json()["image"]["review"]["state"] == "pending_owner"


def test_pending_review_unfiled_and_filter(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        fid, iid = ctx["fid"], ctx["image"]["id"]
        c.post("/api/wb/images/%d/review/request" % iid, json={"note": "请看"}, headers=bot("助手甲"))
        assert c.get("/api/wb/review/pending").json()["total"] == 1
        # 删除文件夹 → 图片未归类，但仍在待主人看队列（未归类组最后）
        c.delete("/api/wb/folders/%d" % fid)
        pend = c.get("/api/wb/review/pending").json()
        assert pend["total"] == 1 and pend["filtered_total"] == 1
        g0 = pend["groups"][0]
        assert g0["project"] == {"id": None, "name": "未归类"}
        assert g0["folders"][0]["folder"] is None
        assert [im["id"] for im in g0["folders"][0]["images"]] == [iid]
        assert g0["folders"][0]["images"][0]["folder"] is None
        assert g0["folders"][0]["images"][0]["direct_url"] == "/i/%d" % iid
        # 按已删文件夹筛选 → filtered 0，total 仍 1
        filtered = c.get("/api/wb/review/pending?folder_id=%d" % fid).json()
        assert filtered["total"] == 1 and filtered["filtered_total"] == 0 and filtered["groups"] == []


def test_f14_owner_single_finalize_already_finalized_pending_marks_seen(wb, mock_http):
    """F14：单张 finalize 对已定稿且 pending_owner 的图与批量路径一致——主人调用转 seen（changed:false）。"""
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid = ctx["image"]["id"]
        c.put("/api/wb/settings/finalize-grants", json={"mode": "list", "bots": ["助手甲"]})
        c.post("/api/wb/images/%d/review/request" % iid, json={"note": "请定稿"}, headers=bot("助手甲"))
        bf = c.post("/api/wb/images/%d/finalize" % iid, headers=bot("助手甲"))
        assert bf.status_code == 200 and bf.json()["finalized"]["by"] == "助手甲"
        assert bf.json()["review"]["state"] == "pending_owner"  # bot 定稿不视同已看
        of = c.post("/api/wb/images/%d/finalize" % iid)
        assert of.status_code == 200 and of.json()["changed"] is False
        assert of.json()["review"]["state"] == "seen" and of.json()["review"]["decided_by"] == "主人"
        assert c.get("/api/wb/images/%d" % iid).json()["image"]["review"]["state"] == "seen"
