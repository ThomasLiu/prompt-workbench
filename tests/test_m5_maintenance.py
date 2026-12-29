"""M5 验收（维护与可选）：gc/export/CLI、comfyui 占位接口与假适配器/端到端、模型连通测试。"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

from conftest import wait_for_generation
from testutil import make_png
from workbench.config import Settings
from workbench.db import connect
from workbench.services import maintenance
from workbench.util import now_dt, now_iso

TOOLS_DIR = Path(__file__).resolve().parents[1]


def _run_cli(args: list[str], wb, env_extra: dict | None = None):
    env = dict(os.environ)
    env["WB_HOME"] = str(wb.home)
    env["WB_DISABLE_KEYCHAIN"] = "1"
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, "-m", "workbench"] + args,
        cwd=str(TOOLS_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_gc_preview_and_apply(wb, fake_dir):
    old_ts = (now_dt() - timedelta(days=40)).isoformat(timespec="seconds")
    with wb.client() as c:
        up_run = c.post("/api/uploads", files={"file": ("a.png", make_png(4, 4, (1, 2, 3)), "image/png")}, data={"purpose": "img2prompt"}).json()
        up_gen = c.post("/api/uploads", files={"file": ("b.png", make_png(5, 5, (4, 5, 6)), "image/png")}, data={"purpose": "edit_ref"}).json()
        up_orphan = c.post("/api/uploads", files={"file": ("c.png", make_png(6, 6, (7, 8, 9)), "image/png")}, data={"purpose": "img2prompt"}).json()
        up_new = c.post("/api/uploads", files={"file": ("d.png", make_png(7, 7, (10, 11, 12)), "image/png")}, data={"purpose": "edit_ref"}).json()
        pid = c.post("/api/prompts", json={"title": "gc", "positive": "p"}).json()["prompt"]["id"]

    conn = connect(Settings.load(overrides={"disable_keychain": True}))
    try:
        # 引用的 run + 引用的 generation 记录
        conn.execute(
            "INSERT INTO img2prompt_runs(upload_id, style, extra_instruction, vlm_key, status, created_at) VALUES (?,?,?,?,?,?)",
            (up_run["upload_id"], "zh_natural", "", "dashscope-qwen-vl", "failed", old_ts),
        )
        conn.execute(
            "INSERT INTO generations(prompt_id, prompt_version_id, model_config_id, model_key, model_snapshot_json, "
            "prompt_positive_snapshot, params_json, ref_upload_ids_json, mode, requested_n, task_key, status, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, 1, 1, "auto-route", "{}", "p", "{}", json.dumps([up_gen["upload_id"]]), "edit", 1, "wb/gc", "failed", now_iso()),
        )
        # 把 3 个上传（A/B/C）改成 40 天前；D 保持现在
        conn.execute("UPDATE uploads SET created_at=? WHERE id IN (?,?,?)", (old_ts, up_run["upload_id"], up_gen["upload_id"], up_orphan["upload_id"]))
        conn.commit()
    finally:
        conn.close()

    settings = Settings.load(overrides={"disable_keychain": True})
    preview = maintenance.gc_preview(settings)
    assert preview["uploads_total"] == 4
    assert preview["orphan_count"] == 1
    orphan_ids = [o["id"] for o in preview["orphans"]]
    assert orphan_ids == [up_orphan["upload_id"]]
    # 新上传不算孤儿
    assert up_new["upload_id"] not in orphan_ids
    # dry-run CLI 不删
    res = _run_cli(["gc", "--dry-run"], wb)
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout)
    assert out["dry_run"] is True and out["orphan_count"] == 1
    assert (wb.home / "uploads" / ("%s.png" % up_orphan["sha256"])).exists()

    res2 = _run_cli(["gc", "--apply"], wb)
    assert res2.returncode == 0, res2.stderr
    out2 = json.loads(res2.stdout)
    assert out2["deleted"] == 1
    assert not (wb.home / "uploads" / ("%s.png" % up_orphan["sha256"])).exists()
    assert (wb.home / "uploads" / ("%s.png" % up_run["sha256"])).exists()
    assert (wb.home / "uploads" / ("%s.png" % up_gen["sha256"])).exists()


def test_cli_migrate_and_export(wb, client):
    # migrate 幂等
    r1 = _run_cli(["migrate"], wb)
    assert r1.returncode == 0, r1.stderr
    assert json.loads(r1.stdout)["applied"] == []
    # 准备数据：提示词 + 带 secret 占位的模型
    pid = client.post("/api/prompts", json={"title": "导出测试", "positive": "提示词正文EXPORT"}).json()["prompt"]["id"]
    client.post(
        "/api/models",
        json={
            "key": "export-model",
            "display_name": "导出模型",
            "backend_kind": "http_json",
            "capabilities": {"modes": ["t2i"], "max_n": 1},
            "params_schema": {"version": 1, "params": [{"key": "size", "type": "size", "default": "1K"}]},
            "default_params": {"size": "1K"},
            "backend_config": {
                "url": "https://example.invalid/gen",
                "method": "POST",
                "headers": {"Authorization": "Bearer {{secret:EXPORT_API_KEY}}"},
                "body_template": {"prompt": "{{positive}}"},
                "response": {"images_path": "data[].url"},
            },
        },
    )
    out_path = wb.tmp / "dump.json"
    r2 = _run_cli(["export", "--out", str(out_path)], wb)
    assert r2.returncode == 0, r2.stderr
    out = json.loads(r2.stdout)
    assert out["out"] == str(out_path)
    assert out_path.stat().st_mode & 0o777 == 0o600
    dump = json.loads(out_path.read_text(encoding="utf-8"))
    tables = dump["tables"]
    assert any(p["id"] == pid and p["title"] == "导出测试" for p in tables["prompts"])
    assert len(tables["prompt_versions"]) >= 1
    mdl = [m for m in tables["model_configs"] if m["key"] == "export-model"][0]
    bc = json.loads(mdl["backend_config_json"])
    assert bc["headers"]["Authorization"] == "Bearer {{secret:EXPORT_API_KEY}}"
    assert "secret:" in mdl["backend_config_json"]
    # 导出内容不包含上传/产物二进制
    text = out_path.read_text(encoding="utf-8")
    assert "\x89PNG" not in text and "\u0089PNG" not in text
    assert "data:image" not in text
    assert "iVBORw0KGgo" not in text


def test_comfyui_render_workflow_and_fake_adapter():
    from workbench.backends.comfyui import FakeComfyUIAdapter, render_workflow

    template = {
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "placeholder"}},
        "3": {"class_type": "KSampler", "inputs": {"steps": 10, "seed": 0}},
    }
    node_map = {
        "6": {"inputs": {"text": "{{positive}}"}},
        "3": {"inputs": {"steps": "{{param.steps}}", "seed": "{{param.seed}}"}},
    }
    wf = render_workflow(template, node_map, params={"steps": 30, "seed": 42}, positive="一只猫", negative="")
    assert wf["6"]["inputs"]["text"] == "一只猫"
    assert wf["3"]["inputs"]["steps"] == 30 and wf["3"]["inputs"]["seed"] == 42
    # 原模板未被改动（深拷贝）
    assert template["6"]["inputs"]["text"] == "placeholder"
    assert template["3"]["inputs"]["steps"] == 10

    png = make_png(8, 8)
    fake = FakeComfyUIAdapter(png)
    model_cfg = {
        "key": "fake-comfy",
        "model_name": "comfy-model",
        "backend_kind": "comfyui",
        "backend_config": {"workflow_template": template, "node_map": node_map},
    }
    res = fake.execute(model_cfg, params={"steps": 15, "seed": 7}, positive="橘猫", negative="")
    assert res["ok"] is True and res["images"] == [png] and res["cost_cny"] == 0.0
    assert fake.submitted[0]["workflow"]["6"]["inputs"]["text"] == "橘猫"
    assert fake.submitted[0]["workflow"]["3"]["inputs"]["steps"] == 15
    assert fake.object_info()["KSampler"]


def test_comfyui_adapter_over_mock_http_and_api_end_to_end(client, mock_http):
    png = make_png(16, 16, (30, 60, 90))
    calls = {"prompt": []}

    def on_prompt(req):
        body = json.loads(req["body"].decode())
        calls["prompt"].append(body)
        return 200, {}, {"prompt_id": "p-123"}

    mock_http.route("/prompt", on_prompt)
    mock_http.route("/history/p-123", lambda req: (200, {}, {"p-123": {"outputs": {"9": {"images": [{"filename": "out.png", "subfolder": "", "type": "output"}]}}}}))
    mock_http.route("/view", lambda req: (200, {"Content-Type": "image/png"}, png))
    mock_http.route("/object_info", lambda req: (200, {}, {"KSampler": {"input": {"required": {}}}}))

    from workbench.backends.comfyui import ComfyUIAdapter

    adapter = ComfyUIAdapter(mock_http.url, timeout_s=5)
    pid = adapter.submit({"1": {"inputs": {}}})
    assert pid == "p-123"
    imgs = adapter.poll(pid, timeout_s=2, interval_s=0.05)
    assert imgs[0]["filename"] == "out.png"
    assert adapter.fetch_image(imgs[0]) == png
    assert "KSampler" in adapter.object_info()

    # 通过 API 新建 comfyui 模型并生成 1 张（不改代码）
    model_payload = {
        "key": "local-comfy",
        "display_name": "ComfyUI（占位测试）",
        "backend_kind": "comfyui",
        "enabled": True,
        "is_default": False,
        "capabilities": {"modes": ["t2i"], "max_n": 2, "supports_negative": False, "supports_refs": False, "max_refs": 0},
        "params_schema": {
            "version": 1,
            "groups": [{"id": "basic", "label": "基础", "params": ["steps", "n"]}],
            "params": [
                {"key": "steps", "label": "步数", "type": "integer", "min": 1, "max": 50, "default": 20},
                {"key": "n", "label": "张数", "type": "integer", "min": 1, "max": 2, "default": 1},
            ],
            "raw_passthrough": {"enabled": False},
        },
        "default_params": {"steps": 20, "n": 1},
        "backend_config": {
            "kind": "comfyui",
            "base_url": mock_http.url,
            "timeout_s": 5,
            "poll_timeout_s": 3,
            "workflow_template": {
                "6": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
                "3": {"class_type": "KSampler", "inputs": {"steps": 10, "seed": 0}},
            },
            "node_map": {
                "6": {"inputs": {"text": "{{positive}}"}},
                "3": {"inputs": {"steps": "{{param.steps}}"}},
            },
        },
    }
    r = client.post("/api/models", json=model_payload)
    assert r.status_code == 201, r.text
    test_res = client.post("/api/models/local-comfy/test")
    assert test_res.status_code == 200 and test_res.json()["ok"] is True

    pid_prompt = client.post("/api/prompts", json={"title": "comfy", "positive": "赛博朋克猫"}).json()["prompt"]["id"]
    sub = client.post(
        "/api/generations",
        json={
            "prompt_id": pid_prompt,
            "model_key": "local-comfy",
            "n": 1,
            "params": {"steps": 30},
            "client_token": "tok-comfy-1",
        },
    )
    assert sub.status_code == 202, sub.text
    gid = sub.json()["generation_id"]
    gen = wait_for_generation(client, gid, timeout=10)
    assert gen["status"] == "succeeded", gen
    it = gen["items"][0]
    assert it["status"] == "succeeded"
    assert it["mime"] == "image/png" and it["cost_cny"] == 0.0
    img = client.get(it["output_url"])
    assert img.status_code == 200 and img.content == png
    # 工作流模板替换正确
    assert calls["prompt"], "mock /prompt 未被调用"
    wf = calls["prompt"][-1]["prompt"]
    assert wf["6"]["inputs"]["text"] == "赛博朋克猫"
    assert wf["3"]["inputs"]["steps"] == 30


def test_model_test_endpoint_paid_probe(client, fake_dir):
    r = client.post("/api/models/auto-route/test")
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True and j["exit_code"] == 0
    probes = [c for c in fake_dir.calls() if c.get("sub") == "probe"]
    assert len(probes) == 1 and probes[0]["bot"] == "bot-12"

    fake_dir.set_behavior(probe_exit=16, probe_message="seedream 硬停中（fake）")
    r2 = client.post("/api/models/auto-route/test")
    assert r2.status_code == 200
    j2 = r2.json()
    assert j2["ok"] is False and j2["exit_code"] == 16
    assert "硬停" in json.dumps(j2["detail"], ensure_ascii=False)
