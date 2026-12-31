"""item 472 基于某图再生成 / 迭代历史 / 参数沿用 / 参考图（AC-51~AC-57）。"""

from __future__ import annotations

import hashlib
import json
import sqlite3

from fake_provider_server import setup_provider_server
from wb_helpers import (
    create_provider_model,
    folder_with_version,
    group_detail,
    images_of_group,
    submit_group,
    tok,
    wait_group,
)

REMOTE_A = "doubao-seedream-5-5-261028"
REMOTE_B = "gpt-image-1"
FULL_CAPS = {"modes": ["t2i"], "max_n": 4, "supports_seed": True, "supports_negative": True, "sizes": ["1K", "2K"]}
BARE_CAPS = {"modes": ["t2i"], "max_n": 4, "sizes": ["1K", "2K"]}
REF_CAPS = {"modes": ["t2i", "edit"], "max_n": 4, "supports_refs": True, "max_refs": 1, "sizes": ["1024x1024"]}


def _setup_full_source(client, mock_http, *, negative: str = "模糊，低清"):
    """建文件夹 + v1 + 源模型（全参数）生成 1 张（size 2K, seed 12345）。"""
    ctrl = setup_provider_server(mock_http, models=[{"id": REMOTE_A}, {"id": REMOTE_B}])
    ctx = folder_with_version(client, negative=negative)
    _p, key_src, _m = create_provider_model(
        client, mock_http.url, template="openai_compat", name="源模型", remote_id=REMOTE_A, capabilities=FULL_CAPS
    )
    r = submit_group(
        client,
        ctx["fid"],
        [{"model_key": key_src, "n": 1, "params": {"size": "2K", "seed": 12345}}],
        version_id=ctx["version"]["id"],
    )
    assert r.status_code == 202, r.text
    gid = r.json()["group"]["id"]
    wait_group(client, gid)
    items = images_of_group(client, gid)
    return {**ctx, "ctrl": ctrl, "source_key": key_src, "source_group": gid, "source_image": items[0], "source_batch_id": r.json()["generations"][0]["id"]}


