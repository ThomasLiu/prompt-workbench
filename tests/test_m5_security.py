"""M5 验收（安全）：Host/Origin/X-WB-Request/CSP、路径穿越、日志/脱敏、token 模式、密钥文件权限、禁外网守卫。"""

from __future__ import annotations

import os
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import wait_for_generation
from testutil import make_png

TOOLS_DIR = Path(__file__).resolve().parents[1]


def test_csp_and_security_headers(client):
    for path in ("/api/health", "/"):
        r = client.get(path)
        assert r.status_code == 200, (path, r.status_code)
        csp = r.headers.get("content-security-policy", "")
        assert "default-src 'self'" in csp
        assert "script-src 'self'" in csp
        assert "img-src 'self' data: blob:" in csp
        assert r.headers.get("x-content-type-options") == "nosniff"
        assert r.headers.get("x-frame-options") == "DENY"
    # 新 SPA 静态资产（T3 交付 workbench/static/wb/ 后生效）
    spa_dir = TOOLS_DIR / "workbench" / "static" / "wb"
    if (spa_dir / "app.js").is_file():
        for path in ("/static/wb/app.js", "/static/wb/styles.css"):
            r = client.get(path)
            if r.status_code == 404:
                continue
            assert r.status_code == 200, (path, r.status_code)
            assert "default-src 'self'" in r.headers.get("content-security-policy", "")
            assert r.headers.get("x-content-type-options") == "nosniff"


def test_host_whitelist_and_origin_and_csrf(client):
    # Host 白名单
    bad = client.get("/api/health", headers={"Host": "evil.example:8765"})
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "invalid_host"
    assert client.get("/api/health", headers={"Host": "localhost:8765"}).status_code == 200
    assert client.get("/api/health", headers={"Host": "127.0.0.1:8765"}).status_code == 200
    assert client.get("/", headers={"Host": "192.168.1.20:8765"}).status_code == 400

    # Origin 必须同源（带 Origin 的变更请求）
    r_bad_origin = client.post(
        "/api/prompts",
        json={"title": "x", "positive": "p"},
        headers={"Origin": "http://evil.example"},
    )
    assert r_bad_origin.status_code == 400
    assert r_bad_origin.json()["error"]["code"] == "invalid_origin"
    r_ok_origin = client.post(
        "/api/prompts",
        json={"title": "同源", "positive": "p"},
        headers={"Origin": "http://127.0.0.1:8765"},
    )
    assert r_ok_origin.status_code == 201

    # 缺少/错误 X-WB-Request → 400
    pid = r_ok_origin.json()["prompt"]["id"]
    r_no_hdr = client.post(
        "/api/prompts", json={"title": "y", "positive": "p"}, headers={"X-WB-Request": "0"}
    )
    assert r_no_hdr.status_code == 400
    assert r_no_hdr.json()["error"]["code"] == "missing_wb_request_header"
    r_patch = client.patch(
        "/api/prompts/%d" % pid, json={"title": "改"}, headers={"X-WB-Request": "no"}
    )
    assert r_patch.status_code == 400
    # GET 不要求该头
    assert client.get("/api/health", headers={"X-WB-Request": ""}).status_code == 200


