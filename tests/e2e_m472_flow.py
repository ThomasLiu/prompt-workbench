#!/usr/bin/env python3
"""事项 472 端到端集成脚本（T4）：真实 uvicorn 临时实例 + 临时 WB_HOME + 本地假服务商 + mock 助手投递。

运行（不入 pytest 收集）：
    cd <repo> && .venv/bin/python tests/e2e_m472_flow.py

约定：
- 只用 /tmp/item472-e2e-home 与临时空闲端口（默认 18771），不触碰 8765 与 ~/.config/prompt-workbench；
- 不接真实服务商、不配真实密钥、不花钱：服务商为本机 127.0.0.1 假 HTTP 服务（tests/fake_provider_server.py），
  助手投递走 MockDelivery（config.json 的 assistant_delivery_backend=mock）。
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
for p in (str(ROOT), str(TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from fake_provider_server import TEST_API_KEY, setup_provider_server  # noqa: E402
from mock_http import MockHTTPServer  # noqa: E402
from testutil import make_png  # noqa: E402
import wb_helpers as H  # noqa: E402

HOME = Path(os.environ.get("E2E_WB_HOME", "/tmp/item472-e2e-home"))
DEFAULT_PORT = int(os.environ.get("E2E_PORT", "18771"))
REMOTE_A = "doubao-seedream-5-5-261028"
REMOTE_B = "flux-1-schnell"
REMOTE_U = "qwen-image"
REMOTE_FAIL = "gpt-image-1"
FULL_CAPS = {"modes": ["t2i"], "max_n": 4, "supports_seed": True, "supports_negative": True, "sizes": ["1K", "2K"]}
STEPS: list[str] = []


def step(name: str) -> None:
    STEPS.append(name)
    print("[E2E] %s" % name, flush=True)


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError("E2E 断言失败：%s" % msg)


def free_port(preferred: int) -> int:
    for port in (preferred,):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", port))
            s.close()
            return port
        except OSError:
            pass
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def start_server(port: int) -> subprocess.Popen:
    env = dict(os.environ)
    env["WB_HOME"] = str(HOME)
    env["WB_DISABLE_KEYCHAIN"] = "1"
    env["PYTHONPATH"] = str(ROOT)
    proc = subprocess.Popen(
        [sys.executable, "-m", "workbench", "serve", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 20.0
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("服务进程启动即退出（exit=%s）" % proc.returncode)
        try:
            r = httpx.get("http://127.0.0.1:%d/api/health" % port, timeout=1.0)
            if r.status_code == 200:
                return proc
        except Exception:
            pass
        time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("等待服务就绪超时")


def stop_server(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=8)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def client_for(port: int) -> httpx.Client:
    return httpx.Client(
        base_url="http://127.0.0.1:%d" % port,
        headers={"X-WB-Request": "1"},
        timeout=30.0,
    )


def overlay_b64(w: int = 12, h: int = 12) -> str:
    return base64.b64encode(make_png(w, h, (240, 40, 40))).decode("ascii")


def snap_session(c: httpx.Client, ctx: dict) -> dict:
    pid, fid = ctx["pid"], ctx["fid"]
    iid = ctx["img_a"]
    return {
        "projects": c.get("/api/wb/projects").json(),
        "project": c.get("/api/wb/projects/%d" % pid).json(),
        "folder": c.get("/api/wb/folders/%d" % fid).json(),
        "messages": c.get("/api/wb/folders/%d/messages" % fid).json(),
        "drafts": c.get("/api/wb/folders/%d/drafts" % fid).json(),
        "versions": c.get("/api/wb/folders/%d/versions" % fid).json(),
        "groups": c.get("/api/wb/folders/%d/generation-groups" % fid).json(),
        "group1": c.get("/api/wb/generation-groups/%d" % ctx["group1"]).json(),
        "image": c.get("/api/wb/images/%d" % iid).json(),
        "annotations": c.get("/api/wb/images/%d/annotations" % iid).json(),
        "finalized": c.get("/api/wb/folders/%d/finalized" % fid).json(),
        "settings": c.get("/api/wb/settings").json(),
        "providers": c.get("/api/wb/providers").json(),
        "models": c.get("/api/wb/models").json(),
        "defaults": c.get("/api/wb/folders/%d/generation-defaults" % fid).json(),
        "ledger": c.get("/api/wb/usage/ledger?limit=200").json(),
        "summary": c.get("/api/wb/usage/summary").json(),
        "pending": c.get("/api/wb/review/pending").json(),
        "review_request": c.get("/api/wb/review-requests/%d" % ctx["rr1"]).json(),
    }


def main() -> int:
    if HOME.exists():
        shutil.rmtree(HOME)
    HOME.mkdir(parents=True, mode=0o700)
    os.chmod(HOME, 0o700)
    cfg = {
        "assistant_delivery_backend": "mock",
        "assistant_delivery_mock_result": "ok",
        "assistant_delivery_timeout_s": 1.0,
        "provider_http_timeout_s": 3.0,
        "overlay_max_bytes": 10 * 1024 * 1024,
        "disable_keychain": True,
        "throttle_min_interval_s": 0.0,
    }
    (HOME / "config.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    port = free_port(DEFAULT_PORT)
    fake = MockHTTPServer()
    ctrl = setup_provider_server(
        fake,
        api_key=TEST_API_KEY,
        models=[
            {"id": REMOTE_A, "unit_price_cents": 12},
            {"id": REMOTE_B, "unit_price_cents": 20},
            {"id": REMOTE_U},
            {"id": REMOTE_FAIL, "unit_price_cents": 30},
        ],
        fail_models=[REMOTE_FAIL],
    )
    proc = None
    sentinel_texts: list[str] = []
    try:
        proc = start_server(port)
        c = client_for(port)
        try:
            # ------------------------------------------------------------ 页面路由 / 静态
            step("页面路由与静态资产（J1–J6）")
            root = c.get("/")
            check(root.status_code == 200 and "提示词工作台" in root.text, "/ 返回新 SPA")
            check("/static/wb/app.js" in root.text, "新 SPA 引用 /static/wb/app.js")
            check("quota-bar" not in root.text and "额度" not in root.text, "页面无旧额度元素")
            appjs = c.get("/static/wb/app.js")
            check(appjs.status_code == 200 and "static/wb" in str(appjs.url), "/static/wb/app.js 200")
            check(c.get("/static/app.js").status_code == 404, "旧静态文件已下线（/static/app.js 404）")
            for page in (
                "/p/1", "/p/1/f/1", "/p/1/f/1/i/1", "/i/1", "/compare?images=1,2", "/search", "/images",
                "/review", "/usage", "/settings/local", "/config/providers", "/config", "/no-such-page",
            ):
                pr = c.get(page)
                check(pr.status_code == 200 and "text/html" in pr.headers.get("content-type", ""), "页面回退 " + page)
            check(c.get("/api/wb/definitely-missing").status_code == 404, "未知 /api/wb 路由 404")
            check(c.get("/api/system/quota").status_code == 404, "旧额度路由已删除")

            # ------------------------------------------------------------ 本机设置（对话助手 / 定稿授权）
            step("本机设置：对话助手与定稿授权 none/list/all + 历史")
            check(c.get("/api/wb/settings").json()["chat_assistant"]["name"] is None, "初始未设置对话助手")
            r = c.put("/api/wb/settings/chat-assistant", json={"name": "管家"})
            check(r.status_code == 200 and r.json()["changed"] is True, "设置对话助手")
            g_hist_actions: list[str] = []
            for mode, bots in (("list", ["助手甲"]), ("all", None), ("list", ["助手甲"]), ("none", None)):
                payload = {"mode": mode}
                if bots is not None:
                    payload["bots"] = bots
                gr = c.put("/api/wb/settings/finalize-grants", json=payload)
                check(gr.status_code == 200, "设置定稿授权 %s" % mode)
            st = c.get("/api/wb/settings").json()
            check(st["chat_assistant"]["name"] == "管家", "settings.chat_assistant")
            check(st["finalize_grants"]["mode"] == "none" and st["finalize_grants"]["bots"] == ["助手甲"], "O8 名单保留")
            g_hist_actions = [h["action"] for h in st["history"]]
            for act in ("set_assistant", "grant_bot", "grant_all", "revoke_all", "set_mode_none"):
                check(act in g_hist_actions, "授权历史含 %s" % act)

            # ------------------------------------------------------------ 服务商（mock /models 探针 + 候选入库 + key 只入不返）
            step("服务商与模型：模板/保存并测试并拉取/候选入库/启停/重测/key 只入不返")
            tpl = c.get("/api/wb/providers/templates").json()["templates"]
            check({t["id"] for t in tpl} == {"volcengine", "minimax", "openai_compat"}, "3 个服务商模板")
            check(all(t["verified"] is False for t in tpl), "模板标注 verified:false")

            def make_provider(name: str, remote: str, caps=None, display=None):
                rr = c.post(
                    "/api/wb/providers",
                    json={"template": "openai_compat", "name": name, "base_url": fake.url, "api_key": TEST_API_KEY},
                )
                sentinel_texts.append(rr.text)
                check(rr.status_code == 201, "创建服务商 " + name)
                pj = rr.json()
                check(pj["test"]["status"] == "ok" and pj["pull"]["ok"] is True, "保存即测试并拉取 " + name)
                check(pj["provider"]["secret"]["configured"] is True, "key 已配置 " + name)
                check(TEST_API_KEY not in rr.text, "响应不含明文 key")
                pid = pj["provider"]["id"]
                sel = {"remote_id": remote}
                if caps is not None:
                    sel["capabilities"] = caps
                if display is not None:
                    sel["display_name"] = display
                imp = c.post("/api/wb/providers/%d/models" % pid, json={"selections": [sel]})
                check(imp.status_code == 200 and imp.json()["created"], "候选入库 %s/%s" % (name, remote))
                return pid, imp.json()["created"][0]

            pid_a, m_a = make_provider("E2E-A", REMOTE_A, FULL_CAPS, "E2E Seedream")
            key_a = m_a["key"]
            check(key_a == "p%d-doubao-seedream-5-5-261028" % pid_a, "模型 key 规则")
            check(m_a["unit_price_cents"] == 12 and m_a["price_source"] == "provider_metadata", "元数据带价")
            check(m_a["price_display"] == "¥0.12 / 张", "price_display")
            pid_b, m_b = make_provider("E2E-B", REMOTE_B, FULL_CAPS, "E2E Flux")
            key_b = m_b["key"]
            check(m_b["unit_price_cents"] == 20, "B 元数据带价")
            pid_u, m_u = make_provider("E2E-U", REMOTE_U)
            key_u = m_u["key"]
            check(m_u["unit_price_cents"] is None and m_u["price_display"] == "无单价记录", "无单价记录")
            pid_fail, m_fail = make_provider("E2E-FAIL", REMOTE_FAIL)
            key_fail = m_fail["key"]
            # 候选默认只列生图/改图；未勾选不入库
            cands = c.get("/api/wb/providers/%d/candidates" % pid_a).json()
            check(cands["source"] == "auto" and all(x["kind"] == "image" for x in cands["candidates"]), "候选默认为生图类")
            check(
                {x["remote_id"]: x["already_imported"] for x in cands["candidates"]}[REMOTE_A] is True,
                "候选已导入标记",
            )
            # 密钥生命周期（DEF-01 / AC-99）：清除 → 未配置；同一服务商 PUT /key（可带 base_url）恢复；不产生重复 provider
            providers_before = len(c.get("/api/wb/providers").json()["providers"])
            dk = c.delete("/api/wb/providers/%d/key" % pid_a)
            check(dk.status_code == 200 and dk.json()["secret"] == {"configured": False, "masked_tail": None}, "清除 key")
            check(key_a not in [m["key"] for m in c.get("/api/wb/models").json()["models"]], "清除 key 后模型不列")
            check(c.get("/api/wb/providers").text.count(TEST_API_KEY) == 0, "服务商列表不含明文 key")
            check(len(c.get("/api/wb/providers").json()["providers"]) == providers_before, "清除 key 不新增/删除 provider")
            # 模拟 UI 未配置卡 [配置 API key]：同一 provider 的 PUT /key（携带当前 base_url）
            pk = c.put("/api/wb/providers/%d/key" % pid_a, json={"api_key": TEST_API_KEY, "base_url": fake.url, "run_test_pull": True})
            sentinel_texts.append(pk.text)
            check(pk.status_code == 200 and pk.json()["test"]["status"] == "ok", "恢复 key 并测试（同一服务商 PUT /key）")
            check(key_a in [m["key"] for m in c.get("/api/wb/models").json()["models"]], "恢复 key 后模型可用")
            check(len(c.get("/api/wb/providers").json()["providers"]) == providers_before, "重配 key 不产生重复 provider")
            # 失败重试带新 base_url 生效：先提交错误 base_url → 测试失败；再带正确 base_url 重试 → 成功并回写
            bad_base = fake.url + "/badpath"
            pk_bad = c.put("/api/wb/providers/%d/key" % pid_a, json={"api_key": TEST_API_KEY, "base_url": bad_base, "run_test_pull": True})
            check(pk_bad.status_code == 200 and pk_bad.json()["test"]["status"] == "failed", "错误 base_url 测试失败")
            check(c.get("/api/wb/providers").json()["providers"][0]["base_url"] == bad_base, "失败时 base_url 已记录")
            pk_retry = c.put("/api/wb/providers/%d/key" % pid_a, json={"api_key": TEST_API_KEY, "base_url": fake.url, "run_test_pull": True})
            check(pk_retry.status_code == 200 and pk_retry.json()["test"]["status"] == "ok", "带正确 base_url 重试成功")
            check(c.get("/api/wb/providers").json()["providers"][0]["base_url"] == fake.url, "重试后 base_url 回写")
            check(len(c.get("/api/wb/providers").json()["providers"]) == providers_before, "失败重试不产生重复 provider")
            # 再次清除/重配可重复
            check(c.delete("/api/wb/providers/%d/key" % pid_a).status_code == 200, "再次清除 key")
            pk2 = c.put("/api/wb/providers/%d/key" % pid_a, json={"api_key": TEST_API_KEY, "base_url": fake.url, "run_test_pull": True})
            check(pk2.status_code == 200 and pk2.json()["test"]["status"] == "ok", "再次重配成功")
            check(len(c.get("/api/wb/providers").json()["providers"]) == providers_before, "重复重配不新增 provider")
            # 停用/启用
            check(c.post("/api/wb/models/%s/enable" % key_u, json={"enabled": False}).status_code == 200, "停用模型")
            check(key_u not in [m["key"] for m in c.get("/api/wb/models").json()["models"]], "停用后不列")
            check(c.post("/api/wb/models/%s/enable" % key_u, json={"enabled": True}).status_code == 200, "启用模型")
            check(key_u in [m["key"] for m in c.get("/api/wb/models").json()["models"]], "启用后列出")
            t_model = c.post("/api/wb/models/%s/test" % key_a)
            check(t_model.status_code == 200 and t_model.json()["status"] == "ok", "模型重新测试")

            # ------------------------------------------------------------ 项目/文件夹
            step("项目与文件夹：新建/改名/查找/计数")
            proj = c.post("/api/wb/projects", json={"name": "E2E 通用项目"})
            check(proj.status_code == 201, "新建项目")
            pid = proj.json()["project"]["id"]
            fol = c.post("/api/wb/projects/%d/folders" % pid, json={"name": "E2E 文件夹"})
            check(fol.status_code == 201, "新建文件夹")
            fid = fol.json()["folder"]["id"]
            check(c.post("/api/wb/projects", json={"name": "E2E 通用项目"}).status_code == 409, "同名项目 409")
            check(c.post("/api/wb/projects/%d/folders" % pid, json={"name": "E2E 文件夹"}).status_code == 409, "同名文件夹 409")
            check(c.post("/api/wb/projects", json={"name": "  "}).json()["error"]["code"] == "name_invalid", "空白名 422")
            found = c.get("/api/wb/projects/%d/folders?name=E2E 文件夹" % pid).json()["items"]
            check(len(found) == 1 and found[0]["id"] == fid, "按名查找文件夹")
            # 第二个文件夹（跨文件夹对比/评审核对）
            fid2 = c.post("/api/wb/projects/%d/folders" % pid, json={"name": "E2E 文件夹二"}).json()["folder"]["id"]

            # ------------------------------------------------------------ 对话：mock 助手回帖 + 草稿
            step("对话：主人消息（mock 投递 delivered）/助手回帖/草稿卡片/编辑/敲定 v1")
            m_owner = H.owner_post_message(c, fid, "请帮我写一条提示词：橘猫，雨夜霓虹街头", token="e2e-msg-1")
            check(m_owner.status_code == 201, "主人发消息")
            msg_owner = m_owner.json()["message"]
            check(msg_owner["delivery_status"] == "delivered" and msg_owner["delivered_at"], "MockDelivery delivered")
            reply = H.assistant_post(
                c, fid, "管家", body="收到，我来写一版草稿",
                draft={"positive": "E2E 草稿初版：一只戴红色围巾的橘猫，雨夜霓虹街头", "negative": "模糊，低清", "note": "初稿"},
                token="e2e-asst-1",
            )
            check(reply.status_code == 201 and reply.json()["draft"]["status"] == "draft", "助手回帖带草稿")
            draft = reply.json()["draft"]
            # 编辑草稿 → 以编辑后文本敲定 v1
            patched = c.patch(
                "/api/wb/drafts/%d" % draft["id"],
                json={"positive": "E2E 通用提示词 v1：一只戴红色围巾的橘猫，雨夜霓虹街头，近景，电影感", "note": "主人编辑"},
            )
            check(patched.status_code == 200 and patched.json()["draft"]["editor_name"] == "主人", "主人编辑草稿")
            fr = c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": draft["id"]})
            check(fr.status_code == 201 and fr.json()["version"]["version_no"] == 1, "敲定 v1")
            v1 = fr.json()["version"]
            check(v1["positive"].startswith("E2E 通用提示词 v1") and v1["negative"] == "模糊，低清", "v1 文本")
            check(c.get("/api/wb/folders/%d/versions/current" % fid).json()["version"]["id"] == v1["id"], "当前版本 v1")
            check(len(c.get("/api/wb/folders/%d/messages" % fid).json()["items"]) >= 2, "对话记录含主人+助手")
            check(c.get("/api/wb/folders/%d" % fid).json()["folder"]["chat_assistant_name"] == "管家", "文件夹显示工作台助手")

            # ------------------------------------------------------------ 预估 + 多模型多张生成（含部分失败/无单价）
            step("预估 + 多模型多张生成（含部分失败/无单价/默认沿用记忆）")
            items = [
                {"model_key": key_a, "n": 2, "params": {"size": "2K", "seed": 12345}},
                {"model_key": key_b, "n": 2, "params": {"size": "1K"}},
                {"model_key": key_u, "n": 1},
                {"model_key": key_fail, "n": 1},
            ]
            est = c.post(
                "/api/wb/folders/%d/generations/estimate" % fid,
                json={"items": items, "prompt_source": "finalized", "version_id": v1["id"]},
            )
            check(est.status_code == 200, "预估 200")
            ej = est.json()
            check(ej["total_count"] == 6, "预估张数 6")
            check(ej["est_total_cents"] == 12 * 2 + 20 * 2 + 30, "预估金额=Σ单价×张数（无单价不计入）")
            check(ej["unpriced_count"] == 1 and any("无单价" in w for w in ej["warnings"]), "无单价提示")
            sub = H.submit_group(c, fid, items, token="e2e-group-1", version_id=v1["id"])
            check(sub.status_code == 202, "提交生成组 202")
            group1 = sub.json()["group"]["id"]
            ctrl.fail_models.add(REMOTE_FAIL)  # 已在 server 端配置；断言部分失败
            H.wait_group(c, group1, timeout=30.0)
            gd = H.group_detail(c, group1)
            g = gd["group"]
            check(g["status"] == "partial", "组状态 partial（FAIL 批次失败，其余成功）")
            check(g["requested_n"] == 6 and g["succeeded_n"] == 5, "组张数 6/成功 5")
            check(g["amount_cents"] == 64, "组金额 24+40=64（失败 0，无单价不计）")
            models_by_key = {m["model_key"]: m for m in g["models"]}
            check(models_by_key[key_fail]["status"] == "failed" and models_by_key[key_fail]["amount_cents"] == 0, "失败批次 0 元")
            check(models_by_key[key_u]["amount_cents"] is None and models_by_key[key_u]["unpriced"] is True, "无单价批次")
            check(models_by_key[key_a]["amount_cents"] == 24 and models_by_key[key_b]["amount_cents"] == 40, "成功批次金额")
            # 默认沿用记忆：提交成功即记忆
            defaults = c.get("/api/wb/folders/%d/generation-defaults" % fid).json()
            check(defaults["source"] == "folder" and [x["model_key"] for x in defaults["items"]] == [key_a, key_b, key_u, key_fail], "默认沿用记忆")
            panel = c.get("/api/wb/folders/%d/generation-panel" % fid).json()
            check(panel["default_selection"]["items"] == defaults["items"] and panel["can_generate"]["ok"] is True, "面板默认沿用")
            # 按批次取图
            batches = {b["generation"]["model_key"]: b for b in gd["batches"]}
            img_a = batches[key_a]["items"][0]["id"]
            img_a2 = batches[key_a]["items"][1]["id"]
            img_b = batches[key_b]["items"][0]["id"]
            img_fail = batches[key_fail]["items"][0]["id"]
            check(len(batches[key_a]["items"]) == 2 and len(batches[key_b]["items"]) == 2, "多张")
            # 失败图：可看记录，操作被禁用
            dfail = c.get("/api/wb/images/%d" % img_fail).json()["image"]
            check(dfail["status"] == "failed" and dfail["actions_allowed"]["finalize"] is False, "失败图禁用操作")
            # F-01：失败原因可读中文（服务商返回原文），不含 dict repr / http_json 黑话
            emsg_fail = dfail["batch"]["error_message"] or ""
            check("服务商返回错误：model rejected: gpt-image-1" in emsg_fail, "失败原因可读中文")
            check("{" not in emsg_fail and "}" not in emsg_fail and "http_json" not in emsg_fail, "失败原因无技术黑话")
            check("失败或取消" in (dfail["batch"]["amount_formula"] or ""), "失败图金额公式口径可读")
            check(c.get("/api/wb/images/%d/file" % img_fail).status_code == 404, "失败图无产物")
            check(c.put("/api/wb/images/%d/good" % img_fail, json={"good": True}).status_code == 409, "失败图不能标记")

            # ------------------------------------------------------------ 图片详情（API 参数逐项/未记录）
            step("图片详情：必显字段/API 参数逐项照实（未记录）/价格与流水一致")
            det = c.get("/api/wb/images/%d" % img_a).json()["image"]
            for key in ("prompt", "model", "group", "batch", "api_params", "origin", "annotations", "review_request_refs", "actions_allowed", "file"):
                check(key in det, "详情字段 " + key)
            check(det["prompt"]["source"] == "finalized" and det["prompt"]["version_no"] == 1, "详情提示词 v1 快照")
            check(det["prompt"]["positive"].startswith("E2E 通用提示词 v1"), "详情提示词全文")
            check(det["batch"]["unit_price_cents"] == 12 and det["batch"]["amount_cents"] == 24, "详情价格=流水")
            check("¥0.24" in det["batch"]["amount_formula"] or "0.24" in det["batch"]["amount_formula"], "金额公式/口径")
            check(det["api_params"]["amount_formula"] == det["batch"]["amount_formula"], "F07 详情 api_params 下发金额公式")
            g_det = c.get("/api/wb/generations/%d" % det["generation_id"]).json()["generation"]
            check(g_det["api_params"]["amount_formula"] == det["batch"]["amount_formula"], "F07 批次详情 api_params 下发金额公式")
            check(g_det["amount_formula"] == det["batch"]["amount_formula"], "F07 批次详情顶层金额公式一致")
            check(det["actions_allowed"]["review_request"] is False, "F02 主人 actions_allowed.review_request=false")
            ap = det["api_params"]
            check(ap["recorded"]["size"] == "2K" and ap["recorded"]["seed"] == 12345, "recorded 参数")
            check(ap["recorded"]["n"] == 2 and ap["recorded"]["mode"] == "t2i", "recorded n/mode")
            check(ap["recorded"]["negative_prompt"] == "模糊，低清", "recorded negative_prompt")
            check(ap["recorded"]["model"] == REMOTE_A, "recorded model")
            keys_fixed = [it["key"] for it in ap["items"]][:5]
            check(keys_fixed == ["size", "n", "seed", "negative_prompt", "ref_image"], "固定 5 项先列")
            byk = {it["key"]: it for it in ap["items"]}
            check(byk["ref_image"]["recorded"] is False and byk["ref_image"]["display"] == "未记录", "未记录照实显示")
            check("ref_image" in ap["not_recorded"], "not_recorded 含 ref_image")
            check(c.get("/api/wb/images/%d/file" % img_a).status_code == 200, "原图可读")
            check(c.get("/api/wb/images/%d" % img_a).json()["image"]["direct_url"] == "/p/%d/f/%d/i/%d" % (pid, fid, img_a), "直达 URL")

            # ------------------------------------------------------------ 批注 CRUD
            step("批注：rect/path 创建/编辑/删除/seq 递增不复用/归一化坐标")
            ann1 = H.create_annotation(c, img_a, "领带不像它，希望更稳重")
            ann2 = H.create_annotation(c, img_a, "背景再暖一点", shape="path")
            check(ann1["seq"] == 1 and ann2["seq"] == 2, "seq 1,2")
            pa = c.patch("/api/wb/annotations/%d" % ann2["id"], json={"text": "背景再暖一点（已改）", "geometry": {"points": [[0.1, 0.2], [0.4, 0.5]]}})
            check(pa.status_code == 200 and pa.json()["annotation"]["text"] == "背景再暖一点（已改）", "批注编辑")
            check(c.patch("/api/wb/annotations/%d" % ann2["id"], json={"text": ""}).status_code == 422, "空批注文字 422")
            check(c.post("/api/wb/images/%d/annotations" % img_a, json={"shape": "rect", "geometry": {"x": 0.9, "y": 0.1, "w": 0.3, "h": 0.1}, "text": "越界"}).status_code == 422, "越界坐标 422")
            dl = c.delete("/api/wb/annotations/%d" % ann2["id"])
            check(dl.status_code == 200 and dl.json()["deleted"] is True, "批注删除")
            ann3 = H.create_annotation(c, img_a, "光线更柔和")
            check(ann3["seq"] == 3, "seq 不复用（删除后新批注 seq=3）")
            alist = c.get("/api/wb/images/%d/annotations" % img_a).json()["items"]
            check([a["seq"] for a in alist] == [1, 3], "批注按 seq 排序")

            # ------------------------------------------------------------ 评审请求（单图 + 对比多图）
            step("评审请求：单图结构化 payload + overlay；对比多图（跨文件夹）汇总")
            orig_sha = c.get("/api/wb/images/%d/file" % img_a).content
            rr = c.post(
                "/api/wb/review-requests",
                json={
                    "images": [
                        {
                            "image_id": img_a,
                            "annotation_ids": [ann1["id"], ann3["id"]],
                            "overlay_preview_png_base64": overlay_b64(16, 10),
                            "overlay_width": 16,
                            "overlay_height": 10,
                        }
                    ]
                },
            )
            check(rr.status_code == 201, "单图评审请求")
            rr1 = rr.json()["review_request"]
            check(rr.json()["message"]["kind"] == "review_request" and rr.json()["message"]["delivery_status"] == "delivered", "评审消息投递")
            check(rr.json()["message"]["body"] == "已选择 1 张图、2 条批注，请优化提示词", "评审消息文案")
            rj = c.get("/api/wb/review-requests/%d" % rr1["id"]).json()["review_request"]
            check(rj["image_count"] == 1 and rj["annotation_count"] == 2, "评审请求计数")
            rimg = rj["images"][0]
            check(rimg["seq"] == 1 and rimg["image_id"] == img_a, "ReviewImage seq")
            check(rimg["prompt"]["positive"].startswith("E2E 通用提示词 v1"), "ReviewImage 提示词快照")
            check([a["seq"] for a in rimg["annotations"]] == [1, 3], "ReviewImage 批注序号")
            check(rimg["annotations"][0]["text"] == "领带不像它，希望更稳重", "ReviewImage 批注文字")
            check(rimg["annotations"][0]["geometry"] == {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.25}, "ReviewImage 归一化坐标")
            ov = c.get(rimg["overlay_url"])
            check(ov.status_code == 200 and ov.content == base64.b64decode(overlay_b64(16, 10)), "overlay 字节")
            check(ov.content != orig_sha and c.get("/api/wb/images/%d/file" % img_a).content == orig_sha, "原图不变、叠加图另存")
            check(
                rimg["overlay"]["sha256"] == hashlib.sha256(base64.b64decode(overlay_b64(16, 10))).hexdigest()
                and rimg["overlay"]["width"] == 16 and rimg["overlay"]["height"] == 10,
                "overlay 元信息（sha256/宽高）",
            )
            # 第二个文件夹：建版本 + 生成 1 张（使用 B），用于跨文件夹对比/评审落点
            H.assistant_post(c, fid2, "管家", body="二文件夹草稿", draft={"positive": "E2E 文件夹二提示词", "negative": ""}, token="e2e-f2-draft")
            d2 = c.get("/api/wb/folders/%d/drafts" % fid2).json()["items"][0]
            check(c.post("/api/wb/folders/%d/finalize" % fid2, json={"draft_id": d2["id"]}).status_code == 201, "文件夹二敲定 v1")
            sub2 = H.submit_group(c, fid2, [{"model_key": key_b, "n": 1}], token="e2e-f2-g1")
            check(sub2.status_code == 202, "文件夹二生成")
            gid2 = sub2.json()["group"]["id"]
            H.wait_group(c, gid2, timeout=30.0)
            img_f = H.images_of_group(c, gid2)[0]["id"]
            ann_f = H.create_annotation(c, img_f, "文件夹二批注：构图再紧凑")
            multi = c.post(
                "/api/wb/review-requests",
                json={
                    "images": [
                        {"image_id": img_a, "annotation_ids": [ann1["id"]], "overlay_preview_png_base64": overlay_b64()},
                        {"image_id": img_f, "annotation_ids": [ann_f["id"]], "overlay_preview_png_base64": overlay_b64(10, 10)},
                    ]
                },
            )
            check(multi.status_code == 201, "对比多图评审请求")
            rr2 = multi.json()["review_request"]
            check(rr2["folder_id"] == fid and rr2["image_count"] == 2 and rr2["annotation_count"] == 2, "落点=首张已归类图所在文件夹（O3）")
            rj2 = c.get("/api/wb/review-requests/%d" % rr2["id"]).json()["review_request"]
            check([i["seq"] for i in rj2["images"]] == [1, 2], "多图 seq 1,2")
            check(rj2["images"][1]["folder"]["id"] == fid2, "跨文件夹图保留各自文件夹")
            check(c.get(rj2["images"][1]["overlay_url"]).status_code == 200, "第二张 overlay 可读")
            batch_cmp = c.get("/api/wb/images/batch?ids=%d,%d" % (img_a, img_f)).json()
            check([i["id"] for i in batch_cmp["items"]] == [img_a, img_f], "对比批量读保序")

            # ------------------------------------------------------------ 助手回帖优化 → 敲定 v2
            step("助手逐条回应批注 + 优化草稿 → 敲定 v2（当前切换、v1 保留）")
            opt = H.assistant_post(
                c, fid, "管家", body="已按批注优化：领带更稳重、光线更柔和",
                draft={
                    "positive": "E2E 通用提示词 v2：一只戴深色领带的橘猫，雨夜霓虹街头，光线柔和，近景，电影感",
                    "negative": "模糊，低清",
                    "note": "按批注优化",
                    "cited_annotation_ids": [ann1["id"], ann3["id"]],
                },
                replies=[{"annotation_id": ann1["id"], "reply": "已改为深色稳重领带"}, {"annotation_id": ann3["id"], "reply": "已加强柔光"}],
                token="e2e-asst-opt",
            )
            check(opt.status_code == 201, "助手优化回帖")
            opt_draft = opt.json()["draft"]
            check(opt_draft["cited_annotation_ids"] == [ann1["id"], ann3["id"]], "草稿引用批注")
            check(len(opt.json()["message"]["annotation_replies"]) == 2, "逐条回应")
            fr2 = c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": opt_draft["id"]})
            check(fr2.status_code == 201 and fr2.json()["version"]["version_no"] == 2, "敲定 v2")
            v2 = fr2.json()["version"]
            cur = c.get("/api/wb/folders/%d/versions/current" % fid).json()["version"]
            check(cur["id"] == v2["id"], "当前版本切到 v2")
            check([v["version_no"] for v in c.get("/api/wb/folders/%d/versions" % fid).json()["items"]] == [2, 1], "历史版本保留")

            # ------------------------------------------------------------ 基于某图再生成（沿用已记录参数）
            step("基于某图再生成：来源/沿用已记录参数（size/seed/negative）/原图不变")
            src_bytes = c.get("/api/wb/images/%d/file" % img_a).content
            calls_before = len(ctrl.calls)
            based = H.submit_group(
                c, fid, [{"model_key": key_b, "n": 1}],
                token="e2e-based-1", origin_type="based_on_image", source_image_id=img_a,
                reuse_recorded_params=True, version_id=v1["id"],
            )
            check(based.status_code == 202, "基于图再生成 202")
            gid_based = based.json()["group"]["id"]
            H.wait_group(c, gid_based, timeout=30.0)
            bd = H.group_detail(c, gid_based)["batches"][0]
            bgen = bd["generation"]
            check(bgen["origin_type"] == "based_on_image" and bgen["source_image_id"] == img_a, "批次记录来源图")
            check(bgen["source_generation_id"] == group1 and bgen["reuse_recorded_params"] is True, "来源批次/沿用标志")
            bap = bgen["api_params"]
            check(bap["reused_from_generation_id"] == group1, "reused_from_generation_id")
            check(bap["recorded"]["size"] == "2K" and bap["recorded"]["seed"] == 12345, "沿用 size/seed")
            check(bap["recorded"]["negative_prompt"] == "模糊，低清", "沿用 negative_prompt")
            check(bap["recorded"]["model"] == REMOTE_B and bap["recorded"]["n"] == 1, "新批次 model/n 独立")
            sent = ctrl.calls[calls_before:]
            check(len(sent) == 1 and sent[0].get("size") == "2K" and sent[0].get("seed") == 12345, "实际发送沿用参数")
            new_img = bd["items"][0]["id"]
            ndet = c.get("/api/wb/images/%d" % new_img).json()["image"]
            check(ndet["origin"]["source_image_id"] == img_a and ndet["origin"]["source_direct_url"].startswith("/p/%d/f/%d/i/%d" % (pid, fid, img_a)), "详情来源可点回")
            check(c.get("/api/wb/images/%d/file" % img_a).content == src_bytes, "基于图再生成不改原图")

            # ------------------------------------------------------------ 标记/审阅/定稿/导出
            step("不错 / 请主人看（bot）/ 已看 / 退回 / 定稿授权 / 批量定稿 / 取消定稿 / 导出 zip / 单张下载")
            good = c.put("/api/wb/images/%d/good" % img_a, json={"good": True, "note": "E2E 构图不错"})
            check(good.status_code == 200 and good.json()["good"]["marked"] is True, "不错标记")
            # bot 请主人看（主人不能调 → 403 bot_identity_required）
            check(c.post("/api/wb/images/%d/review/request" % img_a, json={"note": "x"}).json()["error"]["code"] == "bot_identity_required", "主人不能置请主人看")
            rq = c.post("/api/wb/images/%d/review/request" % img_a, json={"note": "请看 A"}, headers=H.bot("助手甲"))
            check(rq.status_code == 200 and rq.json()["review"]["state"] == "pending_owner", "bot 置请主人看")
            # 已看
            seen = c.post("/api/wb/images/%d/review/seen" % img_a)
            check(seen.status_code == 200 and seen.json()["review"]["state"] == "seen", "主人标记已看")
            # 退回 → returned → 任意 bot 重开 → pending_owner
            c.post("/api/wb/images/%d/review/request" % img_f, json={"note": "请看 F"}, headers=H.bot("助手甲"))
            ret = c.post("/api/wb/images/%d/review/return" % img_f, json={"note": "光影偏冷，请调暖"})
            check(ret.status_code == 200 and ret.json()["review"]["state"] == "returned", "主人退回")
            re1 = c.post("/api/wb/images/%d/review/request" % img_f, json={"note": "已调暖请再看"}, headers=H.bot("助手乙"))
            check(re1.status_code == 200 and re1.json()["review"]["state"] == "pending_owner", "returned 可由任意 bot 重开")
            pending = c.get("/api/wb/review/pending").json()
            check(pending["total"] == 1 and pending["groups"], "待主人看队列")
            # 授权 bot 定稿 pending 图：记 bot 名且 review_state 不变
            check(c.put("/api/wb/settings/finalize-grants", json={"mode": "list", "bots": ["助手甲"]}).status_code == 200, "授权 助手甲")
            bf = c.post("/api/wb/images/%d/finalize" % img_f, headers=H.bot("助手甲"))
            check(bf.status_code == 200 and bf.json()["finalized"]["by"] == "助手甲" and bf.json()["finalized"]["by_type"] == "bot", "授权 bot 定稿")
            check(bf.json()["review"]["state"] == "pending_owner", "bot 定稿不视同已看")
            # 未授权 bot → 403 finalize_not_authorized（先撤到 none，再验 img_a）
            check(c.put("/api/wb/settings/finalize-grants", json={"mode": "none"}).status_code == 200, "定稿授权切 none")
            uf = c.post("/api/wb/images/%d/finalize" % img_a, headers=H.bot("助手甲"))
            check(uf.status_code == 403 and uf.json()["error"]["code"] == "finalize_not_authorized", "未授权 bot 定稿 403")
            check(c.get("/api/wb/images/%d" % img_a).json()["image"]["finalized"] is None, "403 状态不变")
            # 主人定稿 / 批量定稿（混入失败图）/ 取消定稿
            F1 = c.post("/api/wb/images/%d/finalize" % img_a)
            check(F1.status_code == 200 and F1.json()["changed"] is True and F1.json()["finalized"]["by"] == "主人", "主人定稿")
            check(c.post("/api/wb/images/%d/finalize" % img_a).json()["changed"] is False, "已定稿幂等")
            fb = c.post("/api/wb/images/finalize-batch", json={"image_ids": [img_b, img_fail, 999999]})
            fp = fb.json()
            check(fb.status_code == 200 and fp["finalized"] == [img_b], "批量定稿混失败图只作用成功图")
            reasons = {s["image_id"]: s["reason"] for s in fp["skipped"]}
            check(reasons == {img_fail: "image_not_success", 999999: "image_not_found"}, "批量定稿 skipped")
            un = c.delete("/api/wb/images/%d/finalize" % img_b)
            check(un.status_code == 200 and un.json()["changed"] is True, "取消定稿")
            check(c.post("/api/wb/images/finalize-batch", json={"image_ids": [img_b]}).status_code == 200, "重新定稿 img_b")
            fin_page = c.get("/api/wb/folders/%d/finalized" % fid).json()
            check(fin_page["total"] == 2 and {i["id"] for i in fin_page["items"]} == {img_a, img_b}, "定稿页列表")
            # 导出 zip（真实实例验证 wb_export 500 已修）
            exp = c.get("/api/wb/folders/%d/finalized/export" % fid)
            check(exp.status_code == 200 and exp.headers.get("content-type") == "application/zip", "导出 zip 200")
            zf = zipfile.ZipFile(io.BytesIO(exp.content))
            names = zf.namelist()
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            check(manifest["count"] == 2 and "images/" in " ".join(names), "zip 清单与图片")
            check(zf.read(manifest["images"][0]["filename"]) == c.get("/api/wb/images/%d/file" % manifest["images"][0]["image_id"]).content, "zip 内原图字节一致")
            check(TEST_API_KEY.encode() not in exp.content, "zip 无密钥")
            exp2 = c.get("/api/wb/folders/%d/finalized/export" % fid)
            check(exp2.status_code == 200 and exp2.headers.get("content-disposition") != exp.headers.get("content-disposition"), "重名导出不覆盖（-1）")
            dl = c.get("/api/wb/images/%d/download" % img_a)
            check(dl.status_code == 200 and dl.content == c.get("/api/wb/images/%d/file" % img_a).content, "单张下载字节一致")
            check(c.get("/api/wb/images/%d/download" % img_a, headers=H.bot("助手甲")).status_code == 403, "bot 下载 403")
            check(c.get("/api/wb/folders/%d/finalized/export" % fid, headers=H.bot("助手甲")).status_code == 403, "bot 导出 403")

            # ------------------------------------------------------------ 搜索 / 筛选 / 全部图片 / 未归类
            step("搜索/筛选/全部图片/未归类 URL 规范化")
            s1 = c.get("/api/wb/search?q=领带不像它").json()
            check([i["id"] for i in s1["items"]] == [img_a] and "annotation" in s1["items"][0]["matched_fields"], "搜索命中批注")
            s2 = c.get("/api/wb/search?q=E2E 通用提示词").json()
            check({img_a, img_b} <= {i["id"] for i in s2["items"]} or any(i["id"] == img_a for i in s2["items"]), "搜索命中提示词快照")
            check(c.get("/api/wb/images?tag=good").json()["items"][0]["id"] == img_a, "不错筛选")
            po = c.get("/api/wb/images?tag=pending_owner").json()
            check([i["id"] for i in po["items"]] == [img_f], "待主人看筛选")
            fin = c.get("/api/wb/images?tag=finalized").json()
            check({i["id"] for i in fin["items"]} == {img_a, img_b, img_f}, "已定稿筛选（含授权 bot 定稿的 img_f）")
            check(c.get("/api/wb/images?tag=unclassified").json()["total"] == 0, "当前没有未归类图")
            check(c.get("/api/wb/images?q=领带不像它").json()["items"][0]["id"] == img_a, "全部图片 q 筛选")
            # 删除文件夹二 → 图片未归类、仍可搜/可开、URL 规范化为 /i/{id}
            delf = c.delete("/api/wb/folders/%d" % fid2)
            check(delf.status_code == 200 and delf.json()["images_unfiled"] is True, "软删文件夹二")
            df = c.get("/api/wb/images/%d" % img_f).json()["image"]
            check(df["folder"] is None and df["project"] is None and df["direct_url"] == "/i/%d" % img_f, "未归类 URL")
            check(c.get("/api/wb/images/%d" % img_f).status_code == 200, "未归类图仍可打开")
            check(c.get("/api/wb/images?tag=unclassified").json()["items"][0]["id"] == img_f, "未归类筛选")
            check(img_f in [i["id"] for i in c.get("/api/wb/search?q=构图再紧凑").json()["items"]], "未归类图可被批注命中")
            check(c.get("/api/wb/images/%d/overlay" % img_f).status_code == 200, "未归类图叠加图仍可读")

            # ------------------------------------------------------------ 使用历史五维汇总对账
            step("使用历史：逐笔流水对账 + 五维汇总（含 failed_n/uncertain_rows/image_ids）")
            led = c.get("/api/wb/usage/ledger?limit=200").json()
            summ = c.get("/api/wb/usage/summary").json()
            # 批次：group1 4 + 文件夹二 1 + 基于图 1 = 6
            check(led["total"] == 6, "流水 6 条（每批次 1 条）")
            for row in led["items"]:
                check(isinstance(row["image_ids"], list) and len(row["image_ids"]) >= 1, "LedgerRow.image_ids")
                check(row["first_image_id"] == row["image_ids"][0], "LedgerRow.first_image_id")
                check(c.get("/api/wb/images/%d" % row["first_image_id"]).status_code == 200, "流水可跳图片")
            rows_by_model = {r["model_key"]: r for r in led["items"] if r["group_id"] == group1}
            check(rows_by_model[key_a]["amount_cents"] == 24 and rows_by_model[key_a]["succeeded_n"] == 2, "流水 A 24")
            check(rows_by_model[key_b]["amount_cents"] == 40 and rows_by_model[key_b]["succeeded_n"] == 2, "流水 B 40")
            check(rows_by_model[key_u]["amount_cents"] is None and rows_by_model[key_u]["amount_kind"] == "unpriced", "流水 U 未计价")
            check(rows_by_model[key_fail]["amount_cents"] == 0 and rows_by_model[key_fail]["amount_kind"] == "failed_zero", "流水 FAIL 0 元")
            totals = summ["totals"]
            check(totals["rows"] == 6, "汇总 rows=6")
            check(totals["amount_cents"] == sum(int(r["amount_cents"] or 0) for r in led["items"]), "合计金额=逐笔之和")
            check(totals["requested_n"] == sum(int(r["requested_n"]) for r in led["items"]), "请求张数之和")
            check(totals["succeeded_n"] == sum(int(r["succeeded_n"]) for r in led["items"]), "成功张数之和")
            check(totals["unpriced_rows"] == sum(1 for r in led["items"] if r["amount_cents"] is None), "未计价条数")
            check(totals["unpriced_n"] == sum((int(r["succeeded_n"]) + int(r["uncertain_n"])) for r in led["items"] if r["amount_cents"] is None), "未计价张数")
            check(totals["failed_n"] == sum(1 for r in led["items"] if r["status"] == "failed") == 1, "failed_n")
            check(totals["uncertain_rows"] == sum(1 for r in led["items"] if r["uncertain_mark"]) == 0, "uncertain_rows")
            for dim in ("by_model", "by_prompt_version", "by_project_folder", "by_initiator", "by_date"):
                groups = summ[dim]
                for key in ("rows", "requested_n", "succeeded_n", "unpriced_n", "amount_cents", "unpriced_rows", "uncertain_cents", "failed_n", "uncertain_rows"):
                    check(sum(g[key] for g in groups) == totals[key], "五维一致性 %s.%s" % (dim, key))
            # 时间筛选与列表同步
            day = led["items"][0]["date"]
            summ_day = c.get("/api/wb/usage/summary?from=%s&to=%s" % (day, day)).json()
            check(summ_day["totals"]["rows"] == 6, "按日期筛选")
            filtered = c.get("/api/wb/usage/ledger?status=failed").json()
            check(filtered["total"] == 1 and filtered["items"][0]["model_key"] == key_fail, "按状态筛选")

            # ------------------------------------------------------------ 页面回退 / 权限抽样
            step("页面路由回退 + 403/400 权限清单抽样")
            for page in ("/p/%d" % pid, "/p/%d/f/%d" % (pid, fid), "/i/%d" % img_f, "/compare?images=%d,%d" % (img_a, img_f), "/search?q=x", "/images", "/review", "/usage", "/settings/local", "/config/providers", "/config"):
                pr = c.get(page)
                check(pr.status_code == 200 and "text/html" in pr.headers.get("content-type", ""), "页面 " + page)
            check("提示词工作台" in c.get("/i/%d" % img_f).text, "SPA 首页内容")
            miss = c.get("/api/wb/no-such")
            check(miss.status_code == 404, "未知 /api/wb 404")
            # 缺写头 / 跨源
            r_no_hdr = c.post("/api/wb/projects", json={"name": "x"}, headers={"X-WB-Request": ""})
            check(r_no_hdr.status_code == 400 and r_no_hdr.json()["error"]["code"] == "missing_wb_request_header", "缺 X-WB-Request 400")
            r_origin = c.post("/api/wb/projects", json={"name": "x"}, headers={"Origin": "http://evil.example"})
            check(r_origin.status_code == 400 and r_origin.json()["error"]["code"] == "invalid_origin", "跨源 400")
            # bot 越权清单抽样
            check(c.get("/api/wb/settings", headers=H.bot("助手甲")).json()["error"]["code"] == "owner_only", "bot settings 403 owner_only")
            check(c.put("/api/wb/settings/chat-assistant", json={"name": "坏人"}, headers=H.bot("助手甲")).status_code == 403, "bot 改设置 403")
            check(c.get("/api/wb/providers", headers=H.bot("助手甲")).status_code == 403, "bot 服务商 403")
            check(c.post("/api/wb/images/%d/annotations" % img_a, json={"shape": "rect", "geometry": {"x": 0.1, "y": 0.1, "w": 0.1, "h": 0.1}, "text": "x"}, headers=H.bot("助手甲")).status_code == 403, "bot 写批注 403")
            non_asst = H.assistant_post(c, fid, "陌生bot", body="不该落库")
            check(non_asst.status_code == 403 and non_asst.json()["error"]["code"] == "not_chat_assistant", "非助手 bot 发消息 403")
            check(c.get("/api/wb/settings").json()["chat_assistant"]["name"] == "管家", "403 后设置不变")
            check(c.put("/api/wb/images/%d/good" % img_a, json={"good": True}, headers=H.bot("助手甲")).status_code == 200, "bot 可标不错（F1）")

            # ------------------------------------------------------------ 重启持久化
            step("重启持久化：同 WB_HOME 二次启动读回全量快照")
            ctx = {
                "pid": pid, "fid": fid, "img_a": img_a, "group1": group1, "rr1": rr1["id"],
            }
            before = snap_session(c, ctx)
            c.close()
        finally:
            stop_server(proc)
            proc = None
        time.sleep(0.3)
        proc = start_server(port)
        c2 = client_for(port)
        try:
            after = snap_session(c2, ctx)
            for key in before:
                check(after[key] == before[key], "重启后一致：" + key)
            check(len([h for h in after["settings"]["history"]]) >= 4, "授权历史持久化")
            check(after["summary"]["totals"]["failed_n"] == 1, "汇总重启后一致")
            # 日志无 message 正文/密钥
            log_text = (HOME / "logs" / "workbench.log").read_text(encoding="utf-8")
            check(TEST_API_KEY not in log_text, "日志不含密钥")
            for secret_text in sentinel_texts:
                check(TEST_API_KEY not in secret_text, "响应文本不含密钥")
            check("领带不像它" not in log_text, "日志不含批注/消息正文")
            c2.close()
        finally:
            stop_server(proc)
            proc = None
        print("[E2E] ALL OK（%d 步）" % len(STEPS), flush=True)
        return 0
    finally:
        stop_server(proc)
        try:
            fake.close()
        except Exception:
            pass


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as e:
        print("[E2E] FAILED: %s" % e, file=sys.stderr)
        sys.exit(1)
