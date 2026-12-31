"""item 472 图片详情（AC-28~AC-32）：必显字段、API 参数照实、价格一致性、失败图禁用、持久化。"""

from __future__ import annotations

from wb_helpers import (
    bot,
    create_annotation,
    create_provider_model,
    folder_with_version,
    group_detail,
    images_of_group,
    quick_generated_image,
    setup_folder,
    submit_group,
    wait_group,
)


def _detail(c, iid: int) -> dict:
    r = c.get("/api/wb/images/%d" % iid)
    assert r.status_code == 200, r.text
    return r.json()["image"]


def test_ac28_detail_required_fields(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid = ctx["image"]["id"]
        d = _detail(c, iid)
        # ImageCard 必显字段
        for key in (
            "id", "status", "image_url", "width", "height", "mime", "model_key", "model_display_name",
            "prompt_version_label", "prompt_owner_finalized", "prompt_source", "generation_id", "group_id",
            "group_seq", "idx", "project", "folder", "initiator", "good", "review", "finalized",
            "annotation_count", "unit_price_cents", "amount_cents", "amount_kind", "generated_at", "direct_url",
        ):
            assert key in d, key
        assert d["status"] == "succeeded"
        assert d["image_url"] == "/api/wb/images/%d/file" % iid
        assert d["width"] == 12 and d["height"] == 12 and d["mime"] == "image/png"
        assert d["model_key"] == ctx["model_key"]
        assert d["prompt_version_label"] == "v1" and d["prompt_owner_finalized"] is True
        assert d["prompt_source"] == "finalized"
        assert d["project"]["name"] == "示例项目" and d["folder"]["name"] == "文件夹甲"
        assert d["direct_url"] == "/p/%d/f/%d/i/%d" % (ctx["pid"], ctx["fid"], iid)
        assert d["initiator"] == {"type": "owner", "name": "主人"}
        assert d["good"] == {"marked": False, "note": "", "by": None, "at": None}
        assert d["review"]["state"] == "none"
        assert d["finalized"] is None
        assert d["annotation_count"] == 0
        # 详情追加字段
        for key in (
            "prompt", "model", "group", "batch", "api_params", "origin", "annotations",
            "review_request_refs", "actions_allowed", "file",
        ):
            assert key in d, key
        assert d["prompt"]["source"] == "finalized" and d["prompt"]["version_no"] == 1
        assert d["prompt"]["positive"].startswith("一只戴红色围巾的橘猫")
        assert d["model"]["key"] == ctx["model_key"]
        assert d["model"]["provider"] == "openai_compat" and d["model"]["provider_name"] == "OpenAI 兼容"
        assert d["model"]["backend_kind"] == "http_json" and d["model"]["enabled"] is True
        assert d["group"]["id"] == ctx["group_id"] and d["group"]["seq_in_folder"] == 1
        assert d["batch"]["id"] == d["generation_id"] and d["batch"]["requested_n"] == 1 and d["batch"]["idx"] == 1
        assert d["batch"]["mode"] == "t2i" and d["batch"]["status"] == "succeeded"
        assert d["file"]["rel_path_set"] is True and d["file"]["sha256"] and d["file"]["bytes"] > 0
        # F02：review_request（请主人看/撤销）仅 bot 可调 → owner=false
        assert d["actions_allowed"] == {
            "good": True, "annotate": True, "finalize": True, "review_request": False, "regenerate": True,
            "disabled_reason": None,
        }
        d_bot = c.get("/api/wb/images/%d" % iid, headers=bot("助手甲")).json()["image"]
        assert d_bot["actions_allowed"] == {
            "good": True, "annotate": False, "finalize": False, "review_request": True, "regenerate": True,
            "disabled_reason": None,
        }
        # 原图可读
        rf = c.get("/api/wb/images/%d/file" % iid)
        assert rf.status_code == 200 and rf.headers["content-type"].startswith("image/png")
        assert rf.headers["x-content-type-options"] == "nosniff"


def test_ac29_api_params_recorded_and_not_recorded(wb, mock_http):
    from fake_provider_server import setup_provider_server
    from wb_helpers import create_provider_model, folder_with_version, submit_group, wait_group

    setup_provider_server(mock_http, models=[{"id": "doubao-seedream-5-5-261028"}, {"id": "gpt-image-1"}])
    with wb.client() as c:
        ctx = folder_with_version(c, negative="模糊，低清")
        _p, key_full, _m = create_provider_model(
            c,
            mock_http.url,
            template="openai_compat",
            name="全参数",
            capabilities={"modes": ["t2i"], "max_n": 4, "supports_seed": True, "supports_negative": True, "sizes": ["1K", "2K"]},
        )
        r = submit_group(
            c,
            ctx["fid"],
            [{"model_key": key_full, "n": 1, "params": {"size": "2K", "seed": 12345}}],
            version_id=ctx["version"]["id"],
        )
        assert r.status_code == 202, r.text
        gid = r.json()["group"]["id"]
        wait_group(c, gid)
        iid = images_of_group(c, gid)[0]["id"]
        d = _detail(c, iid)
        ap = d["api_params"]
        # 实际记录的参数：size/seed/n/mode/model/negative_prompt（来自 {{negative}}）
        assert ap["recorded"]["size"] == "2K"
        assert ap["recorded"]["seed"] == 12345
        assert ap["recorded"]["n"] == 1
        assert ap["recorded"]["mode"] == "t2i"
        assert ap["recorded"]["model"] == "doubao-seedream-5-5-261028"
        assert ap["recorded"]["negative_prompt"] == "模糊，低清"
        # 固定 5 个常用项先列
        keys = [it["key"] for it in ap["items"]]
        assert keys[:5] == ["size", "n", "seed", "negative_prompt", "ref_image"]
        byk = {it["key"]: it for it in ap["items"]}
        assert byk["size"]["recorded"] is True and byk["size"]["value"] == "2K"
        assert byk["n"]["recorded"] is True and byk["n"]["value"] == 1
        assert byk["n"]["note"] == "队列按张逐一调用（每次 n=1）"
        assert byk["seed"]["recorded"] is True and byk["seed"]["value"] == 12345
        assert byk["negative_prompt"]["recorded"] is True and byk["negative_prompt"]["value"] == "模糊，低清"
        # ref_image 未记录 → 照实显示「未记录」，不补默认
        assert byk["ref_image"]["recorded"] is False and byk["ref_image"]["value"] is None
        assert byk["ref_image"]["display"] == "未记录"
        assert "ref_image" in ap["not_recorded"]
        assert ap["not_applicable"] == []
        assert ap["reused_from_generation_id"] is None and ap["ref_image"] is None

        # 不支持 seed/negative 的模型：不出现对应 recorded 键，详情照实显示未记录
        _p2, key_bare, _m2 = create_provider_model(
            c, mock_http.url, template="openai_compat", name="基础", remote_id="gpt-image-1"
        )
        r2 = submit_group(
            c,
            ctx["fid"],
            [{"model_key": key_bare, "n": 1, "params": {"size": "1024x1024"}}],
            version_id=ctx["version"]["id"],
        )
        assert r2.status_code == 202, r2.text
        gid2 = r2.json()["group"]["id"]
        wait_group(c, gid2)
        iid2 = images_of_group(c, gid2)[0]["id"]
        d2 = _detail(c, iid2)
        ap2 = d2["api_params"]
        assert "seed" not in ap2["recorded"]
        assert "negative_prompt" not in ap2["recorded"]
        byk2 = {it["key"]: it for it in ap2["items"]}
        assert byk2["seed"]["recorded"] is False and byk2["seed"]["display"] == "未记录"
        assert byk2["negative_prompt"]["recorded"] is False and byk2["negative_prompt"]["display"] == "未记录"
        assert "seed" in ap2["not_recorded"] and "negative_prompt" in ap2["not_recorded"]
        # 不补默认值：recorded.size 来自显式提交的 1024x1024
        assert ap2["recorded"]["size"] == "1024x1024"


def test_ac30_price_and_amount_consistent_with_ledger(wb, mock_http):
    from fake_provider_server import setup_provider_server
    from wb_helpers import create_provider_model, folder_with_version, submit_group, wait_group

    setup_provider_server(
        mock_http,
        models=[{"id": "doubao-seedream-5-5-261028", "unit_price_cents": 12}, {"id": "gpt-image-1"}],
    )
    with wb.client() as c:
        ctx = folder_with_version(c)
        _p, key_priced, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="有价", remote_id="doubao-seedream-5-5-261028")
        _p2, key_free, _m2 = create_provider_model(c, mock_http.url, template="openai_compat", name="无价", remote_id="gpt-image-1")
        r = submit_group(c, ctx["fid"], [{"model_key": key_priced, "n": 2}])
        gid = r.json()["group"]["id"]
        wait_group(c, gid)
        imgs = images_of_group(c, gid)
        d = _detail(c, imgs[0]["id"])
        assert d["unit_price_cents"] == 12 and d["amount_cents"] == 24 and d["amount_kind"] == "priced"
        assert d["batch"]["unit_price_cents"] == 12 and d["batch"]["amount_cents"] == 24
        assert d["batch"]["price_source"] == "provider_metadata"
        assert d["batch"]["amount_formula"] == "单价 ¥0.12 × 成功 2 张 = ¥0.24"
        # F07：详情 api_params 与 D9 批次（api_params + 顶层）均下发金额公式；前端读取 batchDetail.api_params.amount_formula
        assert d["api_params"]["amount_formula"] == "单价 ¥0.12 × 成功 2 张 = ¥0.24"
        gen_d = c.get("/api/wb/generations/%d" % d["generation_id"]).json()["generation"]
        assert gen_d["api_params"]["amount_formula"] == "单价 ¥0.12 × 成功 2 张 = ¥0.24"
        assert gen_d["amount_formula"] == "单价 ¥0.12 × 成功 2 张 = ¥0.24"
        # 与流水一致
        led = c.get("/api/wb/usage/ledger?group=%d" % gid).json()["items"][0]
        assert led["unit_price_cents"] == 12 and led["amount_cents"] == 24 and led["succeeded_n"] == 2
        # 每张卡共享批次单张单价与批次总额（与流水一致）
        for im in imgs:
            assert im["unit_price_cents"] == 12 and im["amount_cents"] == 24 and im["amount_kind"] == "priced"
        # 无单价模型：一笔流水 amount=NULL，未计价；卡片 unpriced；不阻止生成
        r2 = submit_group(c, ctx["fid"], [{"model_key": key_free, "n": 1}])
        gid2 = r2.json()["group"]["id"]
        wait_group(c, gid2)
        img2 = images_of_group(c, gid2)[0]
        d2 = _detail(c, img2["id"])
        assert d2["unit_price_cents"] is None and d2["amount_cents"] is None and d2["amount_kind"] == "unpriced"
        assert "无单价记录" in d2["batch"]["amount_formula"]
        led2 = c.get("/api/wb/usage/ledger?group=%d" % gid2).json()["items"][0]
        assert led2["unit_price_cents"] is None and led2["amount_cents"] is None and led2["amount_kind"] == "unpriced"


