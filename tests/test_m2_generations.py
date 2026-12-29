"""M2 验收：生成链路（fan-out N、共享 task_key、产物/sha/费用、退出码映射、幂等、重启恢复、估价与拦截、取消/重试）。"""

from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from conftest import wait_for_generation
from testutil import wait_until

POSITIVE = "一只戴红色围巾的橘猫，雨夜霓虹街头，近景，电影感"


def _prompt(client, positive: str = POSITIVE, title: str = "测试提示词") -> tuple[int, int]:
    r = client.post("/api/prompts", json={"title": title, "positive": positive})
    assert r.status_code == 201, r.text
    d = r.json()
    return d["prompt"]["id"], d["head_version"]["id"]


def _submit(client, pid: int, token: str, n: int = 1, params: dict | None = None, **extra):
    body = {
        "prompt_id": pid,
        "model_key": "auto-route",
        "n": n,
        "params": params if params is not None else {"size": "1.5K"},
        "client_token": token,
    }
    body.update(extra)
    return client.post("/api/generations", json=body)


def test_generation_n4_fanout_outputs_sha_cost_and_audit(client, wb, fake_dir):
    pid, vid = _prompt(client)
    r = _submit(client, pid, "tok-n4", n=4)
    assert r.status_code == 202, r.text
    body = r.json()
    gid = body["generation_id"]
    assert body["status"] == "queued"
    assert len(body["items"]) == 4
    assert body["est_cost_cny"] == pytest.approx(0.6124, abs=1e-6)

    gen = wait_for_generation(client, gid)
    assert gen["status"] == "succeeded", gen
    assert gen["requested_n"] == 4
    assert len(gen["items"]) == 4
    assert [it["idx"] for it in gen["items"]] == [1, 2, 3, 4]

    calls = [c for c in fake_dir.calls() if c["kind"] == "gen"]
    assert len(calls) == 4
    assert all(c["n"] == 1 for c in calls)
    assert len({c["task_key"] for c in calls}) == 1
    assert calls[0]["task_key"] == "wb/%d/v1/g%d" % (pid, gid)
    assert all(c["prompt_content"] == POSITIVE for c in calls)
    assert all(c["bot"] == "bot-12" for c in calls)
    assert all(c["size"] == "1.5K" for c in calls)

    total = 0.0
    call_ids = set()
    for it in gen["items"]:
        assert it["status"] == "succeeded"
        assert it["provider"] == "minimax"
        assert it["model"] == "MiniMax-H3-Image"
        assert it["size"] == "1.5K"
        assert it["cached"] is False
        assert it["call_id"] and it["call_id"] not in call_ids
        call_ids.add(it["call_id"])
        assert it["sha256"] and len(it["sha256"]) == 64
        rel = it["output_rel_path"]
        assert rel.startswith("outputs/") and rel.endswith(".png")
        fname = rel.split("/")[-1]
        assert fname.startswith("%d-%s." % (it["idx"], it["sha256"][:8]))
        path = wb.home / rel
        assert path.is_file()
        data = path.read_bytes()
        assert hashlib.sha256(data).hexdigest() == it["sha256"]
        assert it["bytes"] == len(data)
        assert it["width"] == 32 and it["height"] == 32 and it["mime"] == "image/png"
        total += it["cost_cny"]
        img = client.get(it["output_url"])
        assert img.status_code == 200
        assert img.content == data
        assert img.headers["content-type"] == "image/png"
        assert img.headers["x-content-type-options"] == "nosniff"
        assert "private" in img.headers.get("cache-control", "")
    assert round(total, 4) == pytest.approx(gen["total_cost_cny"], abs=1e-6)
    assert gen["total_cost_cny"] == pytest.approx(0.6124, abs=1e-6)
    # 快照可回放当时提示词
    assert gen["prompt_positive_snapshot"] == POSITIVE
    assert gen["prompt_version_id"] == vid
    assert gen["model_snapshot"]["backend_kind"] == "paid_imagegen"
    # 输出目录权限 0700，文件 0600
    first_file = wb.home / gen["items"][0]["output_rel_path"]
    assert (first_file.stat().st_mode & 0o777) == 0o600

    # 提示词列表缩略图 + 详情最近批次
    listed = client.get("/api/prompts").json()
    assert len(listed[0]["latest_thumbs"]) == 3
    detail = client.get("/api/prompts/%d" % pid).json()
    assert detail["recent_generations"][0]["id"] == gid
    assert detail["recent_generations"][0]["status"] == "succeeded"

    # 审计只放元数据
    conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT entity_type, action, detail_json FROM audit_events WHERE action LIKE 'generation.%'").fetchall()
    conn.close()
    actions = {r["action"] for r in rows}
    assert {"generation.submit", "generation.item_done"}.issubset(actions)
    for r in rows:
        assert POSITIVE not in r["detail_json"]
        assert "雨夜" not in r["detail_json"]

    # 日志无 prompt 正文
    log_text = (wb.home / "logs" / "workbench.log").read_text(encoding="utf-8")
    assert POSITIVE not in log_text


