"""item 472 使用历史与五维核算（AC-86~AC-94）。"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from fake_provider_server import TEST_API_KEY, setup_provider_server
from wb_helpers import (
    create_annotation,
    create_provider_model,
    create_project,
    create_folder,
    folder_with_version,
    group_detail,
    images_of_group,
    quick_generated_image,
    submit_group,
    wait_group,
)

REMOTE_A = "doubao-seedream-5-5-261028"
REMOTE_B = "gpt-image-1"
REMOTE_C = "flux-1-schnell"


def _db(wb):
    conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
    conn.row_factory = sqlite3.Row
    return conn


def _insert_synthetic_ledger(wb, *, model_key="auto-route", display="自动路由", created_at="2021-01-01T23:59:59+08:00", ledger_date="2021-01-01", unit=10, amount=10, requested=1, succeeded=1, status="succeeded", initiator_type="owner", initiator_name="主人"):
    conn = _db(wb)
    try:
        cur = conn.execute(
            """INSERT INTO generations(prompt_id, prompt_version_id, model_config_id, model_key, model_snapshot_json,
               prompt_positive_snapshot, params_json, mode, requested_n, task_key, status, total_cost_cny, created_at, finished_at,
               unit_price_cents, amount_cents, prompt_source)
               VALUES (NULL,NULL,1,?,?, 'p','{}','t2i',?,?,'succeeded',0,?,?,?,?,'library')""",
            (model_key, json.dumps({"display_name": display}), requested, "ad-hoc-%s" % created_at, created_at, created_at, unit, amount),
        )
        gid = int(cur.lastrowid)
        conn.execute(
            """INSERT INTO usage_ledger(generation_id, group_id, folder_id, project_id, project_name_snapshot, folder_name_snapshot,
               ledger_date, prompt_source, prompt_version_key, prompt_version_label, prompt_version_no,
               model_key, model_display_snapshot, provider_snapshot, initiator_type, initiator_name,
               origin_type, source_image_id, requested_n, succeeded_n, uncertain_n,
               unit_price_cents, amount_cents, uncertain_mark, status, finished_at, created_at, updated_at)
               VALUES (?,NULL,NULL,NULL,'','',?,'library','','提示词库',NULL,?,?,'auto','?','?', 'first',NULL,?,?,0,?,?,0,?,?,?,?)""".replace("'?'", "?"),
            (
                gid, ledger_date, model_key, display, initiator_type, initiator_name,
                requested, succeeded, unit, amount, status, created_at, created_at, created_at,
            ),
        )
        conn.commit()
        return gid
    finally:
        conn.close()


def _all_dim_summary_equal(summary: dict) -> None:
    totals = summary["totals"]
    for dim in ("by_model", "by_prompt_version", "by_project_folder", "by_initiator", "by_date"):
        groups = summary[dim]
        for key in ("rows", "requested_n", "succeeded_n", "unpriced_n", "amount_cents", "unpriced_rows", "uncertain_cents", "failed_n", "uncertain_rows"):
            assert sum(g[key] for g in groups) == totals[key], (dim, key)
        for g in groups:
            assert g["amount_cny"] == "%.2f" % (g["amount_cents"] / 100.0)


def test_ac86_ledger_row_per_batch_fields(wb, mock_http):
    setup_provider_server(mock_http, models=[{"id": REMOTE_A, "unit_price_cents": 12}, {"id": REMOTE_B, "unit_price_cents": 20}])
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid, pid = ctx["fid"], ctx["pid"]
        _p1, key_a, _ma = create_provider_model(c, mock_http.url, template="openai_compat", name="A", remote_id=REMOTE_A)
        _p2, key_b, _mb = create_provider_model(c, mock_http.url, template="openai_compat", name="B", remote_id=REMOTE_B)
        r = submit_group(c, fid, [{"model_key": key_a, "n": 2}, {"model_key": key_b, "n": 1}])
        gid = r.json()["group"]["id"]
        bid_a = r.json()["generations"][0]["id"]
        wait_group(c, gid)
        led = c.get("/api/wb/usage/ledger").json()
        assert led["total"] == 2 and len(led["items"]) == 2  # 每批次 1 条流水
        rows = {row["model_key"]: row for row in led["items"]}
        a = rows[key_a]
        assert a["generation_id"] == bid_a
        assert a["group_id"] == gid and a["folder_id"] == fid and a["project_id"] == pid
        assert a["project"] == {"id": pid, "name": "示例项目"}
        assert a["folder"] == {"id": fid, "name": "文件夹甲"}
        assert a["date"] == a["created_at"][:10]
        assert a["finished_at"]
        assert a["initiator"] == {"type": "owner", "name": "主人"}
        assert a["model_display_name"] and a["provider"] == "openai_compat"
        assert a["prompt"] == {"source": "finalized", "version_key": "v1", "version_label": "v1", "version_no": 1}
        assert a["origin_type"] == "first" and a["source_image_id"] is None
        assert a["requested_n"] == 2 and a["succeeded_n"] == 2 and a["uncertain_n"] == 0
        assert a["unit_price_cents"] == 12 and a["amount_cents"] == 24 and a["amount_kind"] == "priced"
        assert a["uncertain_mark"] is False and a["status"] == "succeeded"
        assert a["links"]["generation_url"] == "/api/wb/generations/%d" % bid_a
        assert a["links"]["group_url"] == "/api/wb/generation-groups/%d" % gid
        # 图片标识（前端「查看图片」用）：image_ids 按 idx 顺序 + first_image_id
        batch_items = c.get(a["links"]["generation_url"]).json()["generation"]["items"]
        assert a["image_ids"] == [it["id"] for it in batch_items]
        assert len(a["image_ids"]) == 2 and a["first_image_id"] == a["image_ids"][0]
        # 可跳批次/图片
        assert c.get(a["links"]["generation_url"]).status_code == 200
        assert c.get(a["links"]["group_url"]).status_code == 200
        assert c.get("/api/wb/images/%d" % a["first_image_id"]).status_code == 200
        b = rows[key_b]
        assert b["requested_n"] == 1 and b["succeeded_n"] == 1 and b["amount_cents"] == 20
        assert len({row["generation_id"] for row in led["items"]}) == 2


def test_ac87_amount_rules_and_unpriced(wb, mock_http):
    setup_provider_server(
        mock_http,
        models=[{"id": REMOTE_A, "unit_price_cents": 12}, {"id": "flux-1-schnell"}, {"id": "gpt-image-1", "unit_price_cents": 30}],
        fail_models=["gpt-image-1"],
    )
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        _p1, key_a, _ma = create_provider_model(c, mock_http.url, template="openai_compat", name="有价", remote_id=REMOTE_A)
        _p2, key_b, _mb = create_provider_model(c, mock_http.url, template="openai_compat", name="无价", remote_id="flux-1-schnell")
        _p3, key_c, _mc = create_provider_model(c, mock_http.url, template="openai_compat", name="失败", remote_id="gpt-image-1")
        assert _ma["unit_price_cents"] == 12 and _mb["unit_price_cents"] is None
        r = submit_group(c, fid, [{"model_key": key_a, "n": 2}, {"model_key": key_b, "n": 2}, {"model_key": key_c, "n": 1}])
        gid = r.json()["group"]["id"]
        wait_group(c, gid)
        rows = {row["model_key"]: row for row in c.get("/api/wb/usage/ledger").json()["items"]}
        # 成功 = 单价 × 成功张数
        assert rows[key_a]["status"] == "succeeded"
        assert rows[key_a]["amount_cents"] == 24 and rows[key_a]["amount_kind"] == "priced"
        # 失败 = 0 元
        assert rows[key_c]["status"] == "failed"
        assert rows[key_c]["amount_cents"] == 0 and rows[key_c]["amount_kind"] == "failed_zero"
        assert rows[key_c]["unit_price_cents"] == 30 and rows[key_c]["succeeded_n"] == 0
        # 无单价：不计金额、计张数与未计价张数
        assert rows[key_b]["status"] == "succeeded"
        assert rows[key_b]["unit_price_cents"] is None and rows[key_b]["amount_cents"] is None
        assert rows[key_b]["amount_kind"] == "unpriced"
        assert rows[key_b]["succeeded_n"] == 2
        # 汇总：未计价张数单列
        s = c.get("/api/wb/usage/summary").json()
        t = s["totals"]
        assert t["rows"] == 3
        assert t["requested_n"] == 5 and t["succeeded_n"] == 4
        assert t["amount_cents"] == 24
        assert t["unpriced_n"] == 2  # 无单价成功 2 张
        assert t["unpriced_rows"] == 1
        assert t["uncertain_cents"] == 0
        assert t["failed_n"] == 1 and t["uncertain_rows"] == 0
        _all_dim_summary_equal(s)


def test_ac88_uncertain_amount_marked_no_retry(wb, mock_http):
    setup_provider_server(mock_http, models=[{"id": REMOTE_A, "unit_price_cents": 12}], slow_models=[REMOTE_A], slow_s=1.6)
    with wb.client(config_patch={"provider_http_timeout_s": 1.0}) as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        _p, key_a, _ma = create_provider_model(c, mock_http.url, template="openai_compat", name="慢模型", remote_id=REMOTE_A)
        r = submit_group(c, fid, [{"model_key": key_a, "n": 1}])
        gid = r.json()["group"]["id"]
        prog = wait_group(c, gid, timeout=12.0)
        assert prog["status"] == "uncertain"
        d = group_detail(c, gid)
        assert d["group"]["status"] == "uncertain"
        item = d["batches"][0]["items"][0]
        assert item["status"] == "uncertain"
        gen = d["batches"][0]["generation"]
        assert gen["status"] == "failed"
        assert gen["error_code"] == "E_UPSTREAM" and "超时" in (gen["error_message"] or "")
        # 流水：不确定 + 预估 + 待核对
        led = c.get("/api/wb/usage/ledger").json()
        assert led["total"] == 1
        row = led["items"][0]
        assert row["status"] == "uncertain"
        assert row["requested_n"] == 1 and row["succeeded_n"] == 0 and row["uncertain_n"] == 1
        assert row["amount_cents"] == 12 and row["unit_price_cents"] == 12
        assert row["uncertain_mark"] is True
        assert row["amount_kind"] == "priced"
        # 不自动重试/重提：等待后仍只有 1 次调用、1 条流水
        calls_after = len(mock_http.requests)
        time.sleep(0.4)
        assert len(mock_http.requests) == calls_after
        assert c.get("/api/wb/usage/ledger").json()["total"] == 1
        # 汇总：待核对金额
        s = c.get("/api/wb/usage/summary").json()
        assert s["totals"]["uncertain_cents"] == 12
        assert s["totals"]["amount_cents"] == 12
        assert s["totals"]["uncertain_rows"] == 1 and s["totals"]["failed_n"] == 0
        _all_dim_summary_equal(s)
        # 服务商只收到 1 次生成请求
        gen_posts = [x for x in mock_http.requests if x["path_only"] == "/images/generations"]
        assert len(gen_posts) == 1


def test_ac89_no_quota_elements_and_no_blocked_quota(wb, mock_http):
    # 源码层：workbench/ 下（不含 static 旧前端）不再出现额度拦截函数/错误码
    root = Path(__file__).resolve().parents[1] / "workbench"
    hits = []
    for p in root.rglob("*.py"):
        text = p.read_text(encoding="utf-8")
        for needle in ("blocked_quota", "check_quota_before_spend"):
            if needle in text:
                hits.append((str(p), needle))
    for p in root.rglob("*.sql"):
        text = p.read_text(encoding="utf-8")
        if "blocked_quota" in text:
            hits.append((str(p), "blocked_quota"))
    assert hits == []
    assert not (root / "api" / "routes_config.py").exists()
    setup_provider_server(mock_http, models=[{"id": REMOTE_A, "unit_price_cents": 500000}])
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        # 旧额度路由物理删除
        assert c.get("/api/system/quota").status_code == 404
        assert c.put("/api/system/quota", json={"enabled": True, "daily_cny": 0.0001}).status_code == 404
        _p, key_a, _ma = create_provider_model(c, mock_http.url, template="openai_compat", name="高价", remote_id=REMOTE_A)
        # 预估无 quota 字段；提交成功（无拦截）
        est = c.post("/api/wb/folders/%d/generations/estimate" % fid, json={"items": [{"model_key": key_a, "n": 2}]})
        assert est.status_code == 200
        ej = est.json()
        assert ej["est_total_cents"] == 1000000
        assert "quota" not in ej and "quota_block" not in ej
        r = submit_group(c, fid, [{"model_key": key_a, "n": 2}])
        assert r.status_code == 202, r.text
        wait_group(c, r.json()["group"]["id"])
        # 已有高额历史花费后再提交仍成功
        _insert_synthetic_ledger(wb, created_at="2026-12-01T10:00:00+08:00", ledger_date="2026-12-01", unit=100000000, amount=100000000, requested=10, succeeded=10)
        r2 = submit_group(c, fid, [{"model_key": key_a, "n": 1}])
        assert r2.status_code == 202, r2.text
        wait_group(c, r2.json()["group"]["id"])
        # 任何响应均无 blocked_quota
        body_text = json.dumps(c.get("/api/wb/usage/summary").json(), ensure_ascii=False)
        assert "blocked_quota" not in body_text
        assert "quota" not in c.get("/api/system/info").json()
        # 旧接口也不再有额度拦截：/api/generations 有高额历史仍可提交
        pid = c.post("/api/prompts", json={"title": "旧库提示词", "positive": "旧库正向"}).json()["prompt"]["id"]
        ro = c.post(
            "/api/generations",
            json={"prompt_id": pid, "model_key": "auto-route", "n": 1, "params": {"size": "1.5K"}, "client_token": "ac89-old-1"},
        )
        assert ro.status_code == 202, ro.text


def test_ac90_estimate_never_blocks(wb, mock_http):
    setup_provider_server(mock_http, models=[{"id": REMOTE_A, "unit_price_cents": 999999}, {"id": REMOTE_B}])
    with wb.client() as c:
        ctx = folder_with_version(c)
        fid = ctx["fid"]
        _p1, key_hi, _m1 = create_provider_model(c, mock_http.url, template="openai_compat", name="极高价", remote_id=REMOTE_A)
        _p2, key_free, _m2 = create_provider_model(c, mock_http.url, template="openai_compat", name="无价", remote_id=REMOTE_B)
        est = c.post(
            "/api/wb/folders/%d/generations/estimate" % fid,
            json={"items": [{"model_key": key_hi, "n": 4}, {"model_key": key_free, "n": 2}]},
        )
        assert est.status_code == 200, est.text
        ej = est.json()
        assert ej["est_total_cents"] == 999999 * 4
        assert ej["total_count"] == 6 and ej["unpriced_count"] == 1
        assert any("无单价" in w for w in ej["warnings"])
        # 预估仅展示：任意预估金额下可提交并建批（含无单价模型）
        r = submit_group(c, fid, [{"model_key": key_hi, "n": 4}, {"model_key": key_free, "n": 2}])
        assert r.status_code == 202, r.text
        gid = r.json()["group"]["id"]
        wait_group(c, gid)
        g = group_detail(c, gid)["group"]
        assert g["status"] == "succeeded" and g["requested_n"] == 6 and g["succeeded_n"] == 6
        assert g["amount_cents"] == 999999 * 4
        assert g["unpriced_count"] == 1
        # 单次超 4 模型仍按原校验拒绝（与金额无关）
        r_bad = c.post(
            "/api/wb/folders/%d/generations/estimate" % fid,
            json={"items": [{"model_key": key_hi, "n": 1}] * 5},
        )
        assert r_bad.status_code == 422
        assert r_bad.json()["error"]["code"] in ("too_many_models", "duplicate_model")


def test_ac91_summary_five_dimensions_consistency_and_beijing_day_cut(wb, mock_http):
    setup_provider_server(mock_http, models=[{"id": REMOTE_A, "unit_price_cents": 12}, {"id": REMOTE_B, "unit_price_cents": 20}, {"id": "flux-1-schnell"}])
    with wb.client() as c:
        ctx = folder_with_version(c, project_name="汇总项目", folder_name="汇总文件夹")
        fid = ctx["fid"]
        _p1, key_a, _m1 = create_provider_model(c, mock_http.url, template="openai_compat", name="模型A", remote_id=REMOTE_A)
        _p2, key_b, _m2 = create_provider_model(c, mock_http.url, template="openai_compat", name="模型B", remote_id=REMOTE_B)
        _p3, key_free, _m3 = create_provider_model(c, mock_http.url, template="openai_compat", name="无价C", remote_id="flux-1-schnell")
        # owner 提交 A×2 + 无价×1
        r1 = submit_group(c, fid, [{"model_key": key_a, "n": 2}, {"model_key": key_free, "n": 1}])
        wait_group(c, r1.json()["group"]["id"])
        # bot 提交 B×1（发起方 bot）
        r2 = submit_group(c, fid, [{"model_key": key_b, "n": 1}], as_bot="助手甲")
        wait_group(c, r2.json()["group"]["id"])
        # 两个不同自然日的未归类旧流水（展示北京时间切日）
        _insert_synthetic_ledger(wb, created_at="2021-01-01T23:59:59+08:00", ledger_date="2021-01-01", unit=10, amount=10)
        _insert_synthetic_ledger(wb, created_at="2021-01-02T00:00:01+08:00", ledger_date="2021-01-02", unit=10, amount=10)
        s = c.get("/api/wb/usage/summary").json()
        t = s["totals"]
        assert t["rows"] == 5  # r1 两批次 + r2 一批次 + 两条旧流水
        assert t["requested_n"] == 2 + 1 + 1 + 1 + 1
        assert t["succeeded_n"] == 6
        assert t["amount_cents"] == 24 + 20 + 10 + 10
        assert t["unpriced_n"] == 1
        assert t["unpriced_rows"] == 1
        assert t["uncertain_cents"] == 0
        _all_dim_summary_equal(s)
        # 五维分组
        assert {g["key"] for g in s["by_model"]} == {key_a, key_b, key_free, "auto-route"}
        model_a = [g for g in s["by_model"] if g["key"] == key_a][0]
        assert model_a["label"] == "doubao-seedream-5-5-261028" or model_a["label"]
        assert model_a["amount_cents"] == 24 and model_a["succeeded_n"] == 2
        # by_prompt_version：文件夹 · v1 / 未归类 · 提示词库
        pv_keys = [g["key"] for g in s["by_prompt_version"]]
        assert "%d:v1" % fid in pv_keys
        assert "none:" in pv_keys
        pv = [g for g in s["by_prompt_version"] if g["key"] == "%d:v1" % fid][0]
        assert "汇总文件夹 · v1" in pv["label"]
        unclassified = [g for g in s["by_prompt_version"] if g["key"] == "none:"][0]
        assert "未归类" in unclassified["label"]
        # by_project_folder
        pf = [g for g in s["by_project_folder"] if g["key"] == "%d:%d" % (ctx["pid"], fid)][0]
        assert pf["label"] == "汇总项目 / 汇总文件夹"
        assert [g for g in s["by_project_folder"] if g["label"] == "未归类"][0]["amount_cents"] == 20
        # by_initiator：主人 + 助手甲，含 type
        initiators = {g["key"]: g for g in s["by_initiator"]}
        assert initiators["主人"]["amount_cents"] == 24 + 10 + 10
        assert initiators["助手甲"]["amount_cents"] == 20 and initiators["助手甲"]["type"] == "bot"
        # by_date：北京时间自然日切分（23:59:59 归当日、00:00:01 归次日）
        dates = {g["key"]: g for g in s["by_date"]}
        assert dates["2021-01-01"]["amount_cents"] == 10
        assert dates["2021-01-02"]["amount_cents"] == 10
        assert [g["key"] for g in s["by_date"]] == sorted(g["key"] for g in s["by_date"])
        # 时间筛选（含边界）
        s_day = c.get("/api/wb/usage/summary?from=2021-01-01&to=2021-01-01").json()
        assert s_day["totals"]["rows"] == 1 and s_day["totals"]["amount_cents"] == 10
        _all_dim_summary_equal(s_day)


def test_ac92_ledger_filters_and_pagination(wb, mock_http):
    setup_provider_server(
        mock_http,
        models=[{"id": REMOTE_A, "unit_price_cents": 12}, {"id": REMOTE_B, "unit_price_cents": 20}],
        fail_models=[REMOTE_B],
    )
    with wb.client() as c:
        ctx = folder_with_version(c, project_name="筛选项目", folder_name="筛选文件夹")
        pid, fid = ctx["pid"], ctx["fid"]
        _p1, key_a, _m1 = create_provider_model(c, mock_http.url, template="openai_compat", name="A", remote_id=REMOTE_A)
        _p2, key_b, _m2 = create_provider_model(c, mock_http.url, template="openai_compat", name="B", remote_id=REMOTE_B)
        r1 = submit_group(c, fid, [{"model_key": key_a, "n": 2}])
        wait_group(c, r1.json()["group"]["id"])
        r2 = submit_group(c, fid, [{"model_key": key_b, "n": 1}])
        wait_group(c, r2.json()["group"]["id"])  # failed
        ctx2 = quick_generated_image(c, mock_http, project_name="另一个项目", folder_name="另一个文件夹")
        # 注意 quick_generated_image 重置了 mock 路由；其内部 provider 用 REMOTE_A
        r3 = submit_group(c, ctx2["fid"], [{"model_key": ctx2["model_key"], "n": 1}], version_id=ctx2["version"]["id"], as_bot="助手甲")
        wait_group(c, r3.json()["group"]["id"])
        all_rows = c.get("/api/wb/usage/ledger?limit=200").json()
        assert all_rows["total"] == 4  # r1(A) + r2(B failed) + ctx2 首次生成 + r3(bot)
        # 按项目 / 文件夹
        assert c.get("/api/wb/usage/ledger?project=%d" % pid).json()["total"] == 2
        assert c.get("/api/wb/usage/ledger?folder=%d" % ctx2["fid"]).json()["total"] == 2
        # 按模型
        assert c.get("/api/wb/usage/ledger?model=%s" % key_a).json()["total"] == 1
        # 按发起方
        by_bot = c.get("/api/wb/usage/ledger?by=%s" % "助手甲").json()
        assert by_bot["total"] == 1 and by_bot["items"][0]["initiator"] == {"type": "bot", "name": "助手甲"}
        # 按状态
        assert c.get("/api/wb/usage/ledger?status=failed").json()["total"] == 1
        assert c.get("/api/wb/usage/ledger?status=succeeded").json()["total"] == 3
        # 按组
        assert c.get("/api/wb/usage/ledger?group=%d" % r1.json()["group"]["id"]).json()["total"] == 1
        # 时间筛选
        today = all_rows["items"][0]["date"]
        assert c.get("/api/wb/usage/ledger?from=%s&to=%s" % (today, today)).json()["total"] == 4
        assert c.get("/api/wb/usage/ledger?from=2099-01-01").json()["total"] == 0
        # 汇总与列表同步（同一筛选）
        s = c.get("/api/wb/usage/summary?status=failed").json()
        assert s["totals"]["rows"] == 1 and s["totals"]["amount_cents"] == 0
        assert s["totals"]["failed_n"] == 1 and s["totals"]["uncertain_rows"] == 0
        assert s["filters"]["status"] == "failed" and s["filters"]["project"] is None
        s2 = c.get("/api/wb/usage/summary?by=%s" % "助手甲").json()
        assert s2["totals"]["rows"] == 1
        assert all(g["key"] != "主人" for g in s2["by_initiator"])
        # 分页不丢不重：limit=1 遍历
        seen: list[int] = []
        offset = 0
        while True:
            page = c.get("/api/wb/usage/ledger?limit=1&offset=%d" % offset).json()
            assert page["limit"] == 1 and page["offset"] == offset
            seen.extend(i["id"] for i in page["items"])
            offset += 1
            if not page["has_more"]:
                break
            assert offset < 10
        assert sorted(seen) == sorted(i["id"] for i in all_rows["items"])
        assert len(seen) == len(set(seen)) == 4


def test_ac93_ledger_immutable_no_edit_delete(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        fid = ctx["fid"]
        # 无任何写/删接口
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            assert c.request(method, "/api/wb/usage/ledger", json={}).status_code in (404, 405), method
            assert c.request(method, "/api/wb/usage/ledger/1", json={}).status_code in (404, 405), method
            assert c.request(method, "/api/wb/usage/summary", json={}).status_code in (404, 405), method
        # SQL 触发器：删/改关键列被拒
        conn = _db(wb)
        try:
            with pytest_raises_integrity():
                conn.execute("DELETE FROM usage_ledger")
            with pytest_raises_integrity():
                conn.execute("UPDATE usage_ledger SET unit_price_cents=999999 WHERE id=1")
            with pytest_raises_integrity():
                conn.execute("UPDATE usage_ledger SET model_key='hack' WHERE id=1")
            with pytest_raises_integrity():
                conn.execute("UPDATE usage_ledger SET created_at='2000-01-01' WHERE id=1")
        finally:
            conn.close()
        before = (c.get("/api/wb/usage/ledger").json(), c.get("/api/wb/usage/summary").json())
        # 各类操作前后条数/金额不变
        iid = ctx["image"]["id"]
        c.put("/api/wb/images/%d/good" % iid, json={"good": True, "note": "好"})
        c.post("/api/wb/images/%d/finalize" % iid)
        c.post("/api/wb/review-requests", json={"images": []})
        c.get("/api/wb/folders/%d/finalized/export" % fid)
        c.get("/api/wb/images/%d/download" % iid)
        c.delete("/api/wb/images/%d/finalize" % iid)
        after = (c.get("/api/wb/usage/ledger").json(), c.get("/api/wb/usage/summary").json())
        assert after == before


def pytest_raises_integrity():
    import contextlib
    import pytest

    @contextlib.contextmanager
    def _cm():
        with pytest.raises(sqlite3.IntegrityError):
            yield

    return _cm()


def test_ac94_usage_persists_after_restart(wb, mock_http):
    setup_provider_server(mock_http, models=[{"id": REMOTE_A, "unit_price_cents": 12}, {"id": REMOTE_B}])
    with wb.client() as c:
        ctx = folder_with_version(c)
        _p1, key_a, _m1 = create_provider_model(c, mock_http.url, template="openai_compat", name="A", remote_id=REMOTE_A)
        _p2, key_b, _m2 = create_provider_model(c, mock_http.url, template="openai_compat", name="B", remote_id=REMOTE_B)
        r1 = submit_group(c, ctx["fid"], [{"model_key": key_a, "n": 2}, {"model_key": key_b, "n": 1}])
        wait_group(c, r1.json()['group']['id'])
        r2 = submit_group(c, ctx["fid"], [{"model_key": key_a, "n": 1}], as_bot="助手甲")
        wait_group(c, r2.json()['group']['id'])
        before_led = c.get("/api/wb/usage/ledger").json()
        before_sum = c.get("/api/wb/usage/summary").json()
    with wb.client() as c2:
        assert c2.get("/api/wb/usage/ledger").json() == before_led
        assert c2.get("/api/wb/usage/summary").json() == before_sum
        # 可重算一致：分组之和仍等于 totals
        _all_dim_summary_equal(c2.get("/api/wb/usage/summary").json())


def test_f06_ledger_sync_failure_not_silent_and_recovers(wb, mock_http, monkeypatch):
    """F06：账本同步失败不得静默吞错——落 reconcile_error + audit_events + ERROR 日志；恢复后自愈清除。"""
    from workbench.db import connect as db_connect
    from workbench.services import generations as gen_svc
    from workbench.services import wb_usage as wb_usage_svc

    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        gid = ctx["image"]["generation_id"]
        assert c.get("/api/wb/usage/ledger").json()["total"] == 1
        settings = c.app.state.settings
    conn = db_connect(settings)
    try:
        orig_sync = wb_usage_svc.ledger_sync_batch

        def boom_sync(conn_, gid_):
            raise RuntimeError("injected ledger failure")

        monkeypatch.setattr(wb_usage_svc, "ledger_sync_batch", boom_sync)
        status = gen_svc.finalize_generation(conn, gid, settings=settings, source="unit_inject")
        assert status == "succeeded"  # 批次状态仍落库，不因账本失败回滚/抛错
        led = conn.execute("SELECT reconcile_error, status FROM usage_ledger WHERE generation_id=?", (gid,)).fetchone()
        assert "injected ledger failure" in (led["reconcile_error"] or "")
        audit = conn.execute(
            "SELECT detail_json FROM audit_events WHERE action='ledger.reconcile_error' AND entity_id=?", (str(gid),)
        ).fetchall()
        assert len(audit) == 1
        detail = json.loads(audit[0]["detail_json"])
        assert detail["generation_id"] == gid and detail["source"].startswith("unit_inject")
        log_text = (wb.home / "logs" / "workbench.log").read_text(encoding="utf-8")
        assert "ledger_reconcile_error generation_id=%d source=unit_inject" % gid in log_text
        # 对账可见：流水行带 reconcile_error 字段
        monkeypatch.setattr(wb_usage_svc, "ledger_sync_batch", orig_sync)
        # 恢复后再次同步 → reconcile_error 自动清除（自愈）
        gen_svc.finalize_generation(conn, gid, settings=settings, source="unit_recover")
        led2 = conn.execute("SELECT reconcile_error FROM usage_ledger WHERE generation_id=?", (gid,)).fetchone()
        assert led2["reconcile_error"] is None
    finally:
        conn.close()
    # submit 路径注入：ledger_ensure_row 失败 → 仍 202 建批；audit(source=submit) + ERROR 日志；终态同步自愈补插
    from conftest import wait_for_generation

    with wb.client() as c:
        pid = c.post("/api/prompts", json={"title": "F06 旧库", "positive": "F06 旧库正向"}).json()["prompt"]["id"]
        orig_ensure = wb_usage_svc.ledger_ensure_row

        def boom_ensure(conn_, gid_):
            raise RuntimeError("injected ensure failure")

        monkeypatch.setattr(wb_usage_svc, "ledger_ensure_row", boom_ensure)
        r = c.post(
            "/api/generations",
            json={"prompt_id": pid, "model_key": "auto-route", "n": 1, "params": {"size": "1.5K"}, "client_token": "f06-legacy-1"},
        )
        assert r.status_code == 202, r.text
        gid2 = r.json()["generation_id"]
        log_text = (wb.home / "logs" / "workbench.log").read_text(encoding="utf-8")
        assert "ledger_reconcile_error generation_id=%d source=submit" % gid2 in log_text
        conn2 = db_connect(settings)
        try:
            audit2 = conn2.execute(
                "SELECT detail_json FROM audit_events WHERE action='ledger.reconcile_error' AND entity_id=?", (str(gid2),)
            ).fetchall()
            assert len(audit2) >= 1 and json.loads(audit2[0]["detail_json"])["source"] == "submit"
            assert conn2.execute("SELECT COUNT(*) FROM usage_ledger WHERE generation_id=?", (gid2,)).fetchone()[0] == 0
        finally:
            conn2.close()
        monkeypatch.setattr(wb_usage_svc, "ledger_ensure_row", orig_ensure)
        wait_for_generation(c, gid2)
        rows = c.get("/api/wb/usage/ledger?model=auto-route").json()
        assert any(x["generation_id"] == gid2 for x in rows["items"])  # 终态 ledger_sync_batch 自愈补插


def test_f15_amount_formula_consistent_for_uncertain_partial_failed():
    """F15：amount_formula 对 uncertain/partial/failed 文案算术自洽。"""
    from workbench.services import wb_images

    def formula(ledger, gen):
        return wb_images.amount_formula(ledger, gen)

    # 不确定（无成功、不确定 1 张）
    g1 = {"id": 1, "requested_n": 1, "status": "failed"}
    l1 = {"status": "uncertain", "succeeded_n": 0, "uncertain_n": 1, "unit_price_cents": 20, "amount_cents": 20, "uncertain_mark": 1}
    t1 = formula(l1, g1)
    assert t1 == "单价 ¥0.20 × 不确定 1 张 = ¥0.20（按预估待核对）"
    assert "成功 0 张" not in t1 and "成功" not in t1
    # 部分成功且含不确定（成功 2 + 不确定 1）
    g2 = {"id": 2, "requested_n": 3, "status": "partial"}
    l2 = {"status": "partial", "succeeded_n": 2, "uncertain_n": 1, "unit_price_cents": 12, "amount_cents": 36, "uncertain_mark": 1}
    assert formula(l2, g2) == "单价 ¥0.12 × (成功 2 张 + 不确定 1 张) = ¥0.36（含不确定项，按预估待核对）"
    # 部分失败（成功 2，失败 1，无不确定）
    g3 = {"id": 3, "requested_n": 3, "status": "partial"}
    l3 = {"status": "partial", "succeeded_n": 2, "uncertain_n": 0, "unit_price_cents": 12, "amount_cents": 24, "uncertain_mark": 0}
    assert formula(l3, g3) == "单价 ¥0.12 × 成功 2 张 = ¥0.24（另有 1 张未成功，不计费）"
    # 失败/取消
    g4 = {"id": 4, "requested_n": 1, "status": "failed"}
    l4 = {"status": "failed", "succeeded_n": 0, "uncertain_n": 0, "unit_price_cents": 12, "amount_cents": 0, "uncertain_mark": 0}
    assert formula(l4, g4) == "失败或取消：不计费（成功 0 张 = ¥0.00）"
    # 成功（沿用原口径）
    g5 = {"id": 5, "requested_n": 2, "status": "succeeded"}
    l5 = {"status": "succeeded", "succeeded_n": 2, "uncertain_n": 0, "unit_price_cents": 12, "amount_cents": 24, "uncertain_mark": 0}
    assert formula(l5, g5) == "单价 ¥0.12 × 成功 2 张 = ¥0.24"