def test_path_traversal_rejected(client, wb, fake_dir):
    pid = client.post("/api/prompts", json={"title": "穿越", "positive": "p"}).json()["prompt"]["id"]
    r = client.post(
        "/api/generations",
        json={
            "prompt_id": pid,
            "model_key": "auto-route",
            "n": 1,
            "params": {"size": "1.5K"},
            "client_token": "tok-traversal",
        },
    )
    gid = r.json()["generation_id"]
    gen = wait_for_generation(client, gid)
    iid = gen["items"][0]["id"]
    db = wb.home / "workbench.sqlite3"

    # 1) '..' 相对路径穿越
    conn = sqlite3.connect(str(db))
    conn.execute("UPDATE generation_items SET output_rel_path='../../../../etc/passwd' WHERE id=?", (iid,))
    conn.commit()
    conn.close()
    resp = client.get("/api/generation-items/%d/image" % iid)
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "invalid_path"

    # 2) 绝对路径
    conn = sqlite3.connect(str(db))
    conn.execute("UPDATE generation_items SET output_rel_path='/etc/passwd' WHERE id=?", (iid,))
    conn.commit()
    conn.close()
    resp = client.get("/api/generation-items/%d/image" % iid)
    assert resp.status_code == 400

    # 3) 符号链接逃逸（realpath 前缀校验）
    outside = wb.tmp / "outside-secret.txt"
    outside.write_text("TOP-SECRET-OUTSIDE", encoding="utf-8")
    link = wb.home / "uploads" / "escape.png"
    if link.exists() or link.is_symlink():
        link.unlink()
    os.symlink(str(outside), str(link))
    up = client.post(
        "/api/uploads",
        files={"file": ("ok.png", make_png(4, 4), "image/png")},
        data={"purpose": "img2prompt"},
    ).json()
    conn = sqlite3.connect(str(db))
    conn.execute("UPDATE uploads SET rel_path='uploads/escape.png' WHERE id=?", (up["upload_id"],))
    conn.commit()
    conn.close()
    resp = client.get("/api/uploads/%d/file" % up["upload_id"])
    assert resp.status_code == 400
    assert "TOP-SECRET-OUTSIDE" not in resp.text

    # 4) 静态资源路径穿越：不得读出仓库内/系统文件（新 SPA fallback 只返回 HTML 首页）
    for path in ("/static/../workbench/static/app.js", "/static/%2e%2e/%2e%2e/etc/passwd", "/static/..%2f..%2fetc/passwd"):
        rr = client.get(path)
        if rr.status_code == 200:
            assert rr.headers.get("content-type", "").startswith("text/html"), path
            assert "root:" not in rr.text and "renderPromptDetail" not in rr.text
        else:
            assert rr.status_code in (400, 404), (path, rr.status_code)


def test_error_message_redaction(wb, fake_dir):
    secret = "sk-supersecret-abc1234567890"
    fake_dir.set_behavior(
        exit_code=17,
        stderr_message=(
            "upstream failed Authorization: Bearer %s key=toppassword123 "
            "GET https://api.example.com/v1/images?api_key=zzzsecretzzz" % secret
        ),
    )
    with wb.client() as c:
        pid = c.post("/api/prompts", json={"title": "脱敏", "positive": "脱敏测试正文XYZ"}).json()["prompt"]["id"]
        r = c.post(
            "/api/generations",
            json={"prompt_id": pid, "model_key": "auto-route", "n": 1, "params": {"size": "1.5K"}, "client_token": "tok-redact"},
        )
        gid = r.json()["generation_id"]
        gen = wait_for_generation(c, gid)
        msg = gen["items"][0]["error_message"] or ""
        assert msg
        assert secret not in msg
        assert "toppassword123" not in msg
        assert "zzzsecretzzz" not in msg
        assert len(msg) <= 500
        gen_text = c.get("/api/generations/%d" % gid).text
        assert secret not in gen_text
        log_text = (wb.home / "logs" / "workbench.log").read_text(encoding="utf-8")
        assert secret not in log_text
        assert "脱敏测试正文XYZ" not in log_text


def test_token_mode(wb):
    with wb.client(token="tok-abc-123") as c:
        # 无 token → 401
        r = c.get("/api/health")
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "unauthorized"
        # X-WB-Token 头
        assert c.get("/api/health", headers={"X-WB-Token": "tok-abc-123"}).status_code == 200
        # Authorization Bearer
        assert c.get("/api/health", headers={"Authorization": "Bearer tok-abc-123"}).status_code == 200
        assert c.get("/api/health", headers={"Authorization": "Bearer wrong"}).status_code == 401
        # 错误 token 401
        assert c.get("/api/health", headers={"X-WB-Token": "nope"}).status_code == 401
        # ?token= 换 cookie（跟随 303 重定向后 200；后续请求带 cookie）
        r2 = c.get("/?token=tok-abc-123")
        assert r2.status_code == 200
        assert c.cookies.get("wb_session") == "tok-abc-123"
        assert c.get("/api/health").status_code == 200


