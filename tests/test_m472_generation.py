"""item 472 生成面板、预估、生成组、默认沿用与部分失败（AC-18~AC-27）。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from fake_provider_server import TEST_API_KEY, setup_provider_server
from wb_helpers import (
    create_folder,
    create_provider_model,
    folder_with_version,
    group_detail,
    images_of_group,
    owner_post_message,
    setup_folder,
    submit_group,
    tok,
    wait_group,
)

REMOTE_A = "doubao-seedream-5-5-261028"
REMOTE_B = "gpt-image-1"


def _models_with_price(mock_http, a_price: int | None = 12, b_price: int | None = 20):
    models = [{"id": REMOTE_A}, {"id": REMOTE_B}]
    if a_price is not None:
        models[0]["unit_price_cents"] = a_price
    if b_price is not None:
        models[1]["unit_price_cents"] = b_price
    return setup_provider_server(mock_http, models=models)


def _two_models(client, mock_http, *, a_price=12, b_price=20):
    ctrl = _models_with_price(mock_http, a_price, b_price)
    _p1, key_a, model_a = create_provider_model(client, mock_http.url, template="openai_compat", name="服务商A", remote_id=REMOTE_A)
    _p2, key_b, model_b = create_provider_model(client, mock_http.url, template="openai_compat", name="服务商B", remote_id=REMOTE_B)
    return ctrl, key_a, key_b, model_a, model_b


def _counts(c) -> tuple[int, int, int]:
    groups = c.get("/api/wb/folders/1/generation-groups").json()["total"] if False else None
    gens = c.get("/api/wb/generations").json()["total"]
    ledger = c.get("/api/wb/usage/ledger").json()["total"]
    return gens, ledger, groups


def test_ac18_panel_lists_enabled_models_with_price(wb, mock_http):
    setup_provider_server(
        mock_http,
        models=[{"id": REMOTE_A, "unit_price_cents": 12}, {"id": REMOTE_B}],
    )
    with wb.client() as c:
        _pid, fid = setup_folder(c, assistant=None)
        # 入库两个模型：A 带元数据单价 12 分；B 无单价
        _p, key_a, model_a = create_provider_model(c, mock_http.url, template="openai_compat", name="带价", remote_id=REMOTE_A)
        _p2, key_b, model_b = create_provider_model(c, mock_http.url, template="openai_compat", name="无价", remote_id=REMOTE_B)
        assert model_a["unit_price_cents"] == 12 and model_a["price_source"] == "provider_metadata"
        assert model_a["price_display"] == "¥0.12 / 张"
        assert model_b["unit_price_cents"] is None and model_b["price_display"] == "无单价记录"
        # D1：只列可用模型（占位/停用/无密钥不列）
        models = c.get("/api/wb/models").json()
        keys = [m["key"] for m in models["models"]]
        assert key_a in keys and key_b in keys
        assert "auto-route" not in keys and "seedream-readonly" not in keys
        assert models["limits"] == {"max_models": 4, "max_n_per_model": 4}
        panel_a = [m for m in models["models"] if m["key"] == key_a][0]
        assert panel_a["display_name"] and panel_a["provider"] == "openai_compat"
        assert panel_a["provider_name"] == "OpenAI 兼容"
        assert panel_a["capabilities"]["modes"] == ["t2i"]
        assert panel_a["max_n_effective"] == 4
        assert panel_a["secret_configured"] is True
        assert panel_a["price_display"] == "¥0.12 / 张"
        panel_b = [m for m in models["models"] if m["key"] == key_b][0]
        assert panel_b["unit_price_cents"] is None and panel_b["price_display"] == "无单价记录"
        # D2：生成面板
        panel = c.get("/api/wb/folders/%d/generation-panel" % fid).json()
        assert [m["key"] for m in panel["models"]] == keys
        assert panel["limits"]["max_models"] == 4
        assert panel["default_selection"]["items"] == [] and panel["default_selection"]["source"] == "none"
        assert panel["can_generate"]["ok"] is False
        # 停用后不列（I11）；历史保留
        r = c.post("/api/wb/models/%s/enable" % key_a, json={"enabled": False})
        assert r.status_code == 200 and r.json()["model"]["enabled"] is False
        assert key_a not in [m["key"] for m in c.get("/api/wb/models").json()["models"]]
        # 占位模型不可启停
        rp = c.post("/api/wb/models/auto-route/enable", json={"enabled": True})
        assert rp.status_code == 409 and rp.json()["error"]["code"] == "model_placeholder"
        # 清除服务商密钥后模型不再列出、提交 → 409 model_secret_missing
        pid_b = model_b["provider_config_id"]
        c.delete("/api/wb/providers/%d/key" % pid_b)
        assert key_b not in [m["key"] for m in c.get("/api/wb/models").json()["models"]]
        c.post("/api/wb/models/%s/enable" % key_b, json={"enabled": True})


def test_ac19_group_submit_two_models_two_each(wb, mock_http):
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        ctrl, key_a, key_b, _ma, _mb = _two_models(c, mock_http)
        r = submit_group(
            c,
            fid,
            [{"model_key": key_a, "n": 2}, {"model_key": key_b, "n": 2}],
            token="tok-ac19",
        )
        assert r.status_code == 202, r.text
        body = r.json()
        assert body["duplicate"] is False
        group = body["group"]
        assert group["prompt"]["version_no"] == 1 and group["prompt"]["owner_finalized"] is True
        assert group["initiator"] == {"type": "owner", "name": "主人"}
        assert len(body["generations"]) == 2
        assert all(g["status"] == "queued" and g["requested_n"] == 2 for g in body["generations"])
        assert all(len(g["items"]) == 2 and all(i["status"] == "queued" for i in g["items"]) for g in body["generations"])
        gid = group["id"]
        prog = wait_group(c, gid)
        assert prog["finished"] is True and prog["status"] == "succeeded"
        d = group_detail(c, gid)
        g = d["group"]
        assert g["status"] == "succeeded"
        assert g["requested_n"] == 4 and g["succeeded_n"] == 4
        # A 单价 12×2 + B 单价 20×2 = 24+40 = 64 分
        assert g["amount_cents"] == 64
        assert g["unpriced_count"] == 0 and g["uncertain_mark"] is False
        models = {m["model_key"]: m for m in g["models"]}
        assert models[key_a]["amount_cents"] == 24 and models[key_a]["unit_price_cents"] == 12
        assert models[key_b]["amount_cents"] == 40 and models[key_b]["unit_price_cents"] == 20
        # 1 组 2 批 4 张成功图
        images = images_of_group(c, gid)
        assert len(images) == 4 and all(i["status"] == "succeeded" for i in images)
        assert {i["model_key"] for i in images} == {key_a, key_b}
        assert all(i["group_seq"] == 1 and i["generation_id"] in {b["generation"]["id"] for b in d["batches"]} for i in images)
        # 实际调用：每张一次（n=1），模型正确
        assert len(ctrl.calls) == 4
        assert all(call.get("n") == 1 for call in ctrl.calls)
        assert sorted(call["model"] for call in ctrl.calls) == sorted([REMOTE_A, REMOTE_A, REMOTE_B, REMOTE_B])
        # D9 批次详情
        bid = body["generations"][0]["id"]
        det = c.get("/api/wb/generations/%d" % bid).json()["generation"]
        assert det["requested_n"] == 2 and det["status"] == "succeeded" and det["group_id"] == gid
        assert det["prompt_source"] == "finalized" and det["prompt_owner_finalized"] is True
        assert det["unit_price_cents"] == 12 and det["amount_cents"] == 24 and det["uncertain_mark"] is False
        assert det["api_params"]["recorded"]["n"] == 2
        assert det["api_params"]["recorded"]["size"] == "1024x1024"  # 由模型 default_params 实际发送并记录
        assert "seed" not in det["api_params"]["recorded"]  # 未声明/未发送的键不得补记
        assert len(det["items"]) == 2
        # D10 批次列表与筛选
        lst = c.get("/api/wb/generations?folder_id=%d&model_key=%s" % (fid, key_a)).json()
        assert lst["total"] == 1 and lst["items"][0]["model_key"] == key_a
        assert c.get("/api/wb/generations?group_id=%d" % gid).json()["total"] == 2
        # 幂等：同 client_token 重复提交 → 200 duplicate 且不新建组/批次/流水
        led_before = c.get("/api/wb/usage/ledger").json()["total"]
        r_dup = submit_group(
            c, fid, [{"model_key": key_a, "n": 2}, {"model_key": key_b, "n": 2}], token="tok-ac19"
        )
        assert r_dup.status_code == 200 and r_dup.json()["duplicate"] is True
        assert r_dup.json()["group"]["id"] == gid
        assert c.get("/api/wb/usage/ledger").json()["total"] == led_before
        # 迭代历史（D6）
        groups = c.get("/api/wb/folders/%d/generation-groups" % fid).json()
        assert groups["total"] == 1 and groups["items"][0]["id"] == gid


def test_ac20_validation_rejects_without_side_effects(wb, mock_http):
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        ctrl, key_a, key_b, _ma, model_b = _two_models(c, mock_http)
        # 文本模型（非生图）
        text_model = _create_text_model(c, mock_http)
        # 停用模型：建第三个带模型并停用
        _p3, key_c, _mc = create_provider_model(c, mock_http.url, template="openai_compat", name="停用", remote_id=REMOTE_A)
        c.post("/api/wb/models/%s/enable" % key_c, json={"enabled": False})
        gen0 = c.get("/api/wb/generations").json()["total"]
        led0 = c.get("/api/wb/usage/ledger").json()["total"]
        calls0 = len(ctrl.calls)

        def _post(items, **kw):
            return submit_group(c, fid, items, token=tok("bad"), **kw)

        # 1) client_token 必填
        r_missing_tok = c.post(
            "/api/wb/folders/%d/generations" % fid,
            json={"items": [{"model_key": key_a, "n": 1}], "prompt_source": "finalized"},
        )
        assert r_missing_tok.status_code == 422 and r_missing_tok.json()["error"]["code"] == "validation_error"
        # 2) items_required / too_many_models / duplicate_model
        r = _post([])
        assert r.status_code == 422 and r.json()["error"]["code"] == "items_required"
        r = _post([{"model_key": "m%d" % i, "n": 1} for i in range(5)])
        assert r.status_code == 422 and r.json()["error"]["code"] == "too_many_models"
        r = _post([{"model_key": key_a, "n": 1}, {"model_key": key_a, "n": 2}])
        assert r.status_code == 422 and r.json()["error"]["code"] == "duplicate_model"
        # 3) invalid_n / n_exceeds_model_max
        for n in (0, 5, "x", True):
            r = _post([{"model_key": key_a, "n": n}])
            assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_n", (n, r.text)
        # 用自定义 max_n=2 的模型验证 n_exceeds_model_max
        _p4, key_small, _ms = create_provider_model(
            c, mock_http.url, template="openai_compat", name="小模型", remote_id=REMOTE_A,
            capabilities={"modes": ["t2i"], "max_n": 2},
        )
        r_small = _post([{"model_key": key_small, "n": 3}])
        assert r_small.status_code == 422 and r_small.json()["error"]["code"] == "n_exceeds_model_max"
        # 4) model_not_found / model_disabled / model_not_image / model_secret_missing
        r = _post([{"model_key": "no-such-model", "n": 1}])
        assert r.status_code == 404 and r.json()["error"]["code"] == "model_not_found"
        r = _post([{"model_key": key_c, "n": 1}])
        assert r.status_code == 409 and r.json()["error"]["code"] == "model_disabled"
        r = _post([{"model_key": "auto-route", "n": 1}])
        assert r.status_code == 409 and r.json()["error"]["code"] == "model_disabled"
        r = _post([{"model_key": text_model, "n": 1}])
        assert r.status_code == 409 and r.json()["error"]["code"] == "model_not_image"
        pid_b = model_b["provider_config_id"]
        c.delete("/api/wb/providers/%d/key" % pid_b)
        r = _post([{"model_key": key_b, "n": 1}])
        assert r.status_code == 409 and r.json()["error"]["code"] == "model_secret_missing"
        # 5) 无敲定版本 / 版本不属于文件夹 / 草稿校验
        pid2 = c.post("/api/wb/projects", json={"name": "无版本项目"}).json()["project"]["id"]
        fid_empty = create_folder(c, pid2, "空文件夹")["id"]
        r = submit_group(c, fid_empty, [{"model_key": key_a, "n": 1}])
        assert r.status_code == 409 and r.json()["error"]["code"] == "no_finalized_version"
        other_fid = create_folder(c, pid2, "别处")["id"]
        r = submit_group(c, other_fid, [{"model_key": key_a, "n": 1}], version_id=ctx["version"]["id"])
        assert r.status_code == 422 and r.json()["error"]["code"] == "version_not_in_folder"
        r = submit_group(c, fid, [{"model_key": key_a, "n": 1}], prompt_source="bot_draft", draft_id=99999)
        assert r.status_code == 404
        r = submit_group(c, other_fid, [{"model_key": key_a, "n": 1}], prompt_source="bot_draft", draft_id=ctx["draft"]["id"])
        assert r.status_code == 422 and r.json()["error"]["code"] == "draft_not_in_folder"
        # 6) origin 校验
        r = _post([{"model_key": key_a, "n": 1}], origin_type="based_on_image")
        assert r.status_code == 422 and r.json()["error"]["code"] == "source_image_invalid"
        r = _post([{"model_key": key_a, "n": 1}], origin_type="first", reuse_recorded_params=True)
        assert r.status_code == 422 and r.json()["error"]["code"] == "origin_flag_invalid"
        r = _post([{"model_key": key_a, "n": 1}], origin_type="based_on_image", source_image_id=99999)
        assert r.status_code == 422 and r.json()["error"]["code"] == "source_image_invalid"
        # 7) 参数非法 → 422
        r = _post([{"model_key": key_a, "n": 1, "params": {"nope": 1}}])
        assert r.status_code == 422
        # 以上全部失败均无副作用
        assert c.get("/api/wb/folders/%d/generation-groups" % fid).json()["total"] == 0
        assert c.get("/api/wb/generations").json()["total"] == gen0
        assert c.get("/api/wb/usage/ledger").json()["total"] == led0
        assert len(ctrl.calls) == calls0


def _create_text_model(c, mock_http) -> str:
    r = c.post(
        "/api/models",
        json={
            "key": "text-only-472",
            "display_name": "文本模型",
            "backend_kind": "openai_compat",
            "model_name": "text-model",
            "capabilities": {"img2prompt": True},
            "params_schema": {"version": 1, "params": []},
            "default_params": {},
            "backend_config": {"base_url": mock_http.url + "/v1"},
        },
    )
    assert r.status_code == 201, r.text
    return "text-only-472"


def test_ac21_estimate_display_only(wb, mock_http):
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        _ctrl, key_a, key_b, _ma, _mb = _two_models(c, mock_http, a_price=12, b_price=None)
        assert key_b  # B 无单价
        est = c.post(
            "/api/wb/folders/%d/generations/estimate" % fid,
            json={
                "items": [{"model_key": key_a, "n": 2}, {"model_key": key_b, "n": 2}],
                "prompt_source": "finalized",
                "version_id": ctx["version"]["id"],
            },
        )
        assert est.status_code == 200, est.text
        e = est.json()
        assert e["total_count"] == 4
        by_key = {i["model_key"]: i for i in e["items"]}
        assert by_key[key_a]["unit_price_cents"] == 12 and by_key[key_a]["amount_cents"] == 24 and by_key[key_a]["unpriced"] is False
        assert by_key[key_b]["unit_price_cents"] is None and by_key[key_b]["amount_cents"] is None and by_key[key_b]["unpriced"] is True
        assert e["est_total_cents"] == 24  # 无单价不计入金额
        assert e["unpriced_count"] == 1
        assert any("无单价" in w for w in e["warnings"])
        # 预估无副作用
        assert c.get("/api/wb/generations").json()["total"] == 0
        assert c.get("/api/wb/usage/ledger").json()["total"] == 0
        # 预估参数非法 → 422；不存在的模型 → 404
        bad = c.post(
            "/api/wb/folders/%d/generations/estimate" % fid,
            json={"items": [{"model_key": key_a, "n": 1, "params": {"nope": 1}}]},
        )
        assert bad.status_code == 422
        nf = c.post("/api/wb/folders/%d/generations/estimate" % fid, json={"items": [{"model_key": "ghost", "n": 1}]})
        assert nf.status_code == 404 and nf.json()["error"]["code"] == "model_not_found"
        # 未选模型 → 422 items_required
        empty = c.post("/api/wb/folders/%d/generations/estimate" % fid, json={"items": []})
        assert empty.status_code == 422 and empty.json()["error"]["code"] == "items_required"


def test_ac22_polling_status_and_results(wb, mock_http):
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        _ctrl, key_a, _key_b, _ma, _mb = _two_models(c, mock_http, a_price=None, b_price=None)
        r = submit_group(c, fid, [{"model_key": key_a, "n": 2}])
        assert r.status_code == 202
        gid = r.json()["group"]["id"]
        prog = wait_group(c, gid)
        assert prog["group_id"] == gid and prog["finished"] is True
        assert all(i["status"] == "succeeded" for b in prog["batches"] for i in b["items"])
        d = group_detail(c, gid)
        assert len(d["batches"]) == 1 and len(d["batches"][0]["items"]) == 2
        # 进度字段结构
        for b in prog["batches"]:
            assert set(b.keys()) >= {"id", "model_key", "status", "items"}
            for it in b["items"]:
                assert set(it.keys()) >= {"id", "idx", "status", "error_code"}


def test_ac23_to_ac26_default_selection_memory(wb, mock_http):
    with wb.client() as c:
        ctx = folder_with_version(c)
        pid, fid = ctx["pid"], ctx["fid"]
        ctrl, key_a, key_b, _ma, _mb = _two_models(c, mock_http, a_price=None, b_price=None)
        # AC-26 首次不预选
        d0 = c.get("/api/wb/folders/%d/generation-defaults" % fid).json()
        assert d0["items"] == [] and d0["source"] == "none"
        # AC-23 提交 A×2 → 文件夹记忆
        r = submit_group(c, fid, [{"model_key": key_a, "n": 2}])
        wait_group(c, r.json()["group"]["id"])
        d1 = c.get("/api/wb/folders/%d/generation-defaults" % fid).json()
        assert d1["source"] == "folder" and d1["items"] == [{"model_key": key_a, "n": 2}]
        panel = c.get("/api/wb/folders/%d/generation-panel" % fid).json()
        assert panel["default_selection"]["items"] == [{"model_key": key_a, "n": 2}]
        assert panel["default_selection"]["source"] == "folder"
        # AC-24 改选择 → 新默认；重启保留
        r2 = submit_group(c, fid, [{"model_key": key_b, "n": 1}, {"model_key": key_a, "n": 3}])
        wait_group(c, r2.json()["group"]["id"])
        d2 = c.get("/api/wb/folders/%d/generation-defaults" % fid).json()
        assert d2["items"] == [{"model_key": key_b, "n": 1}, {"model_key": key_a, "n": 3}]
        # AC-25 文件夹隔离：另一文件夹首次读取回退到工作台最近一次
        fid2 = create_folder(c, pid, "文件夹乙")["id"]
        d_other = c.get("/api/wb/folders/%d/generation-defaults" % fid2).json()
        assert d_other["source"] == "workbench"
        assert d_other["items"] == [{"model_key": key_b, "n": 1}, {"model_key": key_a, "n": 3}]
        # 文件夹乙提交自己的选择 → 自己的记忆，不影响文件夹甲
        r3 = submit_group(c, fid2, [{"model_key": key_a, "n": 1}], version_id=ctx["version"]["id"]) if False else None
        # fid2 无敲定版本：先建版本再提交
        from wb_helpers import make_draft

        _m, draft = make_draft(c, fid2, positive="乙的提示词")
        c.post("/api/wb/folders/%d/finalize" % fid2, json={"draft_id": draft["id"]})
        r4 = submit_group(c, fid2, [{"model_key": key_a, "n": 1}])
        wait_group(c, r4.json()["group"]["id"])
        assert c.get("/api/wb/folders/%d/generation-defaults" % fid2).json()["items"] == [{"model_key": key_a, "n": 1}]
        assert c.get("/api/wb/folders/%d/generation-defaults" % fid).json()["items"] == [{"model_key": key_b, "n": 1}, {"model_key": key_a, "n": 3}]
    # 重启保留
    with wb.client() as c2:
        assert c2.get("/api/wb/folders/%d/generation-defaults" % fid).json()["items"] == [{"model_key": key_b, "n": 1}, {"model_key": key_a, "n": 3}]
        assert c2.get("/api/wb/folders/%d/generation-defaults" % fid2).json()["items"] == [{"model_key": key_a, "n": 1}]


def test_ac27_partial_failure_and_zero_cost(wb, mock_http):
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        ctrl = setup_provider_server(
            mock_http,
            models=[{"id": REMOTE_A, "unit_price_cents": 12}, {"id": REMOTE_B, "unit_price_cents": 20}],
            fail_models=[REMOTE_B],
        )
        _p1, key_a, _ma = create_provider_model(c, mock_http.url, template="openai_compat", name="A", remote_id=REMOTE_A)
        _p2, key_b, _mb = create_provider_model(c, mock_http.url, template="openai_compat", name="B", remote_id=REMOTE_B)
        r = submit_group(c, fid, [{"model_key": key_a, "n": 1}, {"model_key": key_b, "n": 1}])
        assert r.status_code == 202
        gid = r.json()["group"]["id"]
        prog = wait_group(c, gid)
        assert prog["status"] == "partial"
        d = group_detail(c, gid)
        g = d["group"]
        assert g["status"] == "partial" and g["succeeded_n"] == 1 and g["requested_n"] == 2
        assert g["amount_cents"] == 12  # B 失败 0 元
        by_model = {m["model_key"]: m for m in g["models"]}
        assert by_model[key_a]["status"] == "succeeded" and by_model[key_a]["amount_cents"] == 12
        assert by_model[key_b]["status"] == "failed" and by_model[key_b]["amount_cents"] == 0
        # 失败批次：0 元、不自动重试不切换
        ledger = {l["model_key"]: l for l in c.get("/api/wb/usage/ledger?group=%d" % gid).json()["items"]}
        assert ledger[key_a]["status"] == "succeeded" and ledger[key_a]["amount_cents"] == 12
        assert ledger[key_b]["status"] == "failed" and ledger[key_b]["amount_cents"] == 0
        assert ledger[key_b]["amount_kind"] == "failed_zero"
        calls_b = [x for x in ctrl.calls if x.get("model") == REMOTE_B]
        assert len(calls_b) == 1  # 不自动重试
        calls_a = [x for x in ctrl.calls if x.get("model") == REMOTE_A]
        assert len(calls_a) == 1
        batch_b = [b for b in d["batches"] if b["generation"]["model_key"] == key_b][0]
        assert batch_b["generation"]["status"] == "failed"
        assert batch_b["items"][0]["status"] == "failed"
        assert batch_b["generation"]["amount_cents"] == 0
        # F-01：失败原因可读中文，不含 Python dict repr / http_json 黑话
        emsg = batch_b["generation"]["error_message"] or ""
        assert "服务商返回错误：model rejected: gpt-image-1" in emsg
        assert "{" not in emsg and "}" not in emsg and "http_json" not in emsg


def test_ac28_to_ac31_detail_and_batch_views(wb, mock_http):
    """D7/D9/D10/D11 结构与图片批量读（详情主测在 test_m472_image_detail.py）。"""
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        ctrl, key_a, _key_b, _ma, _mb = _two_models(c, mock_http, a_price=12, b_price=None)
        r = submit_group(c, fid, [{"model_key": key_a, "n": 2}])
        gid = r.json()["group"]["id"]
        wait_group(c, gid)
        d = group_detail(c, gid)
        assert len(d["batches"]) == 1
        bid = d["batches"][0]["generation"]["id"]
        images = d["batches"][0]["items"]
        assert len(images) == 2
        # 图片批量读：去重、保序、只回成功图，不存在/非成功进 missing
        ids = [images[1]["id"], images[0]["id"], images[1]["id"], 999999]
        r_batch = c.get("/api/wb/images/batch?ids=" + ",".join(str(x) for x in ids))
        assert r_batch.status_code == 200, r_batch.text
        bj = r_batch.json()
        assert [i["id"] for i in bj["items"]] == [images[1]["id"], images[0]["id"]]
        assert bj["missing"] == [999999]
        # 失败的批次不进批量读
        ctrl.fail_models.add(REMOTE_A)
        r2 = submit_group(c, fid, [{"model_key": key_a, "n": 1}])
        gid2 = r2.json()["group"]["id"]
        wait_group(c, gid2)
        items2 = images_of_group(c, gid2)
        assert items2[0]["status"] == "failed"
        rb2 = c.get("/api/wb/images/batch?ids=%d" % items2[0]["id"]).json()
        assert rb2["items"] == [] and rb2["missing"] == [items2[0]["id"]]
        # 超 50 个 → 422
        many = ",".join(str(i) for i in range(1, 52))
        assert c.get("/api/wb/images/batch?ids=" + many).status_code == 422


def test_f03_cross_folder_duplicate_token_returns_existing_group(wb, mock_http):
    """F03：D5 第 1 步 client_token 幂等——跨文件夹重复 token 也返回 200 duplicate:true 既有组，不建新组/流水。"""
    setup_provider_server(mock_http, models=[{"id": REMOTE_A, "unit_price_cents": 12}])
    with wb.client() as c:
        ctx_a = folder_with_version(c, project_name="A项目", folder_name="A文件夹")
        ctx_b = folder_with_version(c, project_name="B项目", folder_name="B文件夹")
        _p, key, _m = create_provider_model(c, mock_http.url, template="openai_compat", name="dup模型", remote_id=REMOTE_A)
        r1 = submit_group(c, ctx_a["fid"], [{"model_key": key, "n": 1}], token="cross-token-1")
        assert r1.status_code == 202, r1.text
        gid = r1.json()["group"]["id"]
        wait_group(c, gid)
        led_before = c.get("/api/wb/usage/ledger").json()["total"]
        # 同一 client_token 在另一文件夹重复提交 → 200 duplicate，返回既有组（归属 A 文件夹）
        r2 = submit_group(c, ctx_b["fid"], [{"model_key": key, "n": 2}], token="cross-token-1")
        assert r2.status_code == 200, r2.text
        body2 = r2.json()
        assert body2["duplicate"] is True
        assert body2["group"]["id"] == gid and body2["group"]["folder_id"] == ctx_a["fid"]
        assert len(body2["generations"]) == 1 and body2["generations"][0]["requested_n"] == 1
        # B 文件夹无新组/新批次/新流水
        assert c.get("/api/wb/folders/%d/generation-groups" % ctx_b["fid"]).json()["total"] == 0
        assert c.get("/api/wb/usage/ledger").json()["total"] == led_before
        assert c.get("/api/wb/generations").json()["total"] == 1
        # 同文件夹重复 token 仍为 200 duplicate
        r3 = submit_group(c, ctx_a["fid"], [{"model_key": key, "n": 1}], token="cross-token-1")
        assert r3.status_code == 200 and r3.json()["duplicate"] is True and r3.json()["group"]["id"] == gid
        # 非冻结错误码 duplicate_token 已不再使用（F03）
        src = Path("workbench/services/wb_generations.py").read_text(encoding="utf-8")
        assert "duplicate_token" not in src


def test_f04_use_ref_image_validation_failure_no_upload_residue(wb, mock_http):
    """F04：use_ref_image 先完成参数校验再物化 uploads（并入提交事务）；校验失败 → 422 且 uploads 无残留行。"""
    setup_provider_server(mock_http, models=[{"id": REMOTE_A}, {"id": REMOTE_B}])
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        _p1, key_src, _m1 = create_provider_model(
            c, mock_http.url, template="openai_compat", name="F04源", remote_id=REMOTE_A,
            capabilities={"modes": ["t2i"], "max_n": 4, "sizes": ["1024x1024"]},
        )
        r_gen = submit_group(c, fid, [{"model_key": key_src, "n": 1}], version_id=ctx["version"]["id"])
        assert r_gen.status_code == 202, r_gen.text
        wait_group(c, r_gen.json()["group"]["id"])
        sid = images_of_group(c, r_gen.json()["group"]["id"])[0]["id"]
        _p2, key_ref, _m2 = create_provider_model(
            c, mock_http.url, template="openai_compat", name="F04改图", remote_id=REMOTE_B,
            capabilities={"modes": ["t2i", "edit"], "max_n": 4, "supports_refs": True, "max_refs": 1, "sizes": ["1024x1024"]},
        )

        def upload_count() -> int:
            conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
            try:
                return int(conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0])
            finally:
                conn.close()

        before = upload_count()
        # 带 use_ref_image 但参数非法（未知参数）→ 422，不得残留 edit_ref uploads 行，也不建组/流水
        r_bad = submit_group(
            c, fid, [{"model_key": key_ref, "n": 1, "params": {"nope": 1}}],
            version_id=ctx["version"]["id"], origin_type="based_on_image", source_image_id=sid, use_ref_image=True,
        )
        assert r_bad.status_code == 422, r_bad.text
        assert upload_count() == before
        assert c.get("/api/wb/folders/%d/generation-groups" % fid).json()["total"] == 1
        assert c.get("/api/wb/usage/ledger").json()["total"] == 1
        # 参数合法 → 同事务物化 uploads 并成功提交
        r_ok = submit_group(
            c, fid, [{"model_key": key_ref, "n": 1}],
            version_id=ctx["version"]["id"], origin_type="based_on_image", source_image_id=sid, use_ref_image=True,
        )
        assert r_ok.status_code == 202, r_ok.text
        gid = r_ok.json()["group"]["id"]
        wait_group(c, gid)
        assert upload_count() == before + 1
        b = group_detail(c, gid)["batches"][0]["generation"]
        assert b["use_ref_image"] is True and b["mode"] == "edit"
        assert b["api_params"]["ref_image"]["image_id"] == sid