def test_ac51_based_on_image_submit_records_source(wb, mock_http):
    ctrl = None
    with wb.client() as c:
        src = _setup_full_source(c, mock_http)
        fid = src["fid"]
        sid = src["source_image"]["id"]
        # 建 v2 作为当前版本；再显式切回来源图当时的 v1
        from wb_helpers import make_draft

        _m2, d2 = make_draft(c, fid, assistant="管家", positive="第二版提示词，雨夜暖光")
        r_v2 = c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": d2["id"]})
        assert r_v2.status_code == 201
        v2_id = r_v2.json()["version"]["id"]
        _p, key_tgt, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="目标模型", remote_id=REMOTE_B, capabilities=FULL_CAPS)
        # based_on_image + 显式 v1
        r = submit_group(
            c,
            fid,
            [{"model_key": key_tgt, "n": 1}],
            version_id=src["version"]["id"],
            origin_type="based_on_image",
            source_image_id=sid,
        )
        assert r.status_code == 202, r.text
        grp = r.json()["group"]
        assert grp["origin"] == {"type": "based_on_image", "source_image_id": sid, "source_generation_id": src["source_group"]}
        assert grp["seq_in_folder"] == 2
        gid = grp["id"]
        wait_group(c, gid)
        b = group_detail(c, gid)["batches"][0]["generation"]
        assert b["origin_type"] == "based_on_image"
        assert b["source_image_id"] == sid and b["source_generation_id"] == src["source_group"]
        assert b["version_no"] == 1 and b["finalized_version_id"] == src["version"]["id"]
        assert b["reuse_recorded_params"] is False and b["use_ref_image"] is False
        assert b["prompt_positive_snapshot"].startswith("一只戴红色围巾的橘猫")
        new_img = images_of_group(c, gid)[0]
        det = c.get("/api/wb/images/%d" % new_img["id"]).json()["image"]
        origin = det["origin"]
        assert origin["type"] == "based_on_image"
        assert origin["source_image_id"] == sid
        assert origin["source_image_url"] == "/api/wb/images/%d/file" % sid
        assert origin["source_direct_url"] == "/p/%d/f/%d/i/%d" % (src["pid"], fid, sid)
        assert origin["source_generation_id"] == src["source_group"]
        assert origin["reuse_recorded_params"] is False and origin["use_ref_image"] is False
        assert det["group"]["seq_in_folder"] == 2
        # 可点回来源图
        assert c.get(origin["source_image_url"]).status_code == 200
        assert c.get("/api/wb/generations/%d" % origin["source_generation_id"]).status_code == 200
        # 缺省 version_id 时使用当前版本 v2
        r2 = submit_group(
            c,
            fid,
            [{"model_key": key_tgt, "n": 1}],
            origin_type="based_on_image",
            source_image_id=sid,
        )
        assert r2.status_code == 202
        gid2 = r2.json()["group"]["id"]
        wait_group(c, gid2)
        b2 = group_detail(c, gid2)["batches"][0]["generation"]
        assert b2["version_no"] == 2 and b2["finalized_version_id"] == v2_id
        # 面板 based_on 信息（来源图/版本/参数/提示）
        panel = c.get("/api/wb/folders/%d/generation-panel?based_on_image_id=%d" % (fid, sid)).json()
        bo = panel["based_on"]
        assert bo["valid"] is True and bo["source_image_id"] == sid and bo["source_generation_id"] == src["source_group"]
        assert bo["prompt"]["version_no"] == 1
        assert bo["recorded"]["size"] == "2K" and bo["recorded"]["seed"] == 12345
        assert "同参数重跑不保证与原图逐像素一致" in bo["notice"]
        assert bo["ref_supported"]["ok"] is False and bo["ref_supported"]["reason"] == "模型不支持参考图/改图"
        # 来源图不属于当前文件夹 → 422 source_image_invalid
        pid2 = c.post("/api/wb/projects", json={"name": "另一个项目"}).json()["project"]["id"]
        fid2 = c.post("/api/wb/projects/%d/folders" % pid2, json={"name": "另一个文件夹"}).json()["folder"]["id"]
        from wb_helpers import make_draft as _mk
        _mm, dd = _mk(c, fid2, positive="别处提示词")
        c.post("/api/wb/folders/%d/finalize" % fid2, json={"draft_id": dd["id"]})
        r_cross = submit_group(c, fid2, [{"model_key": key_tgt, "n": 1}], origin_type="based_on_image", source_image_id=sid)
        assert r_cross.status_code == 422 and r_cross.json()["error"]["code"] == "source_image_invalid"
        # 面板：无效来源图
        panel_bad = c.get("/api/wb/folders/%d/generation-panel?based_on_image_id=999999" % fid).json()
        assert panel_bad["based_on"]["valid"] is False


def test_ac52_regenerate_iteration_history(wb, mock_http):
    with wb.client() as c:
        src = _setup_full_source(c, mock_http)
        fid = src["fid"]
        _p, key_tgt, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="目标模型", remote_id=REMOTE_B, capabilities=FULL_CAPS)
        # 直接点生成（重新生成）
        r = submit_group(c, fid, [{"model_key": key_tgt, "n": 1}], origin_type="regenerate")
        assert r.status_code == 202, r.text
        gid = r.json()["group"]["id"]
        wait_group(c, gid)
        assert group_detail(c, gid)["group"]["origin"] == {"type": "regenerate", "source_image_id": None, "source_generation_id": None}
        # 迭代历史按 seq 倒序：2(重新生成) → 1(首次)
        groups = c.get("/api/wb/folders/%d/generation-groups" % fid).json()
        assert groups["total"] == 2
        assert [g["seq_in_folder"] for g in groups["items"]] == [2, 1]
        assert groups["items"][0]["origin"]["type"] == "regenerate"
        assert groups["items"][1]["origin"]["type"] == "first"
        for g in groups["items"]:
            assert g["prompt"]["label"] == "v1"
            assert g["initiator"] == {"type": "owner", "name": "主人"}
            assert g["models"] and g["requested_n"] == 1 and g["succeeded_n"] == 1


