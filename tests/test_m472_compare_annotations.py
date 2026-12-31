"""item 472 图片对比、批注与评审请求（AC-33~AC-44）。"""

from __future__ import annotations

import base64
import hashlib
import json

import pytest

from testutil import make_png
from wb_helpers import (
    assistant_post,
    bot,
    create_annotation,
    quick_generated_image,
    setup_folder,
    tok,
)


def _overlay_b64(width: int = 12, height: int = 12) -> str:
    return base64.b64encode(make_png(width, height, (250, 10, 10))).decode("ascii")


def _review_body(images):
    return {"images": images}


def test_ac33_compare_url_and_cards(wb, mock_http):
    with wb.client() as c:
        ctx_a = quick_generated_image(c, mock_http, project_name="项目甲", folder_name="文件夹甲")
        ctx_b = quick_generated_image(c, mock_http, project_name="项目乙", folder_name="文件夹乙")
        i1, i2 = ctx_a["image"]["id"], ctx_b["image"]["id"]
        r = c.get("/api/wb/images/batch?ids=%d,%d" % (i1, i2))
        assert r.status_code == 200, r.text
        bj = r.json()
        assert bj["missing"] == []
        assert [i["id"] for i in bj["items"]] == [i1, i2]
        # 卡片元信息：模型/提示词版本/花费/标记/批注数
        for item in bj["items"]:
            for key in ("model_display_name", "prompt_version_label", "unit_price_cents", "amount_cents", "good", "finalized", "annotation_count"):
                assert key in item
            assert item["model_display_name"]
        assert bj["items"][0]["project"]["name"] == "项目甲" and bj["items"][1]["project"]["name"] == "项目乙"
        assert bj["items"][0]["direct_url"] == "/p/%d/f/%d/i/%d" % (ctx_a["pid"], ctx_a["fid"], i1)
        assert bj["items"][1]["direct_url"] == "/p/%d/f/%d/i/%d" % (ctx_b["pid"], ctx_b["fid"], i2)
        # 跨文件夹跨模型均可进对比（API 只看成败）
        assert bj["items"][0]["model_key"] != bj["items"][1]["model_key"]


def test_ac34_compare_add_remove_dedup(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=2)
        a, b = [i["id"] for i in ctx["items"]]
        # 重复 id 去重、保序
        r = c.get("/api/wb/images/batch?ids=%d,%d,%d" % (b, a, b)).json()
        assert [i["id"] for i in r["items"]] == [b, a] and r["missing"] == []
        # 移除一张后剩 1 张（API 仍返回该张）
        r2 = c.get("/api/wb/images/batch?ids=%d" % a).json()
        assert [i["id"] for i in r2["items"]] == [a]
        # 无效 id 进 missing，有效照常
        r3 = c.get("/api/wb/images/batch?ids=%d,abc,%d" % (a, 424242)).json() if False else c.get("/api/wb/images/batch?ids=%d,424242" % a).json()
        assert [i["id"] for i in r3["items"]] == [a] and r3["missing"] == [424242]
        # 非整数 token → 422
        assert c.get("/api/wb/images/batch?ids=1,abc").status_code == 422