@pytest.mark.parametrize(
    "code,item_status,error_code,gen_status",
    [
        (12, "failed", "E_KILLED", "blocked"),
        (13, "failed", "E_BUDGET", "failed"),
        (14, "failed", "E_APPROVAL", "failed"),
        (16, "failed", "E_HARDSTOP", "failed"),
        (17, "failed", "E_UPSTREAM", "failed"),
        (2, "failed", "E_USAGE", "failed"),
        (10, "failed", "E_INTERNAL", "failed"),
        (11, "failed", "E_ALLOWLIST", "failed"),
    ],
)
def test_exit_code_mapping(client, fake_dir, code, item_status, error_code, gen_status):
    pid, _ = _prompt(client)
    fake_dir.set_behavior(exit_code=code)
    r = _submit(client, pid, "tok-exit-%d" % code)
    assert r.status_code == 202, r.text
    gid = r.json()["generation_id"]
    gen = wait_for_generation(client, gid)
    assert gen["status"] == gen_status, gen
    it = gen["items"][0]
    assert it["status"] == item_status
    assert it["error_code"] == error_code
    assert it["error_message"]
    assert it["output_rel_path"] is None
    assert gen["total_cost_cny"] == 0.0
    if code == 12:
        assert gen["error_code"] == "E_KILLED"


def test_exit16_breaker_and_exit17_timeout_uncertain(client, fake_dir):
    pid, _ = _prompt(client)
    fake_dir.set_behavior(exit_code=16, stderr_message="断路器处于 Open（fake）")
    gid = _submit(client, pid, "tok-breaker").json()["generation_id"]
    gen = wait_for_generation(client, gid)
    it = gen["items"][0]
    assert it["status"] == "failed" and it["error_code"] == "E_BREAKER"

    fake_dir.set_behavior(exit_code=17, stderr_message="Timeout while reading upstream（fake）")
    gid2 = _submit(client, pid, "tok-timeout").json()["generation_id"]
    gen2 = wait_for_generation(client, gid2)
    it2 = gen2["items"][0]
    assert it2["status"] == "uncertain"
    assert it2["error_code"] == "E_UPSTREAM"
    assert "Timeout" in it2["error_message"]
    assert gen2["status"] == "failed"


