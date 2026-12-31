"""item 472 评审→优化草稿→多轮→敲定全流程（AC-45~AC-50）。"""

from __future__ import annotations

from wb_helpers import (
    assistant_post,
    create_annotation,
    create_provider_model,
    folder_with_version,
    group_detail,
    images_of_group,
    make_draft,
    quick_generated_image,
    submit_group,
    wait_group,
)


def _review_request(c, iid: int, ann_id: int, overlay_b64: str) -> dict:
    r = c.post(
        "/api/wb/review-requests",
        json={"images": [{"image_id": iid, "annotation_ids": [ann_id], "overlay_preview_png_base64": overlay_b64}]},
    )
    assert r.status_code == 201, r.text
    return r.json()["review_request"]


def test_ac45_assistant_optimized_draft_and_replies(wb, mock_http):
    from testutil import make_png
    import base64

    overlay = base64.b64encode(make_png(10, 10, (200, 10, 10))).decode()
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        fid, iid = ctx["fid"], ctx["image"]["id"]
        ann = create_annotation(c, iid, "领带不像它，希望更稳重")
        rr = _review_request(c, iid, ann["id"], overlay)
        # 模拟助手收到评审后回帖：新草稿 + 逐条回应（C2，X-WB-Bot: 管家）
        r = assistant_post(
            c,
            fid,
            "管家",
            body="根据批注优化了一版，领带改为深色稳重款",
            draft={
                "positive": "一只戴深色领带的橘猫，雨夜霓虹街头，近景，电影感，稳重气质",
                "negative": "领带花哨",
                "note": "按批注优化领带",
                "cited_annotation_ids": [ann["id"]],
            },
            replies=[{"annotation_id": ann["id"], "reply": "已改为深色沉稳领带"}],
            reply_to_id=rr["message_id"],
        )
        assert r.status_code == 201, r.text
        body = r.json()
        draft = body["draft"]
        msg = body["message"]
        assert draft["author"] == "管家" and draft["author_type"] == "bot"
        assert draft["cited_annotation_ids"] == [ann["id"]]
        assert draft["status"] == "draft"
        assert msg["kind"] == "text" and msg["sender_type"] == "assistant"
        assert msg["reply_to_id"] == rr["message_id"]
        assert msg["draft"]["id"] == draft["id"]
        assert msg["annotation_replies"] == [{"annotation_id": ann["id"], "reply": "已改为深色沉稳领带"}]
        # 会话按时间顺序展示：主人评审请求消息 → 助手草稿消息
        items = c.get("/api/wb/folders/%d/messages" % fid).json()["items"]
        kinds = [(m["sender_type"], m["kind"]) for m in items[-2:]]
        assert kinds == [("owner", "review_request"), ("assistant", "text")]
        # 草稿列表可回看
        drafts = c.get("/api/wb/folders/%d/drafts" % fid).json()["items"]
        assert drafts[0]["id"] == draft["id"]
        # 零费用
        assert c.get("/api/wb/usage/ledger").json()["total"] == 1