def test_ac31_detail_links_folder_group_source(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid = ctx["image"]["id"]
        d = _detail(c, iid)
        # 可点回文件夹/组/批次
        assert c.get("/api/wb/folders/%d" % d["folder"]["id"]).status_code == 200
        assert c.get("/api/wb/projects/%d" % d["project"]["id"]).status_code == 200
        assert c.get("/api/wb/generation-groups/%d" % d["group"]["id"]).status_code == 200
        assert c.get("/api/wb/generations/%d" % d["batch"]["id"]).status_code == 200
        assert d["direct_url"].startswith("/p/%d/f/%d/i/%d" % (ctx["pid"], ctx["fid"], iid))
        # origin=first
        assert d["origin"]["type"] == "first" and d["origin"]["source_image_id"] is None
        assert d["origin"]["source_image_url"] is None
        # 批次详情与原图 URL
        assert d["image_url"] == "/api/wb/images/%d/file" % iid


def test_ac32_detail_persist_and_failed_image_actions_disabled(wb, mock_http):
    from fake_provider_server import setup_provider_server
    from wb_helpers import create_provider_model, folder_with_version, submit_group, wait_group

    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid = ctx["image"]["id"]
        before = _detail(c, iid)

        # 失败图：可看记录，但不能标记/定稿/批注/评审
        ctrl = setup_provider_server(mock_http, models=[{"id": "gpt-image-1"}], fail_models=["gpt-image-1"])
        _p, key_fail, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="失败", remote_id="gpt-image-1")
        r = submit_group(c, ctx["fid"], [{"model_key": key_fail, "n": 1}], version_id=ctx["version"]["id"])
        gid = r.json()["group"]["id"]
        wait_group(c, gid)
        failed_item = images_of_group(c, gid)[0]
        assert failed_item["status"] == "failed"
        d_fail = _detail(c, failed_item["id"])
        assert d_fail["status"] == "failed"
        assert d_fail["actions_allowed"]["good"] is False
        assert d_fail["actions_allowed"]["annotate"] is False
        assert d_fail["actions_allowed"]["finalize"] is False
        assert d_fail["actions_allowed"]["review_request"] is False
        assert d_fail["actions_allowed"]["regenerate"] is False
        assert d_fail["actions_allowed"]["disabled_reason"]
        assert d_fail["file"]["rel_path_set"] is False
        assert c.get("/api/wb/images/%d/file" % failed_item["id"]).status_code == 404
        # 失败图操作全部被拒
        ann = c.post(
            "/api/wb/images/%d/annotations" % failed_item["id"],
            json={"shape": "rect", "geometry": {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}, "text": "x"},
        )
        assert ann.status_code == 409 and ann.json()["error"]["code"] == "image_not_success"
        assert c.put("/api/wb/images/%d/good" % failed_item["id"], json={"good": True}).status_code == 409
        assert c.post("/api/wb/images/%d/finalize" % failed_item["id"]).status_code == 409
        rr = c.post(
            "/api/wb/review-requests",
            json={
                "images": [
                    {
                        "image_id": failed_item["id"],
                        "annotation_ids": [1],
                        "overlay_preview_png_base64": "aGVsbG8=",
                    }
                ]
            },
        )
        assert rr.status_code in (404, 422)
    # 重启后详情一致
    with wb.client() as c2:
        assert _detail(c2, iid) == before