def test_exit15_requeue_then_success(wb, fake_dir):
    with wb.client(config_patch={"requeue_delay_s": 1.2}) as c:
        pid, _ = _prompt(c)
        fake_dir.set_behavior(exit_queue=[15, 0])
        r = _submit(c, pid, "tok-requeue")
        gid = r.json()["generation_id"]

        def _requeued():
            g = c.get("/api/generations/%d" % gid).json()
            for it in g["items"]:
                if it["status"] == "queued" and it["not_before"] and it["spawn_count"] == 1:
                    return it
            return None

        it_mid = wait_until(_requeued, timeout=5, desc="exit 15 回队（not_before 设置）")
        assert it_mid["not_before"]
        assert it_mid["error_code"] is None
        assert c.get("/api/generations/%d" % gid).json()["status"] in ("running", "queued")

        gen = wait_for_generation(c, gid, timeout=8)
        assert gen["status"] == "succeeded"
        it = gen["items"][0]
        assert it["status"] == "succeeded"
        assert it["spawn_count"] == 2
        assert fake_dir.count("gen") == 2


def test_exit15_max_retries_fails_with_e_rate(wb, fake_dir):
    with wb.client(config_patch={"queue_max_rate_retries": 2, "requeue_delay_s": 0.0}) as c:
        pid, _ = _prompt(c)
        fake_dir.set_behavior(exit_code=15)
        gid = _submit(c, pid, "tok-requeue-max").json()["generation_id"]
        gen = wait_for_generation(c, gid, timeout=6)
        assert gen["status"] == "failed"
        it = gen["items"][0]
        assert it["status"] == "failed"
        assert it["error_code"] == "E_RATE"
        assert it["spawn_count"] == 2
        assert fake_dir.count("gen") == 2


def test_client_token_idempotency(client, wb, fake_dir):
    pid, _ = _prompt(client)
    r1 = _submit(client, pid, "same-token-1", n=2)
    assert r1.status_code == 202
    gid = r1.json()["generation_id"]
    r2 = _submit(client, pid, "same-token-1", n=2)
    assert r2.status_code == 409
    err = r2.json()["error"]
    assert err["code"] == "duplicate_submit"
    assert err["details"]["generation_id"] == gid
    wait_for_generation(client, gid)
    # 完成后同 token 仍 409，不会建第二个批次
    r3 = _submit(client, pid, "same-token-1", n=2)
    assert r3.status_code == 409
    conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
    count = conn.execute("SELECT COUNT(*) FROM generations").fetchone()[0]
    conn.close()
    assert count == 1
    gen_calls = [x for x in fake_dir.calls() if x["kind"] == "gen"]
    assert len(gen_calls) == 2
    # 缺少 client_token → 422
    r4 = client.post(
        "/api/generations",
        json={"prompt_id": pid, "model_key": "auto-route", "n": 1, "params": {"size": "1.5K"}},
    )
    assert r4.status_code == 422


def test_restart_recovery_running_to_uncertain_no_resend(wb, fake_dir):
    from workbench.util import now_iso

    with wb.client(start_worker=False) as c:
        pid, _ = _prompt(c)
        r = _submit(c, pid, "tok-restart", n=2)
        gid = r.json()["generation_id"]
        items = c.get("/api/generations/%d" % gid).json()["items"]
    # 模拟进程在 item2 执行中崩溃
    conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
    conn.execute(
        "UPDATE generation_items SET status='succeeded', cost_cny=0.1531, call_id='old-call-1', finished_at=? WHERE id=?",
        (now_iso(), items[0]["id"]),
    )
    conn.execute(
        "UPDATE generation_items SET status='running', started_at=?, spawn_count=1 WHERE id=?",
        (now_iso(), items[1]["id"]),
    )
    conn.execute("UPDATE generations SET status='running', started_at=? WHERE id=?", (now_iso(), gid))
    conn.commit()
    conn.close()

    with wb.client() as c2:
        gen = c2.get("/api/generations/%d" % gid).json()
        assert gen["status"] == "partial"
        it2 = gen["items"][1]
        assert it2["status"] == "uncertain"
        assert it2["error_code"] == "E_RESTART"
        assert "可能已计费" in it2["error_message"]
        # 不自动重发
        import time as _t

        _t.sleep(0.25)
        assert [x for x in fake_dir.calls() if x["kind"] == "gen"] == []
        gen2 = c2.get("/api/generations/%d" % gid).json()
        assert gen2["items"][1]["status"] == "uncertain"
        assert gen2["total_cost_cny"] == pytest.approx(0.1531, abs=1e-6)