def test_ac53_reuse_recorded_params_exact(wb, mock_http):
    with wb.client() as c:
        src = _setup_full_source(c, mock_http)
        fid, sid = src["fid"], src["source_image"]["id"]
        _p, key_tgt, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="目标模型", remote_id=REMOTE_B, capabilities=FULL_CAPS)
        calls_before = len(src["ctrl"].calls)
        r = submit_group(
            c,
            fid,
            [{"model_key": key_tgt, "n": 1}],
            origin_type="based_on_image",
            source_image_id=sid,
            reuse_recorded_params=True,
        )
        assert r.status_code == 202, r.text
        gid = r.json()["group"]["id"]
        wait_group(c, gid)
        b = group_detail(c, gid)["batches"][0]["generation"]
        ap = b["api_params"]
        rec = ap["recorded"]
        # 沿用的参数与新批次记录一致（n/model 用新批次自己的）
        assert rec["size"] == "2K"
        assert rec["seed"] == 12345
        assert rec["negative_prompt"] == "模糊，低清"
        assert rec["n"] == 1
        assert rec["model"] == REMOTE_B
        assert ap["reused_from_generation_id"] == src["source_group"]
        assert ap["not_applicable"] == []
        assert b["reuse_recorded_params"] is True
        # 实际发送给服务商的请求体也带上沿用参数
        new_calls = src["ctrl"].calls[calls_before:]
        assert len(new_calls) == 1
        sent = new_calls[0]
        assert sent["model"] == REMOTE_B
        assert sent["size"] == "2K" and sent["seed"] == 12345
        assert sent["n"] == 1 and sent["prompt"].startswith("一只戴红色围巾的橘猫")
        assert sent["negative_prompt"] == "模糊，低清"
        # 详情 api_params 展示 reused_from_generation_id
        img = images_of_group(c, gid)[0]
        d = c.get("/api/wb/images/%d" % img["id"]).json()["image"]
        assert d["api_params"]["reused_from_generation_id"] == src["source_group"]
        assert {it["key"]: it for it in d["api_params"]["items"]}["seed"]["recorded"] is True
        # 预估接口同样按沿用计算 warnings（只读）
        est = c.post(
            "/api/wb/folders/%d/generations/estimate" % fid,
            json={
                "items": [{"model_key": key_tgt, "n": 1}],
                "prompt_source": "finalized",
                "version_id": src["version"]["id"],
                "origin_type": "based_on_image",
                "source_image_id": sid,
                "reuse_recorded_params": True,
            },
        )
        assert est.status_code == 200, est.text
        assert any("沿用" in w for w in est.json()["warnings"])
        assert c.get("/api/wb/generations").json()["total"] == 2


def test_ac54_unsupported_param_not_sent_and_reported(wb, mock_http):
    with wb.client() as c:
        src = _setup_full_source(c, mock_http)
        fid, sid = src["fid"], src["source_image"]["id"]
        _p, key_bare, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="基础模型", remote_id=REMOTE_B, capabilities=BARE_CAPS)
        calls_before = len(src["ctrl"].calls)
        # 用户显式覆盖 size → 覆盖优先；seed 不支持 → 不适用、不发送；其他参数原样保留
        r = submit_group(
            c,
            fid,
            [{"model_key": key_bare, "n": 1, "params": {"size": "1K"}}],
            origin_type="based_on_image",
            source_image_id=sid,
            reuse_recorded_params=True,
        )
        assert r.status_code == 202, r.text
        gid = r.json()["group"]["id"]
        wait_group(c, gid)
        b = group_detail(c, gid)["batches"][0]["generation"]
        ap = b["api_params"]
        na = {x["key"]: x for x in ap["not_applicable"]}
        assert "seed" in na and na["seed"]["value"] == 12345 and "不支持" in na["seed"]["reason"]
        assert "negative_prompt" in na and na["negative_prompt"]["value"] == "模糊，低清"
        rec = ap["recorded"]
        assert "seed" not in rec and "negative_prompt" not in rec
        assert rec["size"] == "1K"  # 显式覆盖优先
        assert rec["n"] == 1 and rec["model"] == REMOTE_B
        # 发送体里没有 seed / negative_prompt，其他参数保留
        sent = src["ctrl"].calls[calls_before:][-1]
        assert "seed" not in sent and "negative_prompt" not in sent
        assert sent["size"] == "1K" and sent["model"] == REMOTE_B
        # 详情照实展示 seed 为「未记录」
        img = images_of_group(c, gid)[0]
        d = c.get("/api/wb/images/%d" % img["id"]).json()["image"]
        byk = {it["key"]: it for it in d["api_params"]["items"]}
        assert byk["seed"]["recorded"] is False and byk["seed"]["display"] == "未记录"
        assert d["api_params"]["not_applicable"][0]["key"] in ("seed", "negative_prompt")