def test_ac46_iterative_draft_and_edit_no_effect_before_finalize(wb, mock_http):
    import base64
    from testutil import make_png

    overlay = base64.b64encode(make_png(8, 8)).decode()
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        fid, iid = ctx["fid"], ctx["image"]["id"]
        ann = create_annotation(c, iid, "背景再暖一点")
        rr = _review_request(c, iid, ann["id"], overlay)
        # 助手优化草稿 1
        r1 = assistant_post(
            c, fid, "管家", body="第一版优化",
            draft={"positive": "优化草稿1", "cited_annotation_ids": [ann["id"]]},
            replies=[{"annotation_id": ann["id"], "reply": "已调暖"}],
        )
        assert r1.status_code == 201
        d1 = r1.json()["draft"]
        # 敲定前当前版本仍是 v1
        cur = c.get("/api/wb/folders/%d/versions/current" % fid).json()["version"]
        assert cur["version_no"] == 1
        # 主人直接编辑草稿
        p = c.patch("/api/wb/drafts/%d" % d1["id"], json={"positive": "主人编辑后的优化草稿"})
        assert p.status_code == 200 and p.json()["draft"]["editor_name"] == "主人"
        cur2 = c.get("/api/wb/folders/%d/versions/current" % fid).json()["version"]
        assert cur2["version_no"] == 1
        # 继续多轮：助手再出一版
        r2 = assistant_post(c, fid, "管家", body="第二版优化", draft={"positive": "优化草稿2"})
        assert r2.status_code == 201
        cur3 = c.get("/api/wb/folders/%d/versions/current" % fid).json()["version"]
        assert cur3["version_no"] == 1
        # 未敲定前生成仍用 v1
        _prov, key, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="模型X")
        g = submit_group(c, fid, [{"model_key": key, "n": 1}])
        assert g.status_code == 202
        gid = g.json()["group"]["id"]
        wait_group(c, gid)
        d = group_detail(c, gid)["group"]
        assert d["prompt"]["source"] == "finalized" and d["prompt"]["version_no"] == 1
        assert group_detail(c, gid)["batches"][0]["generation"]["prompt_positive_snapshot"].startswith("一只戴红色围巾的橘猫")
        assert len(c.get("/api/wb/folders/%d/versions" % fid).json()["items"]) == 1
        draft_list = c.get("/api/wb/folders/%d/drafts" % fid).json()["items"]
        assert len([d for d in draft_list if d["status"] == "draft"]) == 2


def test_ac47_finalize_v2_switches_current(wb, mock_http):
    import base64
    from testutil import make_png

    overlay = base64.b64encode(make_png(8, 8)).decode()
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        fid, iid = ctx["fid"], ctx["image"]["id"]
        v1 = ctx["version"]
        ann = create_annotation(c, iid, "加强暖色")
        rr = _review_request(c, iid, ann["id"], overlay)
        r = assistant_post(
            c, fid, "管家", body="优化完成",
            draft={"positive": "v2 优化后的提示词，暖色", "negative": "", "note": "按批注优化", "cited_annotation_ids": [ann["id"]]},
            replies=[{"annotation_id": ann["id"], "reply": "已加强暖色"}],
        )
        draft = r.json()["draft"]
        fr = c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": draft["id"]})
        assert fr.status_code == 201, fr.text
        v2 = fr.json()["version"]
        assert v2["version_no"] == 2 and v2["positive"] == "v2 优化后的提示词，暖色"
        cur = c.get("/api/wb/folders/%d/versions/current" % fid).json()["version"]
        assert cur["id"] == v2["id"]
        vers = c.get("/api/wb/folders/%d/versions" % fid).json()["items"]
        assert [v["id"] for v in vers] == [v2["id"], v1["id"]]
        # 新批次用 v2
        _prov, key, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="模型Y")
        g = submit_group(c, fid, [{"model_key": key, "n": 1}])
        gid = g.json()["group"]["id"]
        wait_group(c, gid)
        b = group_detail(c, gid)["batches"][0]["generation"]
        assert b["version_no"] == 2 and b["finalized_version_id"] == v2["id"]
        assert b["prompt_positive_snapshot"] == "v2 优化后的提示词，暖色"
        assert group_detail(c, gid)["group"]["prompt"]["version_no"] == 2