def test_estimate_dry_run_and_decoupled_from_paid_guard(wb, fake_dir):
    with wb.client(config_patch={"paid_status_ttl_s": 0.0}) as c:
        pid, _ = _prompt(c)
        r = c.post(
            "/api/generations/estimate",
            json={"prompt_id": pid, "model_key": "auto-route", "n": 4, "params": {"size": "1.5K"}},
        )
        assert r.status_code == 200, r.text
        j = r.json()
        assert j["provider"] == "minimax"
        assert j["model"] == "MiniMax-H3-Image"
        assert j["size"] == "1.5K"
        assert j["unit_cost_cny"] == pytest.approx(0.1531, abs=1e-6)
        assert j["est_total_cny"] == pytest.approx(0.6124, abs=1e-6)
        assert j["est_cost"] == pytest.approx(j["est_total_cny"], abs=1e-9)
        assert j["n"] == 4
        assert j["cached_possible"] is False
        assert isinstance(j["warnings"], list)
        # 不再读取旧付费守卫预算
        assert "budget_snapshot" not in j
        assert j["quota"]["enabled"] is False
        assert j["quota_block"] is None
        dry = [x for x in fake_dir.calls() if x["kind"] == "dry_run"]
        assert len(dry) == 1
        assert dry[0]["dry_run"] is True and dry[0]["n"] == 1
        assert dry[0]["prompt_content"] == POSITIVE
        assert fake_dir.count("gen") == 0

        # dry-run 失败 → 422 回传错误消息
        fake_dir.set_behavior(dry_run_exit=2, dry_run_message="Seedream 5.5 不支持 4K 档位")
        r2 = c.post(
            "/api/generations/estimate",
            json={"prompt_id": pid, "model_key": "auto-route", "params": {"size": "4K"}},
        )
        assert r2.status_code == 422
        e2 = r2.json()["error"]
        assert e2["code"] == "model_param_invalid"
        assert "4K" in e2["message"]
        fake_dir.set_behavior(dry_run_exit=0, dry_run_message="")

        # 解耦断言：旧付费守卫的 KILL / 硬停 / 预算超限 / 审批阈值状态都不参与工作台提交预检
        fake_dir.set_behavior(
            status_override={
                "kill": {"active": True, "reason": "manual kill"},
                "hard_stops": {"minimax": {"reason": "Overdue"}, "seedream": {"reason": "AccountOverdueError 403"}},
            },
            budget_override={
                "total_used": 999.0,
                "total_cap": 1.0,
                "daily_used": 999.0,
                "daily_cap": 1.0,
                "per_bot": {"bot-12": {"daily_used": 999.0, "daily_cap": 1.0, "total_used": 999.0, "total_cap": 1.0}},
                "approval_threshold_cny": 0.0001,
            },
        )
        est2 = c.post(
            "/api/generations/estimate",
            json={"prompt_id": pid, "model_key": "auto-route", "params": {"size": "1.5K"}},
        ).json()
        assert est2["quota_block"] is None
        assert est2["warnings"] == []
        r_dec = _submit(c, pid, "tok-decoupled", n=1)
        assert r_dec.status_code == 202, r_dec.text
        g_dec = wait_for_generation(c, r_dec.json()["generation_id"])
        assert g_dec["status"] == "succeeded"
        # 未配置任何限额时旧 paid 状态不会产生 blocked_kill/blocked_hardstop/blocked_budget/blocked_approval
        assert c.get("/api/generations/%d" % g_dec["id"]).json()["status"] == "succeeded"
        fake_dir.reset()

        # approval_id 如提供仍透传给可选付费后端
        r_ap = _submit(c, pid, "tok-approval", n=1, approval_id="ap-123")
        assert r_ap.status_code == 202, r_ap.text
        g_ap = wait_for_generation(c, r_ap.json()["generation_id"])
        assert g_ap["status"] == "succeeded"
        gen_calls = [x for x in fake_dir.calls() if x["kind"] == "gen"]
        assert gen_calls[-1]["approval"] == "ap-123"

        # 参数错误
        r11 = _submit(c, pid, "tok-bad-param", params={"size": "1.5K", "nope": 1})
        assert r11.status_code == 422 and r11.json()["error"]["code"] == "model_param_unknown"
        r12 = _submit(c, pid, "tok-bad-n", n=9)
        assert r12.status_code == 422
        r13 = _submit(c, pid, "tok-edit-no-ref", mode="edit")
        assert r13.status_code == 422