def test_ac55_ref_image_toggle_supported_and_disabled(wb, mock_http):
    with wb.client() as c:
        src = _setup_full_source(c, mock_http)
        fid, sid = src["fid"], src["source_image"]["id"]
        orig_sha = hashlib.sha256(c.get("/api/wb/images/%d/file" % sid).content).hexdigest()
        # 1) 无改图能力模型：不支持、不降级（422）
        _pb, key_bare, _mb = create_provider_model(c, mock_http.url, template="openai_compat", name="基础", remote_id=REMOTE_B, capabilities=BARE_CAPS)
        r_bad = submit_group(
            c,
            fid,
            [{"model_key": key_bare, "n": 1}],
            origin_type="based_on_image",
            source_image_id=sid,
            use_ref_image=True,
        )
        assert r_bad.status_code == 422 and r_bad.json()["error"]["code"] == "ref_image_not_supported"
        assert c.get("/api/wb/generations").json()["total"] == 1
        # 2) 支持参考图/改图的模型
        _pr, key_ref, _mr = create_provider_model(c, mock_http.url, template="openai_compat", name="改图", remote_id=REMOTE_B, capabilities=REF_CAPS)
        # 面板：有改图模型时 ref_supported.ok=true
        panel = c.get("/api/wb/folders/%d/generation-panel?based_on_image_id=%d" % (fid, sid)).json()
        assert panel["based_on"]["ref_supported"]["ok"] is True
        # 预估（use_ref_image）只读：不物化 uploads
        conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
        uploads_before = conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0]
        conn.close()
        est = c.post(
            "/api/wb/folders/%d/generations/estimate" % fid,
            json={
                "items": [{"model_key": key_ref, "n": 1}],
                "prompt_source": "finalized",
                "version_id": src["version"]["id"],
                "origin_type": "based_on_image",
                "source_image_id": sid,
                "use_ref_image": True,
            },
        )
        assert est.status_code == 200, est.text
        conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
        assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == uploads_before
        conn.close()
        # 提交 use_ref_image=true → 202，批次 mode=edit、ref_upload_ids 物化 uploads、api_params.ref_image 记录
        r = submit_group(
            c,
            fid,
            [{"model_key": key_ref, "n": 1}],
            origin_type="based_on_image",
            source_image_id=sid,
            use_ref_image=True,
        )
        assert r.status_code == 202, r.text
        gid = r.json()["group"]["id"]
        wait_group(c, gid)
        b = group_detail(c, gid)["batches"][0]["generation"]
        assert b["mode"] == "edit" and b["use_ref_image"] is True
        assert b["api_params"]["ref_image"]["image_id"] == sid
        upload_id = b["api_params"]["ref_image"]["upload_id"]
        conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
        conn.row_factory = sqlite3.Row
        try:
            g_row = conn.execute("SELECT ref_upload_ids_json, mode FROM generations WHERE id=?", (b["id"],)).fetchone()
            assert json.loads(g_row["ref_upload_ids_json"]) == [upload_id]
            assert g_row["mode"] == "edit"
            up = conn.execute("SELECT * FROM uploads WHERE id=?", (upload_id,)).fetchone()
            assert up is not None and up["purpose"] == "edit_ref"
            src_sha = c.get("/api/wb/images/%d" % sid).json()["image"]["file"]["sha256"]
            assert up["sha256"] == src_sha
            assert up["rel_path"].startswith("outputs/")
        finally:
            conn.close()
        img = images_of_group(c, gid)[0]
        d = c.get("/api/wb/images/%d" % img["id"]).json()["image"]
        assert d["origin"]["use_ref_image"] is True
        assert d["origin"]["source_image_id"] == sid
        assert d["api_params"]["ref_image"]["upload_id"] == upload_id
        assert d["batch"]["mode"] == "edit"
        # 原图不改
        assert hashlib.sha256(c.get("/api/wb/images/%d/file" % sid).content).hexdigest() == orig_sha
        # 开关默认关：不带 use_ref_image 时不进入 edit
        r_default = submit_group(c, fid, [{"model_key": key_ref, "n": 1}], origin_type="based_on_image", source_image_id=sid)
        gid2 = r_default.json()["group"]["id"]
        wait_group(c, gid2)
        b2 = group_detail(c, gid2)["batches"][0]["generation"]
        assert b2["mode"] == "t2i" and b2["use_ref_image"] is False and b2["api_params"]["ref_image"] is None