def test_ac48_unfinalized_draft_generates_with_previous_version(wb, mock_http):
    import base64
    from testutil import make_png

    overlay = base64.b64encode(make_png(8, 8)).decode()
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        fid, iid = ctx["fid"], ctx["image"]["id"]
        # v1 历史详情快照
        d1_before = c.get("/api/wb/images/%d" % iid).json()["image"]
        assert d1_before["prompt"]["version_no"] == 1
        ann = create_annotation(c, iid, "x")
        _review_request(c, iid, ann["id"], overlay)
        # 未敲定的优化草稿
        r = assistant_post(c, fid, "管家", body="优化", draft={"positive": "未敲定的 v2 草稿"})
        assert r.status_code == 201
        # 生成仍用 v1
        _prov, key, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="模型Z")
        g = submit_group(c, fid, [{"model_key": key, "n": 1}])
        gid = g.json()["group"]["id"]
        wait_group(c, gid)
        b = group_detail(c, gid)["batches"][0]["generation"]
        assert b["version_no"] == 1 and b["prompt_positive_snapshot"].startswith("一只戴红色围巾的橘猫")
        # 事后敲定 v2：v1 历史批次详情仍是 v1 快照
        fr = c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": r.json()["draft"]["id"]})
        assert fr.status_code == 201 and fr.json()["version"]["version_no"] == 2
        d1_after = c.get("/api/wb/images/%d" % iid).json()["image"]
        assert d1_after["prompt"]["version_no"] == 1
        assert d1_after["prompt"]["positive"] == d1_before["prompt"]["positive"]
        b_after = c.get("/api/wb/generations/%d" % b["id"]).json()["generation"]
        assert b_after["version_no"] == 1 and b_after["prompt_positive_snapshot"] == b["prompt_positive_snapshot"]


def test_ac49_review_flow_zero_cost(wb, mock_http):
    import base64
    from testutil import make_png

    overlay = base64.b64encode(make_png(8, 8)).decode()
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        fid, iid = ctx["fid"], ctx["image"]["id"]
        ledger_before = c.get("/api/wb/usage/ledger").json()
        gen_before = c.get("/api/wb/generations").json()["total"]
        ann = create_annotation(c, iid, "批注")
        rr = _review_request(c, iid, ann["id"], overlay)
        r = assistant_post(
            c, fid, "管家", body="优化",
            draft={"positive": "优化草稿", "cited_annotation_ids": [ann["id"]]},
            replies=[{"annotation_id": ann["id"], "reply": "收到"}],
        )
        c.patch("/api/wb/drafts/%d" % r.json()["draft"]["id"], json={"note": "主人补充"})
        c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": r.json()["draft"]["id"]})
        # 评审→回复→多轮→敲定全程零批次零流水
        assert c.get("/api/wb/usage/ledger").json() == ledger_before
        assert c.get("/api/wb/generations").json()["total"] == gen_before
        calls_before = len(ctx["server"].calls)
        assert calls_before == 1  # 仅最初生成一次调用


def test_ac50_persist_after_restart(wb, mock_http):
    import base64
    from testutil import make_png

    overlay = base64.b64encode(make_png(8, 8)).decode()
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        fid, iid = ctx["fid"], ctx["image"]["id"]
        ann = create_annotation(c, iid, "批注持久化")
        rr = _review_request(c, iid, ann["id"], overlay)
        r = assistant_post(
            c, fid, "管家", body="优化",
            draft={"positive": "持久化草稿", "cited_annotation_ids": [ann["id"]]},
            replies=[{"annotation_id": ann["id"], "reply": "已处理"}],
        )
        c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": r.json()["draft"]["id"]})
        before = {
            "messages": c.get("/api/wb/folders/%d/messages" % fid).json()["items"],
            "drafts": c.get("/api/wb/folders/%d/drafts" % fid).json()["items"],
            "versions": c.get("/api/wb/folders/%d/versions" % fid).json()["items"],
            "rr": c.get("/api/wb/review-requests/%d" % rr["id"]).json(),
        }
    with wb.client() as c2:
        assert c2.get("/api/wb/folders/%d/messages" % fid).json()["items"] == before["messages"]
        assert c2.get("/api/wb/folders/%d/drafts" % fid).json()["items"] == before["drafts"]
        assert c2.get("/api/wb/folders/%d/versions" % fid).json()["items"] == before["versions"]
        assert c2.get("/api/wb/review-requests/%d" % rr["id"]).json() == before["rr"]
        # 叠加图仍可读
        assert c2.get("/api/wb/review-requests/%d/items/1/overlay" % rr["id"]).status_code == 200