def test_quota_blocks_generation_and_scope(wb, fake_dir):
    with wb.client() as c:
        pid, _ = _prompt(c)
        st = c.get("/api/system/quota").json()
        assert st["enabled"] is False and st["daily_cny"] is None and st["total_cny"] is None
        assert st["blocked"] is False
        for bad in (
            {"enabled": True, "daily_cny": -1, "total_cny": None},
            {"enabled": True, "daily_cny": "abc", "total_cny": None},
            {"enabled": True, "daily_cny": 10**12, "total_cny": None},
            {"enabled": "yes", "daily_cny": None, "total_cny": None},
            {"enabled": True, "daily_cny": True, "total_cny": None},
        ):
            rb = c.put("/api/system/quota", json=bad)
            assert rb.status_code == 422, (bad, rb.text)
            assert rb.json()["error"]["code"] == "quota_invalid"

        # daily cap 0.2：首单预估 0.1531 通过并记账；第二单 0.1531+0.1531 > 0.2 → 409 blocked_quota
        q = c.put("/api/system/quota", json={"enabled": True, "daily_cny": 0.2, "total_cny": None})
        assert q.status_code == 200
        qj = q.json()
        assert qj["enabled"] is True and qj["daily_cny"] == 0.2 and qj["total_cny"] is None
        assert qj["today_remaining_cny"] == 0.2 and qj["total_remaining_cny"] is None
        r1 = _submit(c, pid, "tok-q-1", n=1)
        assert r1.status_code == 202, r1.text
        g1 = wait_for_generation(c, r1.json()["generation_id"])
        assert g1["status"] == "succeeded"
        assert g1["total_cost_cny"] == pytest.approx(0.1531, abs=1e-6)

        st2 = c.get("/api/system/quota").json()
        assert st2["today_used_cny"] == pytest.approx(0.1531, abs=1e-6)
        assert st2["total_used_cny"] == pytest.approx(0.1531, abs=1e-6)
        assert st2["today_remaining_cny"] == pytest.approx(0.0469, abs=1e-4)
        assert st2["total_remaining_cny"] is None

        est = c.post(
            "/api/generations/estimate",
            json={"prompt_id": pid, "model_key": "auto-route", "n": 1, "params": {"size": "1.5K"}},
        ).json()
        assert est["quota"]["today_used_cny"] == pytest.approx(0.1531, abs=1e-6)
        assert est["quota_block"]["scope"] == "daily"

        before = c.get("/api/generations?prompt_id=%d" % pid).json()
        r2 = _submit(c, pid, "tok-q-2", n=1)
        assert r2.status_code == 409
        err = r2.json()["error"]
        assert err["code"] == "blocked_quota"
        assert err["details"]["scope"] == "daily"
        assert err["details"]["used"] == pytest.approx(0.1531, abs=1e-6)
        assert err["details"]["cap"] == 0.2
        assert "今日额度已用完" in err["message"]
        assert "没有提交" in err["message"]
        assert len(c.get("/api/generations?prompt_id=%d" % pid).json()) == len(before)
        assert len([x for x in fake_dir.calls() if x["kind"] == "gen"]) == 1

        # total cap：daily 不限，总额 0.2 → scope=total
        q2 = c.put("/api/system/quota", json={"enabled": True, "daily_cny": None, "total_cny": 0.2})
        assert q2.status_code == 200 and q2.json()["daily_cny"] is None
        r3 = _submit(c, pid, "tok-q-3", n=1)
        assert r3.status_code == 409
        e3 = r3.json()["error"]
        assert e3["code"] == "blocked_quota" and e3["details"]["scope"] == "total"
        assert "总额度已用完" in e3["message"]

        # 关闭限额：只统计、不拦截
        q3 = c.put("/api/system/quota", json={"enabled": False, "daily_cny": 0.2, "total_cny": 0.2})
        assert q3.status_code == 200 and q3.json()["blocked"] is False
        r4 = _submit(c, pid, "tok-q-4", n=1)
        assert r4.status_code == 202, r4.text
        g4 = wait_for_generation(c, r4.json()["generation_id"])
        assert g4["status"] == "succeeded"
        st4 = c.get("/api/system/quota").json()
        assert st4["enabled"] is False
        assert st4["today_used_cny"] == pytest.approx(0.3062, abs=1e-4)
        assert st4["has_usage"] is True


