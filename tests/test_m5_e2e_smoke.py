"""离线全链路冒烟（对应验收门命令）：建提示词 v1 → 存 v2 → diff → fake imagegen 生成 4 张 → 回滚 → 上传图 → mock 反推 → adopt。"""

from __future__ import annotations

import json
import os
from pathlib import Path

from conftest import wait_for_generation, wait_for_run
from testutil import make_png

ORIGINAL = "一只戴红色围巾的橘猫，雨夜霓虹街头，近景，电影感"
V2_TEXT = "一只戴红色围巾的橘猫，老城区巷子，暖色光线，中景，电影感"
I2P_POSITIVE = "雨夜老城区巷子，青石板路，暖黄灯笼，远处雾气中的招牌，电影感"


def test_full_offline_chain(wb, fake_dir, mock_http, monkeypatch):
    png = make_png(24, 18, (200, 120, 40))
    secret = "e2e-dashscope-secret-123"

    def vlm(req):
        body = json.loads(req["body"].decode())
        assert body["model"] == "qwen3-vl-plus"
        text = json.dumps(
            {"description": "雨夜巷子插画", "positive": I2P_POSITIVE, "negative": "", "tags": ["雨夜", "巷子"]},
            ensure_ascii=False,
        )
        return (
            200,
            {"Content-Type": "application/json"},
            {"choices": [{"message": {"role": "assistant", "content": text}}], "usage": {"prompt_tokens": 800, "completion_tokens": 100}},
        )

    mock_http.route("/compatible-mode/v1/chat/completions", vlm)

    with wb.client() as c:
        # 模型与密钥走系统配置页接口：openai_compat 支持反推提示词
        mr = c.post(
            "/api/models",
            json={
                "key": "e2e-caption",
                "display_name": "端到端反推模型",
                "backend_kind": "openai_compat",
                "model_name": "qwen3-vl-plus",
                "enabled": True,
                "capabilities": {"img2prompt": True},
                "params_schema": {"version": 1, "params": []},
                "default_params": {},
                "backend_config": {
                    "base_url": mock_http.url + "/compatible-mode/v1",
                    "max_tokens": 600,
                    "timeout_s": 45,
                    "temperature": 0.1,
                    "cost_cny_per_1k_in": 0.01,
                    "cost_cny_per_1k_out": 0.03,
                },
            },
        )
        assert mr.status_code == 201, mr.text
        sr = c.put("/api/models/e2e-caption/secret", json={"value": secret})
        assert sr.status_code == 200, sr.text
        assert secret not in sr.text
        cap = c.put("/api/capabilities/img2prompt", json={"model_key": "e2e-caption"})
        assert cap.status_code == 200, cap.text
        # 1) 新建提示词 v1
        r = c.post("/api/prompts", json={"title": "雨夜霓虹猫", "tags": ["实验", "近景"], "positive": ORIGINAL, "note": "初稿"})
        assert r.status_code == 201, r.text
        pid = r.json()["prompt"]["id"]
        v1 = r.json()["head_version"]["id"]

        # 2) 保存 v2
        r2 = c.post("/api/prompts/%d/versions" % pid, json={"positive": V2_TEXT, "note": "改中景暖光"})
        assert r2.status_code == 201, r2.text
        v2 = r2.json()["version"]["id"]
        assert r2.json()["version"]["version_no"] == 2

        # 3) diff v1 → v2
        diff = c.get("/api/prompts/%d/diff?from=%d&to=%d" % (pid, v1, v2)).json()
        assert diff["identical"] is False
        assert diff["fields"]["positive"]["stats"]["added_chars"] > 0
        assert diff["fields"]["positive"]["stats"]["removed_chars"] > 0

        # 4) fake imagegen 生成 4 张（共享 task_key、4 次 --n 1）
        g = c.post(
            "/api/generations",
            json={
                "prompt_id": pid,
                "version_id": v2,
                "model_key": "auto-route",
                "n": 4,
                "params": {"size": "1.5K"},
                "client_token": "e2e-gen-1",
            },
        )
        assert g.status_code == 202, g.text
        gid = g.json()["generation_id"]
        gen = wait_for_generation(c, gid)
        assert gen["status"] == "succeeded"
        assert len(gen["items"]) == 4 and all(it["status"] == "succeeded" for it in gen["items"])
        gen_calls = [x for x in fake_dir.calls() if x["kind"] == "gen"]
        assert len(gen_calls) == 4
        assert all(x["n"] == 1 for x in gen_calls)
        assert len({x["task_key"] for x in gen_calls}) == 1
        assert all(x["prompt_content"] == V2_TEXT for x in gen_calls)
        assert gen["total_cost_cny"] > 0
        for it in gen["items"]:
            assert c.get(it["output_url"]).status_code == 200

        # 5) 回滚 head 到 v1（不删 v2）
        rb = c.post("/api/prompts/%d/versions/%d/rollback" % (pid, v1))
        assert rb.status_code == 200
        detail = c.get("/api/prompts/%d" % pid).json()
        assert detail["prompt"]["head_version_id"] == v1
        assert {v["version_no"] for v in detail["versions"]} == {1, 2}
        assert c.get("/api/prompts/%d/versions/%d" % (pid, v2)).json()["positive"] == V2_TEXT

        # 6) 上传图
        up = c.post(
            "/api/uploads",
            files={"file": ("alley.png", png, "image/png")},
            data={"purpose": "img2prompt"},
        )
        assert up.status_code == 201, up.text
        upload_id = up.json()["upload_id"]

        # 7) mock 反推
        run_r = c.post("/api/img2prompt", json={"upload_id": upload_id, "style": "zh_natural"})
        assert run_r.status_code == 202
        run = wait_for_run(c, run_r.json()["run_id"])
        assert run["status"] == "succeeded", run
        assert run["parsed_positive"] == I2P_POSITIVE
        assert run["parsed_tags"] == ["雨夜", "巷子"]

        # 8) adopt 为新提示词 v1
        ad = c.post(
            "/api/img2prompt/%d/adopt" % run["run_id"],
            json={"target": "new", "title": "雨夜巷子（反推）", "tags": ["反推"]},
        )
        assert ad.status_code == 201, ad.text
        new_pid = ad.json()["prompt_id"]
        new_detail = c.get("/api/prompts/%d" % new_pid).json()
        assert new_detail["head_version"]["positive"] == I2P_POSITIVE
        assert new_detail["head_version"]["source"] == "img2prompt"
        assert new_detail["head_version"]["source_ref_id"] == str(run["run_id"])

        # 9) 前端静态资源：`/` 只服务新 SPA（item 472 / O1）；旧深色 SPA 由 T3 下线删除
        idx = c.get("/")
        assert idx.status_code == 200 and "提示词工作台" in idx.text
        assert "quota-bar" not in idx.text and "budget-bar" not in idx.text
        assert "提示词库" not in idx.text and "反推提示词" not in idx.text
        spa_dir = Path(__file__).resolve().parents[1] / "workbench" / "static" / "wb"
        if (spa_dir / "app.js").is_file():
            # T3 已交付新前端：新 SPA 资产可访问，旧 SPA 资产不再提供
            assert c.get("/static/wb/app.js").status_code == 200
            assert c.get("/static/app.js").status_code == 404
            assert c.get("/static/index.html").status_code == 404
        # 页面路径路由一律回 SPA（J3）
        for page in ("/p/1", "/p/1/f/2", "/p/1/f/2/i/3", "/i/9", "/compare", "/search", "/images", "/review", "/usage", "/settings/local", "/config/providers", "/config", "/no-such-page"):
            pg = c.get(page)
            assert pg.status_code == 200 and "提示词工作台" in pg.text, page
        # 未匹配的 /api/* 仍为 404 JSON
        miss = c.get("/api/wb/definitely-not-a-route")
        assert miss.status_code == 404

        # 10) 日志不含 prompt 正文/密钥；审计不含正文
        log_text = (wb.home / "logs" / "workbench.log").read_text(encoding="utf-8")
        for text in (ORIGINAL, V2_TEXT, I2P_POSITIVE, secret):
            assert text not in log_text, "日志泄露: %s" % text[:12]