def test_ac56_iteration_history_complete_persist(wb, mock_http):
    with wb.client() as c:
        src = _setup_full_source(c, mock_http)
        fid, sid = src["fid"], src["source_image"]["id"]
        _p, key_tgt, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="目标模型", remote_id=REMOTE_B, capabilities=FULL_CAPS)
        r1 = submit_group(c, fid, [{"model_key": key_tgt, "n": 1}], origin_type="regenerate")
        wait_group(c, r1.json()["group"]["id"])
        r2 = submit_group(
            c, fid, [{"model_key": key_tgt, "n": 1}],
            origin_type="based_on_image", source_image_id=sid, reuse_recorded_params=True,
        )
        wait_group(c, r2.json()["group"]["id"])
        hist = c.get("/api/wb/folders/%d/generation-groups" % fid).json()
        assert hist["total"] == 3
        seqs = [g["seq_in_folder"] for g in hist["items"]]
        assert seqs == [3, 2, 1]
        for g in hist["items"]:
            for key in ("id", "folder_id", "seq_in_folder", "created_at", "prompt", "origin", "initiator", "models", "status", "requested_n", "succeeded_n", "amount_cents", "unpriced_count", "uncertain_mark"):
                assert key in g, key
            assert g["status"] == "succeeded"
        assert hist["items"][0]["origin"]["type"] == "based_on_image"
        assert hist["items"][0]["origin"]["source_image_id"] == sid
        assert hist["items"][1]["origin"]["type"] == "regenerate"
        assert hist["items"][2]["origin"]["type"] == "first"
        before = c.get("/api/wb/folders/%d/generation-groups" % fid).json()
    with wb.client() as c2:
        after = c2.get("/api/wb/folders/%d/generation-groups" % fid).json()
        assert after == before
        # 旧轮次详情只读可查
        gid_old = after["items"][-1]["id"]
        assert c2.get("/api/wb/generation-groups/%d" % gid_old).status_code == 200


def test_ac57_based_on_image_no_extra_calls_original_unchanged(wb, mock_http):
    with wb.client() as c:
        src = _setup_full_source(c, mock_http)
        fid, sid = src["fid"], src["source_image"]["id"]
        _p, key_tgt, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="目标模型", remote_id=REMOTE_B, capabilities=FULL_CAPS)
        source_sha = hashlib.sha256(c.get("/api/wb/images/%d/file" % sid).content).hexdigest()
        calls_before = len(src["ctrl"].calls)
        gen_before = c.get("/api/wb/generations").json()["total"]
        led_before = c.get("/api/wb/usage/ledger").json()["total"]
        r = submit_group(
            c, fid, [{"model_key": key_tgt, "n": 2}],
            origin_type="based_on_image", source_image_id=sid, reuse_recorded_params=True,
        )
        assert r.status_code == 202
        gid = r.json()["group"]["id"]
        wait_group(c, gid)
        # 仅本次新生成的 2 次调用，无任何反推/对话改写调用
        assert len(src["ctrl"].calls) - calls_before == 2
        assert c.get("/api/wb/generations").json()["total"] == gen_before + 1
        assert c.get("/api/wb/usage/ledger").json()["total"] == led_before + 1
        # 原图不改
        assert hashlib.sha256(c.get("/api/wb/images/%d/file" % sid).content).hexdigest() == source_sha
        src_after = c.get("/api/wb/images/%d" % sid).json()["image"]
        assert src_after["review_request_refs"] == [] and src_after["annotation_count"] == 0
        assert src_after["origin"]["type"] == "first"