def test_cancel_queued_and_retry_failed(wb, fake_dir):
    with wb.client(start_worker=False) as c0:
        pid, _ = _prompt(c0)
        r = _submit(c0, pid, "tok-cancel-1", n=2)
        gid = r.json()["generation_id"]
        cancel = c0.post("/api/generations/%d/cancel" % gid)
        assert cancel.status_code == 200, cancel.text
        cj = cancel.json()
        assert cj["canceled_items"] == 2
        assert cj["status"] == "canceled"
        gen = c0.get("/api/generations/%d" % gid).json()
        assert gen["status"] == "canceled"
        assert all(it["status"] == "canceled" for it in gen["items"])

    with wb.client() as c:
        pid2, _ = _prompt(c, title="重试")
        fake_dir.set_behavior(exit_code=17, stderr_message="upstream boom")
        r = _submit(c, pid2, "tok-retry-1", n=2)
        gid = r.json()["generation_id"]
        gen = wait_for_generation(c, gid)
        assert gen["status"] == "failed"
        assert len([x for x in fake_dir.calls() if x["kind"] == "gen"]) == 2

        fake_dir.set_behavior(exit_code=0)
        rr = c.post(
            "/api/generations/%d/retry" % gid,
            json={"failed_only": True, "client_token": "tok-retry-2"},
        )
        assert rr.status_code == 202, rr.text
        new_gid = rr.json()["generation_id"]
        assert new_gid != gid
        new_gen = wait_for_generation(c, new_gid)
        assert new_gen["status"] == "succeeded"
        assert new_gen["retry_of_generation_id"] == gid
        assert new_gen["requested_n"] == 2
        assert new_gen["task_key"] != gen["task_key"]
        # 新 task_key 重试成功
        gen_calls = [x for x in fake_dir.calls() if x["kind"] == "gen"]
        assert len(gen_calls) == 4
        assert gen_calls[2]["task_key"] != gen_calls[0]["task_key"]

        # 没有失败项时 retry failed_only → 409
        rr2 = c.post(
            "/api/generations/%d/retry" % new_gid,
            json={"failed_only": True, "client_token": "tok-retry-3"},
        )
        assert rr2.status_code == 409 and rr2.json()["error"]["code"] == "no_failed_items"

        # 列表筛选
        lst = c.get("/api/generations?prompt_id=%d" % pid2).json()
        assert len(lst) == 2
        lst_failed = c.get("/api/generations?prompt_id=%d&status=failed" % pid2).json()
        assert [g["id"] for g in lst_failed] == [gid]