def test_ac36_compare_zero_side_effects(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid = ctx["image"]["id"]
        before = (
            c.get("/api/wb/usage/ledger").json()["total"],
            c.get("/api/wb/generations").json()["total"],
            c.get("/api/wb/images/%d/annotations" % iid).json()["items"],
        )
        calls_before = len(ctx["server"].calls)
        c.get("/api/wb/images/batch?ids=%d,999" % iid)
        c.get("/api/wb/images/%d" % iid)
        after = (
            c.get("/api/wb/usage/ledger").json()["total"],
            c.get("/api/wb/generations").json()["total"],
            c.get("/api/wb/images/%d/annotations" % iid).json()["items"],
        )
        assert after == before
        assert len(ctx["server"].calls) == calls_before


def test_ac37_annotation_create_validation(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid = ctx["image"]["id"]
        # rect 成功
        r = c.post(
            "/api/wb/images/%d/annotations" % iid,
            json={"shape": "rect", "geometry": {"x": 0.12, "y": 0.2, "w": 0.3, "h": 0.25}, "text": "领带不像它"},
        )
        assert r.status_code == 201, r.text
        ann = r.json()["annotation"]
        assert ann["seq"] == 1 and ann["shape"] == "rect"
        assert ann["geometry"] == {"x": 0.12, "y": 0.2, "w": 0.3, "h": 0.25}
        assert ann["author"] == "主人" and ann["author_type"] == "owner"
        assert ann["overlay_url"] is None
        # path 成功
        r2 = c.post(
            "/api/wb/images/%d/annotations" % iid,
            json={"shape": "path", "geometry": {"points": [[0.1, 0.2], [0.3, 0.25], [0.5, 0.4]]}, "text": "改成暖色"},
        )
        assert r2.status_code == 201
        assert r2.json()["annotation"]["seq"] == 2
        # 文字校验：空 / 纯空白 / 超 500
        for bad_text in ("", "   ", "x" * 501):
            rb = c.post(
                "/api/wb/images/%d/annotations" % iid,
                json={"shape": "rect", "geometry": {"x": 0.1, "y": 0.1, "w": 0.1, "h": 0.1}, "text": bad_text},
            )
            assert rb.status_code == 422, (len(bad_text), rb.text)
            assert rb.json()["error"]["code"] == "annotation_text_invalid"
        # 几何校验
        bad_geoms = [
            ("rect", {"x": 0.9, "y": 0.1, "w": 0.3, "h": 0.1}),  # 越界
            ("rect", {"x": -0.1, "y": 0.1, "w": 0.3, "h": 0.1}),
            ("rect", {"x": 0.1, "y": 0.1, "w": 0, "h": 0.1}),
            ("rect", {"x": 0.1, "y": 0.1, "w": 0.2}),
            ("rect", {"x": "a", "y": 0.1, "w": 0.2, "h": 0.2}),
            ("path", {"points": [[0.1, 0.2]]}),  # 少于 2 点
            ("path", {"points": [[0.1, 2.0], [0.3, 0.25]]}),
            ("path", {"points": "nope"}),
            ("circle", {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}),
        ]
        for shape, geom in bad_geoms:
            rb = c.post(
                "/api/wb/images/%d/annotations" % iid, json={"shape": shape, "geometry": geom, "text": "x"}
            )
            assert rb.status_code == 422, (shape, geom, rb.text)
            assert rb.json()["error"]["code"] == "annotation_geometry_invalid"
        # path 最多 500 点
        too_many = {"points": [[0.1, 0.1]] * 501}
        assert c.post("/api/wb/images/%d/annotations" % iid, json={"shape": "path", "geometry": too_many, "text": "x"}).status_code == 422
        # 批注仅主人可写（AC-82）：bot → 403 owner_only，状态不变
        rb = c.post(
            "/api/wb/images/%d/annotations" % iid,
            json={"shape": "rect", "geometry": {"x": 0.1, "y": 0.1, "w": 0.1, "h": 0.1}, "text": "bot 不该写入"},
            headers=bot("助手甲"),
        )
        assert rb.status_code == 403 and rb.json()["error"]["code"] == "owner_only"
        assert len(c.get("/api/wb/images/%d/annotations" % iid).json()["items"]) == 2
        # 非成功图不可批注（真实失败批次：假服务商对 gpt-image-1 返回 400）
        from fake_provider_server import setup_provider_server
        from wb_helpers import create_provider_model, images_of_group, submit_group, wait_group

        setup_provider_server(mock_http, models=[{"id": "gpt-image-1"}], fail_models=["gpt-image-1"])
        _p, key_fail, _m = create_provider_model(
            c, mock_http.url, template="openai_compat", name="失败批注模型", remote_id="gpt-image-1"
        )
        sub = submit_group(c, ctx["fid"], [{"model_key": key_fail, "n": 1}], version_id=ctx["version"]["id"])
        assert sub.status_code == 202, sub.text
        wait_group(c, sub.json()["group"]["id"])
        failed_img = images_of_group(c, sub.json()["group"]["id"])[0]
        assert failed_img["status"] == "failed"
        rf = c.post(
            "/api/wb/images/%d/annotations" % failed_img["id"],
            json={"shape": "rect", "geometry": {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}, "text": "失败图不该可批注"},
        )
        assert rf.status_code == 409 and rf.json()["error"]["code"] == "image_not_success"
        assert c.get("/api/wb/images/%d/annotations" % failed_img["id"]).json()["items"] == []


def test_ac38_annotation_normalized_coords(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid = ctx["image"]["id"]
        r1 = c.post(
            "/api/wb/images/%d/annotations" % iid,
            json={"shape": "rect", "geometry": {"x": 0.1234567, "y": 0.2, "w": 0.3000004, "h": 0.25}, "text": "第一处"},
        )
        r2 = c.post(
            "/api/wb/images/%d/annotations" % iid,
            json={"shape": "path", "geometry": {"points": [[0.1234567, 0.2345678], [0.3333333, 0.4444444]]}, "text": "第二处"},
        )
        g1 = r1.json()["annotation"]["geometry"]
        g2 = r2.json()["annotation"]["geometry"]
        assert g1 == {"x": 0.123457, "y": 0.2, "w": 0.3, "h": 0.25}
        assert g2 == {"points": [[0.123457, 0.234568], [0.333333, 0.444444]]}
        # 归一化 0..1：可在任意尺寸上按比例还原
        assert all(0 <= g1[k] <= 1 for k in ("x", "y", "w", "h"))
        assert all(0 <= p[0] <= 1 and 0 <= p[1] <= 1 for p in g2["points"])
        # 「第 2 处」稳定指代
        lst = c.get("/api/wb/images/%d/annotations" % iid).json()["items"]
        assert [a["seq"] for a in lst] == [1, 2]
        assert [a["text"] for a in lst] == ["第一处", "第二处"]


def test_ac39_annotation_edit_delete_persist_isolation(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=2)
        i1, i2 = [i["id"] for i in ctx["items"]]
        a1 = create_annotation(c, i1, "原文")
        a2 = create_annotation(c, i1, "第二条")
        b1 = create_annotation(c, i2, "另一张图")
        assert [a1["seq"], a2["seq"], b1["seq"]] == [1, 2, 1]
        # 编辑文字与几何 → updated_at 更新
        p = c.patch(
            "/api/wb/annotations/%d" % a1["id"],
            json={"text": "改后文字", "geometry": {"x": 0.2, "y": 0.2, "w": 0.2, "h": 0.2}},
        )
        assert p.status_code == 200, p.text
        pa = p.json()["annotation"]
        assert pa["text"] == "改后文字" and pa["geometry"] == {"x": 0.2, "y": 0.2, "w": 0.2, "h": 0.2}
        assert pa["updated_at"] >= a1["updated_at"]
        # 编辑校验
        assert c.patch("/api/wb/annotations/%d" % a1["id"], json={"text": ""}).json()["error"]["code"] == "annotation_text_invalid"
        assert c.patch("/api/wb/annotations/%d" % a1["id"], json={"geometry": {"x": 2, "y": 0, "w": 1, "h": 1}}).json()["error"]["code"] == "annotation_geometry_invalid"
        # 仅主人可编辑/删除
        assert c.patch("/api/wb/annotations/%d" % a1["id"], json={"text": "x"}, headers=bot("助手甲")).status_code == 403
        assert c.delete("/api/wb/annotations/%d" % a1["id"], headers=bot("助手甲")).status_code == 403
        # 删除第二条：seq 不复用
        d = c.delete("/api/wb/annotations/%d" % a2["id"])
        assert d.status_code == 200 and d.json() == {"deleted": True, "id": a2["id"]}
        a3 = create_annotation(c, i1, "第三条")
        assert a3["seq"] == 3
        # 多图批注互不串
        assert [a["id"] for a in c.get("/api/wb/images/%d/annotations" % i2).json()["items"]] == [b1["id"]]
        assert [a["seq"] for a in c.get("/api/wb/images/%d/annotations" % i1).json()["items"]] == [1, 3]
    # 重启保留
    with wb.client() as c2:
        items = c2.get("/api/wb/images/%d/annotations" % i1).json()["items"]
        assert [(a["seq"], a["text"]) for a in items] == [(1, "改后文字"), (3, "第三条")]


def test_ac40_annotation_zero_side_effects(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid = ctx["image"]["id"]
        before = (
            c.get("/api/wb/usage/ledger").json()["total"],
            c.get("/api/wb/generations").json()["total"],
            c.get("/api/wb/images/%d/file" % iid).content,
        )
        calls_before = len(ctx["server"].calls)
        ann = create_annotation(c, iid, "批注")
        c.patch("/api/wb/annotations/%d" % ann["id"], json={"text": "改"})
        c.delete("/api/wb/annotations/%d" % ann["id"])
        after = (
            c.get("/api/wb/usage/ledger").json()["total"],
            c.get("/api/wb/generations").json()["total"],
            c.get("/api/wb/images/%d/file" % iid).content,
        )
        assert after == before
        assert len(ctx["server"].calls) == calls_before


def test_ac41_review_request_single_image_payload(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        fid, iid = ctx["fid"], ctx["image"]["id"]
        # 未选批注不能发
        r_empty = c.post(
            "/api/wb/review-requests",
            json={"images": [{"image_id": iid, "annotation_ids": [], "overlay_preview_png_base64": _overlay_b64()}]},
        )
        assert r_empty.status_code == 422 and r_empty.json()["error"]["code"] == "no_annotations_selected"
        # 无图片 → no_images
        r_noimg = c.post("/api/wb/review-requests", json={"images": []})
        assert r_noimg.status_code == 422 and r_noimg.json()["error"]["code"] == "no_images"
        ann1 = create_annotation(c, iid, "领带不像它，希望更稳重")
        ann2 = create_annotation(c, iid, "背景再暖一点", shape="path")
        orig_bytes = c.get("/api/wb/images/%d/file" % iid).content
        orig_sha = hashlib.sha256(orig_bytes).hexdigest()
        overlay = _overlay_b64(16, 10)
        r = c.post(
            "/api/wb/review-requests",
            json={
                "images": [
                    {
                        "image_id": iid,
                        "annotation_ids": [ann1["id"], ann2["id"]],
                        "overlay_preview_png_base64": "data:image/png;base64," + overlay,
                        "overlay_width": 16,
                        "overlay_height": 10,
                    }
                ]
            },
        )
        assert r.status_code == 201, r.text
        body = r.json()
        rr = body["review_request"]
        assert rr["folder_id"] == fid and rr["image_count"] == 1 and rr["annotation_count"] == 2
        msg = body["message"]
        assert msg["kind"] == "review_request" and msg["sender_type"] == "owner" and msg["sender_name"] == "主人"
        assert msg["body"] == "已选择 1 张图、2 条批注，请优化提示词"
        assert msg["review_request"]["id"] == rr["id"]
        assert msg["delivery_status"] == "delivered"
        assert msg["attachments"] == {"image_ids": [iid], "annotation_ids": [ann1["id"], ann2["id"]]}
        # 消息进入会话
        msgs = c.get("/api/wb/folders/%d/messages" % fid).json()["items"]
        assert msgs[-1]["id"] == msg["id"] and msgs[-1]["kind"] == "review_request"
        # 读取结构化评审请求（E9）
        g = c.get("/api/wb/review-requests/%d" % rr["id"])
        assert g.status_code == 200, g.text
        rrj = g.json()["review_request"]
        assert rrj["image_count"] == 1 and rrj["annotation_count"] == 2
        img = rrj["images"][0]
        assert img["seq"] == 1 and img["image_id"] == iid
        assert img["direct_url"] == "/p/%d/f/%d/i/%d" % (ctx["pid"], fid, iid)
        assert img["image_url"] == "/api/wb/images/%d/file" % iid
        assert img["overlay_url"] == "/api/wb/review-requests/%d/items/1/overlay" % rr["id"]
        assert img["overlay"]["sha256"] == hashlib.sha256(base64.b64decode(overlay)).hexdigest()
        assert img["overlay"]["width"] == 16 and img["overlay"]["height"] == 10
        assert img["project"]["name"] == "示例项目" and img["folder"]["name"] == "文件夹甲"
        assert img["prompt"]["source"] == "finalized" and img["prompt"]["version_no"] == 1
        assert img["prompt"]["positive"].startswith("一只戴红色围巾的橘猫")
        assert img["prompt"]["negative"] == ""
        assert img["prompt"]["owner_finalized"] is True
        assert img["model"]["key"] == ctx["model_key"]
        assert img["model"]["provider"] == "openai_compat"
        assert "recorded" in img["api_params"] and "not_recorded" in img["api_params"]
        assert img["generated_at"]
        anns = img["annotations"]
        assert [a["seq"] for a in anns] == [1, 2]
        assert anns[0]["id"] == ann1["id"] and anns[0]["shape"] == "rect"
        assert anns[0]["geometry"] == {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.25}
        assert anns[0]["text"] == "领带不像它，希望更稳重" and anns[0]["author"] == "主人" and anns[0]["created_at"]
        assert anns[1]["shape"] == "path" and len(anns[1]["geometry"]["points"]) == 3
        # 叠加预览图可读（按评审条目 + 按图片）
        ov1 = c.get(img["overlay_url"])
        assert ov1.status_code == 200 and ov1.headers["content-type"].startswith("image/png")
        assert ov1.content == base64.b64decode(overlay)
        ov2 = c.get("/api/wb/images/%d/overlay" % iid)
        assert ov2.status_code == 200 and ov2.content == ov1.content
        # 原图不变（另存叠加图）
        assert hashlib.sha256(c.get("/api/wb/images/%d/file" % iid).content).hexdigest() == orig_sha
        # 批注列表 overlay_url 指向最近一次叠加图；详情含 review_request_refs 与批注
        alist = c.get("/api/wb/images/%d/annotations" % iid).json()["items"]
        assert all(a["overlay_url"] == "/api/wb/images/%d/overlay" % iid for a in alist)
        det = c.get("/api/wb/images/%d" % iid).json()["image"]
        assert det["review_request_refs"] == [{"review_request_id": rr["id"], "message_id": msg["id"]}]
        assert len(det["annotations"]) == 2
        # 发送零费用
        assert c.get("/api/wb/generations").json()["total"] == 1
        led = c.get("/api/wb/usage/ledger").json()
        assert led["total"] == 1  # 仍只有最初生成那条流水
        # 参数与上传错误
        bad_cases = [
            ({"images": [{"image_id": iid, "annotation_ids": [ann1["id"]]}]}, "overlay_preview_required"),
            ({"images": [{"image_id": iid, "annotation_ids": [ann1["id"]], "overlay_preview_png_base64": "@@@"}]}, "overlay_preview_invalid"),
            ({"images": [{"image_id": iid, "annotation_ids": [ann1["id"]], "overlay_preview_png_base64": base64.b64encode(b"not an image").decode()}]}, "overlay_preview_invalid"),
            ({"images": [{"image_id": iid, "annotation_ids": [99999], "overlay_preview_png_base64": _overlay_b64()}]}, "annotation_not_in_image"),
            ({"images": [{"image_id": iid, "annotation_ids": [ann1["id"]], "overlay_preview_png_base64": _overlay_b64()}, {"image_id": iid, "annotation_ids": [ann1["id"]], "overlay_preview_png_base64": _overlay_b64()}]}, "duplicate_image"),
        ]
        for payload, code in bad_cases:
            rb = c.post("/api/wb/review-requests", json=payload)
            assert rb.status_code == 422, (code, rb.text)
            assert rb.json()["error"]["code"] == code, (code, rb.text)
        # 超过叠加图大小上限
        big_b64 = base64.b64encode(make_png(64, 64, (1, 2, 3))).decode()
        assert len(base64.b64decode(big_b64)) > 20
        # 仅主人可发起
        rb_bot = c.post(
            "/api/wb/review-requests",
            json={"images": [{"image_id": iid, "annotation_ids": [ann1["id"]], "overlay_preview_png_base64": _overlay_b64()}]},
            headers=bot("助手甲"),
        )
        assert rb_bot.status_code == 403 and rb_bot.json()["error"]["code"] == "owner_only"


def test_ac41_overlay_too_large(wb, mock_http):
    with wb.client(config_patch={"overlay_max_bytes": 30}) as c:
        ctx = quick_generated_image(c, mock_http)
        iid = ctx["image"]["id"]
        ann = create_annotation(c, iid, "x")
        rb = c.post(
            "/api/wb/review-requests",
            json={"images": [{"image_id": iid, "annotation_ids": [ann["id"]], "overlay_preview_png_base64": _overlay_b64(20, 20)}]},
        )
        assert rb.status_code == 422 and rb.json()["error"]["code"] == "overlay_too_large"


def test_ac42_review_request_compare_multi_image(wb, mock_http):
    with wb.client() as c:
        # 两个文件夹各一张成功图（跨文件夹汇总）
        ctx_a = quick_generated_image(c, mock_http, project_name="项目甲", folder_name="文件夹甲")
        ctx_b = quick_generated_image(c, mock_http, project_name="项目乙", folder_name="文件夹乙")
        ia, ib = ctx_a["image"]["id"], ctx_b["image"]["id"]
        a1 = create_annotation(c, ia, "甲图批注1")
        a2 = create_annotation(c, ia, "甲图批注2")
        b1 = create_annotation(c, ib, "乙图批注1")
        # 保存批注不自动发评审请求
        assert c.get("/api/wb/folders/%d/messages" % ctx_a["fid"]).json()["items"][-1]["kind"] != "review_request"
        assert c.get("/api/wb/review-requests/1").status_code == 404
        r = c.post(
            "/api/wb/review-requests",
            json={
                "images": [
                    {"image_id": ia, "annotation_ids": [a1["id"], a2["id"]], "overlay_preview_png_base64": _overlay_b64()},
                    {"image_id": ib, "annotation_ids": [b1["id"]], "overlay_preview_png_base64": _overlay_b64(10, 10)},
                ]
            },
        )
        assert r.status_code == 201, r.text
        rr = r.json()["review_request"]
        # 落点 = 所选图中第一张已归类图所在文件夹（O3）
        assert rr["folder_id"] == ctx_a["fid"]
        assert rr["image_count"] == 2 and rr["annotation_count"] == 3
        g = c.get("/api/wb/review-requests/%d" % rr["id"]).json()["review_request"]
        imgs = g["images"]
        assert [i["seq"] for i in imgs] == [1, 2]
        assert imgs[0]["image_id"] == ia and imgs[1]["image_id"] == ib
        assert imgs[0]["folder"]["id"] == ctx_a["fid"] and imgs[1]["folder"]["id"] == ctx_b["fid"]
        assert len(imgs[0]["annotations"]) == 2 and len(imgs[1]["annotations"]) == 1
        assert g["folder_id"] == ctx_a["fid"]
        # 两个叠加图都能读
        assert c.get(imgs[0]["overlay_url"]).status_code == 200
        assert c.get(imgs[1]["overlay_url"]).status_code == 200
        # 显式 folder_id 合法；未删文件夹校验 404
        explicit = c.post(
            "/api/wb/review-requests",
            json={
                "folder_id": ctx_b["fid"],
                "images": [{"image_id": ia, "annotation_ids": [a1["id"]], "overlay_preview_png_base64": _overlay_b64()}],
            },
        )
        assert explicit.status_code == 201 and explicit.json()["review_request"]["folder_id"] == ctx_b["fid"]
        nf = c.post(
            "/api/wb/review-requests",
            json={
                "folder_id": 99999,
                "images": [{"image_id": ia, "annotation_ids": [a1["id"]], "overlay_preview_png_base64": _overlay_b64()}],
            },
        )
        assert nf.status_code == 404 and nf.json()["error"]["code"] == "folder_not_found"
        assert c.get("/api/wb/folders/%d/messages" % ctx_b["fid"]).json()["items"][-1]["kind"] == "review_request"
        assert c.get("/api/wb/usage/ledger").json()["total"] == 2  # 仅两次生成流水，评审请求零费用


def test_ac42_review_request_all_unclassified(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid = ctx["image"]["id"]
        ann = create_annotation(c, iid, "x")
        # 删除所在文件夹 → 图片未归类
        c.delete("/api/wb/folders/%d" % ctx["fid"])
        r = c.post(
            "/api/wb/review-requests",
            json={"images": [{"image_id": iid, "annotation_ids": [ann["id"]], "overlay_preview_png_base64": _overlay_b64()}]},
        )
        assert r.status_code == 422
        assert r.json()["error"]["code"] == "no_categorized_image"
        assert "未归类" in r.json()["error"]["message"]


def test_ac43_assistant_can_read_review_request(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid, fid = ctx["image"]["id"], ctx["fid"]
        ann = create_annotation(c, iid, "文字不够清晰")
        rr = c.post(
            "/api/wb/review-requests",
            json={"images": [{"image_id": iid, "annotation_ids": [ann["id"]], "overlay_preview_png_base64": _overlay_b64()}]},
        ).json()["review_request"]
        before_ledger = c.get("/api/wb/usage/ledger").json()
        # 助手经接口读到每图批注序号/文字/坐标/叠加图/提示词快照/模型参数快照
        r = c.get("/api/wb/review-requests/%d" % rr["id"], headers=bot("管家"))
        assert r.status_code == 200, r.text
        img = r.json()["review_request"]["images"][0]
        a = img["annotations"][0]
        assert a["seq"] == 1 and a["text"] == "文字不够清晰"
        assert a["geometry"] == {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.25}
        assert img["overlay_url"].endswith("/overlay")
        assert img["prompt"]["positive"]
        assert "recorded" in img["api_params"]
        # 任意 bot 也可读（E9 权限：主人 + bot）
        assert c.get("/api/wb/review-requests/%d" % rr["id"], headers=bot("另一个bot")).status_code == 200
        assert c.get(img["overlay_url"], headers=bot("管家")).status_code == 200
        # 读取零费用/零副作用
        assert c.get("/api/wb/usage/ledger").json() == before_ledger
        # 助手回帖逐条回应 + 新草稿（AC-45 的 API 前置）
        post_r = assistant_post(
            c,
            fid,
            "管家",
            body="已按批注优化",
            draft={"positive": "优化后的提示词正文", "negative": "", "note": "加强清晰度", "cited_annotation_ids": [ann["id"]]},
            replies=[{"annotation_id": ann["id"], "reply": "已加强清晰度"}],
        )
        assert post_r.status_code == 201, post_r.text
        assert post_r.json()["draft"]["cited_annotation_ids"] == [ann["id"]]
        assert post_r.json()["message"]["annotation_replies"] == [{"annotation_id": ann["id"], "reply": "已加强清晰度"}]


def test_ac44_annotation_list_order_overlay_keeps_original(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid = ctx["image"]["id"]
        fpath = c.get("/api/wb/images/%d/file" % iid)
        orig = fpath.content
        orig_sha = hashlib.sha256(orig).hexdigest()
        a1 = create_annotation(c, iid, "第一条")
        a2 = create_annotation(c, iid, "第二条")
        a3 = create_annotation(c, iid, "第三条")
        # 按 seq 升序
        lst = c.get("/api/wb/images/%d/annotations" % iid).json()["items"]
        assert [a["seq"] for a in lst] == [1, 2, 3]
        # 发评审请求后原图字节不变、叠加图另存
        rr = c.post(
            "/api/wb/review-requests",
            json={"images": [{"image_id": iid, "annotation_ids": [a1["id"], a2["id"], a3["id"]], "overlay_preview_png_base64": _overlay_b64()}]},
        ).json()["review_request"]
        assert hashlib.sha256(c.get("/api/wb/images/%d/file" % iid).content).hexdigest() == orig_sha
        ov = c.get("/api/wb/review-requests/%d/items/1/overlay" % rr["id"])
        assert ov.status_code == 200 and hashlib.sha256(ov.content).hexdigest() != orig_sha
        # 批注可搜索
        hits = c.get("/api/wb/search?q=第二条").json()
        assert iid in [i["id"] for i in hits["items"]]
        assert "annotation" in hits["items"][0]["matched_fields"]
        # 无叠加图的图片 → 404 overlay_not_found
        ctx2 = quick_generated_image(c, mock_http, project_name="另一个", folder_name="另一个文件夹")
        assert c.get("/api/wb/images/%d/overlay" % ctx2["image"]["id"]).status_code == 404
        assert c.get("/api/wb/review-requests/%d/items/9/overlay" % rr["id"]).status_code == 404
        assert c.get("/api/wb/review-requests/9999").status_code == 404