def test_legacy_generation_visible_in_wb_views(wb, fake_dir):
    """§13-4：旧 /api/generations 批次也纳入使用历史与 /api/wb 读视图（未归类、library、主人）。"""
    import json as _json

    from conftest import wait_for_generation

    with wb.client() as c:
        pid = c.post("/api/prompts", json={"title": "旧库提示词", "positive": "旧库独特正向文本 XYZ"}).json()["prompt"]["id"]
        r = c.post(
            "/api/generations",
            json={"prompt_id": pid, "model_key": "auto-route", "n": 1, "params": {"size": "1.5K"}, "client_token": "legacy-wb-1"},
        )
        assert r.status_code == 202, r.text
        gid = r.json()["generation_id"]
        gen = wait_for_generation(c, gid)
        assert gen["status"] == "succeeded"
        iid = gen["items"][0]["id"]
        # 图片详情（未归类）
        d = c.get("/api/wb/images/%d" % iid)
        assert d.status_code == 200, d.text
        img = d.json()["image"]
        assert img["folder"] is None and img["project"] is None
        assert img["direct_url"] == "/i/%d" % iid
        assert img["prompt_source"] == "library" and img["prompt_owner_finalized"] is False
        assert img["prompt_version_label"] == "v1"
        assert img["group"] is None and img["group_id"] is None
        assert img["origin"]["type"] == "first"
        assert img["batch"]["status"] == "succeeded"
        # legacy api_params：照实记录实际发送参数（不补默认）
        rec = img["api_params"]["recorded"]
        assert rec["n"] == 1 and rec["mode"] == "t2i" and rec["model"]
        byk = {it["key"]: it for it in img["api_params"]["items"]}
        assert byk["size"]["recorded"] is True and byk["size"]["value"] == "1.5K"
        assert byk["seed"]["recorded"] is False and byk["seed"]["display"] == "未记录"
        assert byk["ref_image"]["display"] == "未记录"
        # 使用历史：该旧批次回填/补插一条未归类流水
        led = c.get("/api/wb/usage/ledger?model=auto-route").json()
        assert led["total"] == 1
        row = led["items"][0]
        assert row["generation_id"] == gid and row["group_id"] is None
        assert row["folder"] is None and row["project"] is None
        assert row["prompt"]["source"] == "library" and row["prompt"]["version_no"] == 1
        assert row["initiator"] == {"type": "owner", "name": "主人"}
        assert row["unit_price_cents"] is None
        assert row["amount_cents"] == int(round(gen["total_cost_cny"] * 100))
        assert row["status"] == "succeeded" and row["succeeded_n"] == 1
        # 搜索 / 全部图片（未归类） / 批次列表可见
        assert iid in [i["id"] for i in c.get("/api/wb/search?q=旧库独特正向文本").json()["items"]]
        assert iid in [i["id"] for i in c.get("/api/wb/images?tag=unclassified").json()["items"]]
        assert c.get("/api/wb/generations?group_id=0").json()["total"] == 0
        assert any(b["id"] == gid for b in c.get("/api/wb/generations").json()["items"])
        # 汇总：未归类 · v1
        s = c.get("/api/wb/usage/summary").json()
        assert s["totals"]["rows"] == 1 and s["totals"]["amount_cents"] == row["amount_cents"]
        pv = s["by_prompt_version"][0]
        assert "未归类" in pv["label"] and pv["key"] == "none:v1"
        # 旧接口仍可读（None-safe 不破坏）
        old = c.get("/api/generations/%d" % gid).json()
        assert old["prompt_id"] == pid and old["prompt_version_id"] is not None