def test_cli_refuses_non_loopback_without_token(tmp_path):
    env = dict(os.environ)
    env["WB_HOME"] = str(tmp_path / "wbhome-nonloop")
    env["WB_DISABLE_KEYCHAIN"] = "1"
    res = subprocess.run(
        [sys.executable, "-m", "workbench", "serve", "--host", "0.0.0.0", "--port", "0"],
        cwd=str(TOOLS_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert res.returncode == 2
    assert "拒绝启动" in res.stderr


def test_secrets_file_permissions_and_symlink_and_env_gate(wb):
    from workbench.config import Settings

    secret = "dash-key-raw-value-123"
    p = wb.home / "secrets.env"
    # 0644 权限过宽 → 忽略
    p.write_text("DASHSCOPE_API_KEY=%s\n" % secret, encoding="utf-8")
    os.chmod(str(p), 0o644)
    s = Settings.load(overrides={"disable_keychain": True})
    assert s.secrets.get("DASHSCOPE_API_KEY") is None
    # 0600 → 读取成功
    os.chmod(str(p), 0o600)
    s2 = Settings.load(overrides={"disable_keychain": True})
    assert s2.secrets.get("DASHSCOPE_API_KEY") == secret
    # 符号链接 → 拒绝读取
    real = wb.tmp / "real-secrets.env"
    real.write_text("DASHSCOPE_API_KEY=%s\n" % secret, encoding="utf-8")
    os.chmod(str(real), 0o600)
    p.unlink()
    os.symlink(str(real), str(p))
    s3 = Settings.load(overrides={"disable_keychain": True})
    assert s3.secrets.get("DASHSCOPE_API_KEY") is None
    # 环境变量默认不读；WB_ALLOW_ENV_KEYS=1 才回退
    p.unlink()
    os.environ["DASHSCOPE_API_KEY"] = "env-key-should-not-be-read"
    try:
        os.environ.pop("WB_ALLOW_ENV_KEYS", None)
        s4 = Settings.load(overrides={"disable_keychain": True})
        assert s4.secrets.get("DASHSCOPE_API_KEY") is None
        os.environ["WB_ALLOW_ENV_KEYS"] = "1"
        s5 = Settings.load(overrides={"disable_keychain": True})
        assert s5.secrets.get("DASHSCOPE_API_KEY") == "env-key-should-not-be-read"
    finally:
        os.environ.pop("DASHSCOPE_API_KEY", None)
        os.environ.pop("WB_ALLOW_ENV_KEYS", None)
    # 页面只显示配置状态，不回显密钥值（密钥元数据与模型配置分离）
    p.write_text("DASHSCOPE_API_KEY=%s\n" % secret, encoding="utf-8")
    os.chmod(str(p), 0o600)
    with wb.client() as c:
        r = c.post(
            "/api/models",
            json={
                "key": "dash-model",
                "display_name": "DashScope 模型",
                "backend_kind": "openai_compat",
                "model_name": "qwen3-vl-plus",
                "capabilities": {"img2prompt": True},
                "params_schema": {"version": 1, "params": []},
                "default_params": {},
                "backend_config": {
                    "base_url": "https://example.invalid/v1",
                    "secret_name": "DASHSCOPE_API_KEY",
                    "cost_cny_per_1k_in": 0.01,
                    "cost_cny_per_1k_out": 0.03,
                },
            },
        )
        assert r.status_code == 201, r.text
        assert secret not in r.text
        mdl = c.get("/api/models/dash-model").json()
        assert mdl["secret_name"] == "DASHSCOPE_API_KEY"
        assert mdl["secret_configured"] is True
        assert mdl["masked_tail"] == secret[-4:]
        assert secret not in c.get("/api/models").text
        info = c.get("/api/system/info")
        assert info.status_code == 200
        assert secret not in info.text
        m_info = [m for m in info.json()["models"] if m["key"] == "dash-model"][0]
        assert m_info["secret_configured"] is True


def test_external_network_guard_active():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(RuntimeError):
            s.connect(("8.8.8.8", 53))
    finally:
        s.close()
    # DNS 外网查询同样被守卫拦截
    with pytest.raises(RuntimeError):
        socket.getaddrinfo("example.com", 443)
    # 系统代理通道已清除（否则 httpx 可能经 127.0.0.1 代理绕过 socket 守卫）
    from urllib.request import getproxies
    import httpx
    import httpx._utils as httpx_utils

    assert getproxies() == {}
    assert httpx_utils.getproxies() == {}
    # httpx 外网请求必须失败（无论是 DNS/连接被守卫拦截还是被包装成 httpx 异常）
    with pytest.raises(Exception):
        httpx.get("http://example.com/", timeout=1.0)
