"""事项 409：新密钥默认后端＝本机只读密钥文件（权限/原子写/脱敏/逐条钥匙串/env 开关/迁移）。"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import types
from pathlib import Path

import pytest

from conftest import WBClient  # noqa: F401
from workbench.config import Settings
from workbench.secrets import (
    LocalSecretFileBackend,
    SecretStoreError,
    SecretStoreUnavailableError,
    validate_secret_store,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = REPO_ROOT / "workbench" / "migrations"


def _openai_payload(key: str, *, secret_source=None, secret_name=None, base_url="http://127.0.0.1:9/v1"):
    p = {
        "key": key,
        "display_name": key,
        "backend_kind": "openai_compat",
        "model_name": "gpt-test",
        "capabilities": {"chat_rewrite": True, "img2prompt": False},
        "params_schema": {"version": 1, "params": []},
        "default_params": {},
        "backend_config": {"base_url": base_url, "cost_cny_per_1k_in": 0.01, "cost_cny_per_1k_out": 0.03},
    }
    if secret_source is not None:
        p["secret_source"] = secret_source
    if secret_name is not None:
        p["secret_name"] = secret_name
    return p


class FakeKeychain:
    """模拟 macOS `security` 命令；不触碰真实钥匙串。"""

    def __init__(self):
        self.store: dict[str, str] = {}
        self.calls: list[list[str]] = []

    @staticmethod
    def _opt(args: list[str], flag: str):
        return args[args.index(flag) + 1] if flag in args else None

    def run(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        assert cmd[0] == "security"
        sub = cmd[1]
        service = self._opt(cmd, "-s")
        if sub == "find-generic-password":
            if service in self.store:
                return subprocess.CompletedProcess(cmd, 0, self.store[service] + "\n", "")
            return subprocess.CompletedProcess(cmd, 44, "", "not found")
        if sub == "add-generic-password":
            self.store[service] = self._opt(cmd, "-w")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if sub == "delete-generic-password":
            if service in self.store:
                self.store.pop(service)
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return subprocess.CompletedProcess(cmd, 44, "", "not found")
        return subprocess.CompletedProcess(cmd, 1, "", "unsupported")


def _make_bad_dir(base: Path) -> Path:
    d = base / "home"
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


# ---------------------------------------------------------------- 权限与启动校验
@pytest.mark.parametrize("case", ["dir_mode", "file_mode", "file_symlink", "dir_symlink", "meta_mode", "owner"])
def test_startup_validation_rejects_untrusted_secret_store(tmp_path, monkeypatch, case):
    import workbench.secrets as secrets_mod

    home = _make_bad_dir(tmp_path)
    if case == "dir_mode":
        os.chmod(home, 0o755)
    elif case == "file_mode":
        f = home / "secrets.env"
        f.write_text("A_KEY=aaaaaaaaaaaa\n", encoding="utf-8")
        os.chmod(f, 0o644)
    elif case == "file_symlink":
        real = tmp_path / "real.env"
        real.write_text("A_KEY=aaaaaaaaaaaa\n", encoding="utf-8")
        os.chmod(real, 0o600)
        os.symlink(str(real), str(home / "secrets.env"))
    elif case == "dir_symlink":
        real_dir = tmp_path / "real-home"
        real_dir.mkdir()
        os.chmod(real_dir, 0o700)
        link = tmp_path / "link-home"
        os.symlink(str(real_dir), str(link))
        home = link
    elif case == "meta_mode":
        f = home / "secret-meta.json"
        f.write_text("{}", encoding="utf-8")
        os.chmod(f, 0o644)
    elif case == "owner":
        real_uid = os.getuid()
        monkeypatch.setattr(secrets_mod.os, "getuid", lambda: real_uid + 1)

    settings = Settings.load(home=home, overrides={"disable_keychain": True})
    with pytest.raises(SecretStoreError) as ei:
        validate_secret_store(settings)
    msg = str(ei.value)
    assert "拒绝启动" in msg
    if case == "dir_mode":
        assert "0700" in msg
    if case in ("file_mode", "meta_mode"):
        assert "0600" in msg
    if "symlink" in case:
        assert "符号链接" in msg
    if case == "owner":
        assert "属主" in msg


def test_startup_validation_accepts_private_store_and_creates_missing(tmp_path):
    home = tmp_path / "fresh-home"  # 不存在 → 创建 0700
    old_umask = os.umask(0o777)  # 即使 umask 不利也不削弱目录权限
    try:
        settings = Settings.load(home=home, overrides={"disable_keychain": True})
        validate_secret_store(settings)
    finally:
        os.umask(old_umask)
    assert (home.stat().st_mode & 0o777) == 0o700
    f = home / "secrets.env"
    f.write_text("A_KEY=aaaaaaaaaaaa\n", encoding="utf-8")
    os.chmod(f, 0o600)
    validate_secret_store(settings)


def test_startup_validation_rejects_unreadable_secret_file(tmp_path, monkeypatch):
    import workbench.secrets as secrets_mod

    home = _make_bad_dir(tmp_path)
    f = home / "secrets.env"
    f.write_text("A_KEY=aaaaaaaaaaaa\n", encoding="utf-8")
    os.chmod(f, 0o600)
    settings = Settings.load(home=home, overrides={"disable_keychain": True})

    def _deny(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(secrets_mod, "open", _deny, raising=False)
    with pytest.raises(SecretStoreError) as ei:
        validate_secret_store(settings)
    assert "拒绝启动" in str(ei.value) and "不可读" in str(ei.value)


def test_app_startup_refuses_untrusted_file(tmp_path, monkeypatch):
    from workbench.api.app import create_app

    home = _make_bad_dir(tmp_path)
    f = home / "secrets.env"
    f.write_text("A_KEY=aaaaaaaaaaaa\n", encoding="utf-8")
    os.chmod(f, 0o644)
    settings = Settings.load(
        home=home,
        overrides={"disable_keychain": True, "imagegen_path": "/nonexistent.py", "paid_guard_path": "/nonexistent.py"},
    )
    app = create_app(settings, start_worker=False)
    with pytest.raises(SecretStoreError) as ei:
        with WBClient(app, base_url="http://127.0.0.1:8765"):
            pass
    assert "拒绝启动" in str(ei.value) and "0600" in str(ei.value)


def test_cli_serve_refuses_untrusted_secret_dir(tmp_path):
    home = _make_bad_dir(tmp_path)
    os.chmod(home, 0o755)
    env = dict(os.environ)
    env["WB_HOME"] = str(home)
    env["WB_DISABLE_KEYCHAIN"] = "1"
    res = subprocess.run(
        [sys.executable, "-m", "workbench", "serve", "--host", "127.0.0.1", "--port", "0"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert res.returncode == 2
    assert "拒绝启动" in res.stderr and "0700" in res.stderr


def test_runtime_untrusted_dir_or_owner_rejects_overwrite_and_keeps_old_file(wb, monkeypatch):
    import workbench.secrets as secrets_mod

    with wb.client() as c:
        assert c.post("/api/models", json=_openai_payload("perm-dir")).status_code == 201
        old = "old-secret-value-1111"
        assert c.put("/api/models/perm-dir/secret", json={"value": old}).status_code == 200
        p = wb.home / "secrets.env"
        before = p.read_text(encoding="utf-8")

        # 目录被改成 0755 → 拒绝覆盖（409），文件内容不变
        os.chmod(wb.home, 0o755)
        try:
            r = c.put("/api/models/perm-dir/secret", json={"value": "new-secret-value-2222"})
            assert r.status_code == 409, r.text
            err = r.json()["error"]
            assert err["code"] == "secret_store_untrusted"
            assert "0700" in err["message"]
            assert "new-secret-value-2222" not in r.text
            assert p.read_text(encoding="utf-8") == before
        finally:
            os.chmod(wb.home, 0o700)

        # 属主不符 → 拒绝覆盖（409），原文件不动
        real_uid = os.getuid()
        with monkeypatch.context() as m:
            m.setattr(secrets_mod.os, "getuid", lambda: real_uid + 1)
            r2 = c.put("/api/models/perm-dir/secret", json={"value": "new-secret-value-3333"})
        assert r2.status_code == 409, r2.text
        assert r2.json()["error"]["code"] == "secret_store_untrusted"
        assert "属主" in r2.json()["error"]["message"]
        assert "new-secret-value-3333" not in r2.text
        assert p.read_text(encoding="utf-8") == before


# ---------------------------------------------------------------- 原子写
def test_atomic_write_keeps_old_file_and_cleans_tmp_on_replace_and_write_failure(wb, monkeypatch):
    import workbench.util as util_mod

    with wb.client() as c:
        assert c.post("/api/models", json=_openai_payload("atomic-model")).status_code == 201
        settings = c.app.state.settings
        name = "MODEL_ATOMIC_MODEL_API_KEY"
        v1 = "atomic-secret-value-1111"
        v2 = "atomic-secret-value-2222"
        settings.secrets.set(name, v1)
        p = wb.home / "secrets.env"
        assert v1 in p.read_text(encoding="utf-8")
        assert (p.stat().st_mode & 0o777) == 0o600

        def _tmp_files():
            return [x for x in wb.home.iterdir() if ".tmp." in x.name]

        # 1) os.replace 失败：旧文件保持，临时文件清理
        with monkeypatch.context() as m:
            m.setattr(util_mod.os, "replace", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
            with pytest.raises(OSError):
                settings.secrets.set(name, v2)
        assert v1 in p.read_text(encoding="utf-8") and v2 not in p.read_text(encoding="utf-8")
        assert _tmp_files() == []
        assert (p.stat().st_mode & 0o777) == 0o600

        # 2) 写入中途失败（os.write 抛错）：旧文件保持，无半成品残留
        with monkeypatch.context() as m:
            m.setattr(util_mod.os, "write", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
            with pytest.raises(OSError):
                settings.secrets.set(name, v2)
        assert v1 in p.read_text(encoding="utf-8") and v2 not in p.read_text(encoding="utf-8")
        assert _tmp_files() == []
        assert (p.stat().st_mode & 0o777) == 0o600

        # 3) 写入成功时临时文件在 replace 前已是 0600（观察 replace 源文件权限）
        seen_modes = []
        real_replace = os.replace

        def spy_replace(src, dst):
            seen_modes.append(os.stat(src).st_mode & 0o777)
            return real_replace(src, dst)

        with monkeypatch.context() as m:
            m.setattr(util_mod.os, "replace", spy_replace)
            st = settings.secrets.set(name, v2)
        assert seen_modes and all(m == 0o600 for m in seen_modes)
        assert st.masked_tail == "2222"
        assert v2 in p.read_text(encoding="utf-8") and v1 not in p.read_text(encoding="utf-8")
        assert (p.stat().st_mode & 0o777) == 0o600
        assert _tmp_files() == []


# ---------------------------------------------------------------- 密钥来源 / 逐条钥匙串 / env 开关
def test_secret_source_validation_and_db_reference_only(wb):
    with wb.client() as c:
        # 非法来源
        r = c.post("/api/models", json=_openai_payload("bad-src", secret_source="vault"))
        assert r.status_code == 422 and r.json()["error"]["code"] == "model_config_invalid"
        # 非付费模型不允许 external
        r2 = c.post("/api/models", json=_openai_payload("bad-src2", secret_source="external"))
        assert r2.status_code == 422
        # 付费后端（种子 auto-route）必须 external，不允许改成 file/keychain
        assert c.put("/api/models/auto-route", json={"secret_source": "file"}).status_code == 422
        assert c.put("/api/models/auto-route", json={"secret_source": "keychain"}).status_code == 422
        # 默认 file + 显式引用名
        r3 = c.post("/api/models", json=_openai_payload("ref-model", secret_name="CUSTOM_API_KEY"))
        assert r3.status_code == 201, r3.text
        m = r3.json()
        assert m["secret_name"] == "CUSTOM_API_KEY" and m["secret_source"] == "file"
        assert m["secret_configured"] is False and m["masked_tail"] is None
        # 非法引用名
        r4 = c.post("/api/models", json=_openai_payload("ref-bad", secret_name="bad-name"))
        assert r4.status_code == 422

        value = "sk-test-db-only-secret-9f3a"
        assert c.put("/api/models/ref-model/secret", json={"value": value}).status_code == 200
        # DB 只存引用名与来源，不存密钥值（行内与整库文件字节均不含）
        conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
        row = conn.execute(
            "SELECT secret_name, secret_source, backend_config_json FROM model_configs WHERE key='ref-model'"
        ).fetchone()
        paid = conn.execute("SELECT secret_name, secret_source FROM model_configs WHERE key='auto-route'").fetchone()
        conn.close()
        assert row[0] == "CUSTOM_API_KEY" and row[1] == "file"
        assert value not in (row[2] or "")
        assert paid == (None, "external")
        for p in (wb.home / "workbench.sqlite3", wb.home / "workbench.sqlite3-wal"):
            if p.exists():
                assert value.encode() not in p.read_bytes()
        meta_text = (wb.home / "secret-meta.json").read_text(encoding="utf-8")
        assert value not in meta_text and "9f3a" in meta_text
        # API / 日志 / 审计 / 导出无明文
        for resp in (
            c.get("/api/models"),
            c.get("/api/models/ref-model"),
            c.get("/api/system/info"),
            c.get("/api/models/ref-model").json(),
        ):
            text = resp if isinstance(resp, str) else (resp.text if hasattr(resp, "text") else json.dumps(resp))
            assert value not in text
            assert value[:-4] not in text
        log_text = (wb.home / "logs" / "workbench.log").read_text(encoding="utf-8")
        assert value not in log_text and value[:-4] not in log_text
        conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
        audits = conn.execute("SELECT detail_json FROM audit_events").fetchall()
        conn.close()
        assert all(value not in (a[0] or "") for a in audits)
        from workbench.services import maintenance

        out = wb.tmp / "export-409.json"
        maintenance.export_dump(c.app.state.settings, out)
        dump_text = out.read_text(encoding="utf-8")
        assert value not in dump_text and "CUSTOM_API_KEY" in dump_text


def test_short_key_masked_tail_never_more_than_last4(wb):
    with wb.client() as c:
        assert c.post("/api/models", json=_openai_payload("short-y")).status_code == 201
        for value, tail in (("abcd", None), ("abcdefgh", "gh"), ("abcdefghijk", "jk"), ("abcdefghijkl", "ijkl")):
            r = c.put("/api/models/short-y/secret", json={"value": value})
            assert r.status_code == 200
            j = r.json()
            assert j["masked_tail"] == tail
            assert value not in r.text
            mdl = c.get("/api/models/short-y").json()
            assert mdl["masked_tail"] == tail and mdl["secret_configured"] is True


def test_keychain_per_model_selection_with_fake_keychain(wb, monkeypatch):
    import workbench.secrets as secrets_mod

    fake = FakeKeychain()
    monkeypatch.setattr(secrets_mod.subprocess, "run", fake.run)
    monkeypatch.delenv("WB_DISABLE_KEYCHAIN", raising=False)
    monkeypatch.delenv("WB_ALLOW_ENV_KEYS", raising=False)

    kc_secret = "kc-secret-value-9876"
    file_secret = "file-secret-value-4321"
    with wb.client(start_worker=False, config_patch={"disable_keychain": False}) as c:
        # 1) 逐条选择钥匙串
        r = c.post("/api/models", json=_openai_payload("kc-model", secret_source="keychain"))
        assert r.status_code == 201, r.text
        assert r.json()["secret_source"] == "keychain" and r.json()["secret_configured"] is False
        rs = c.put("/api/models/kc-model/secret", json={"value": kc_secret})
        assert rs.status_code == 200, rs.text
        assert rs.json()["masked_tail"] == "9876" and kc_secret not in rs.text
        service = "prompt-workbench-model-kc-model-api-key"
        assert fake.store.get(service) == kc_secret
        # 钥匙串来源不写本机密钥文件
        secrets_file = wb.home / "secrets.env"
        assert not secrets_file.exists() or kc_secret not in secrets_file.read_text(encoding="utf-8")
        mdl = c.get("/api/models/kc-model").json()
        assert mdl["secret_source"] == "keychain" and mdl["secret_configured"] is True
        assert mdl["masked_tail"] == "9876" and kc_secret not in json.dumps(mdl, ensure_ascii=False)
        # 日志/审计/导出无明文
        log_text = (wb.home / "logs" / "workbench.log").read_text(encoding="utf-8")
        assert kc_secret not in log_text and kc_secret[:-4] not in log_text
        conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
        audit_text = " ".join(r[0] or "" for r in conn.execute("SELECT detail_json FROM audit_events").fetchall())
        row = conn.execute("SELECT secret_name, secret_source FROM model_configs WHERE key='kc-model'").fetchone()
        conn.close()
        assert kc_secret not in audit_text and row == ("MODEL_KC_MODEL_API_KEY", "keychain")
        from workbench.services import maintenance

        out = wb.tmp / "export-409-kc.json"
        maintenance.export_dump(c.app.state.settings, out)
        assert kc_secret not in out.read_text(encoding="utf-8")

        # 2) 另一条模型选择默认本机只读密钥文件
        r2 = c.post("/api/models", json=_openai_payload("file-model"))
        assert r2.status_code == 201 and r2.json()["secret_source"] == "file"
        assert c.put("/api/models/file-model/secret", json={"value": file_secret}).status_code == 200
        assert file_secret in (wb.home / "secrets.env").read_text(encoding="utf-8")
        assert all(v != file_secret for v in fake.store.values())
        assert c.get("/api/models/file-model").json()["masked_tail"] == "4321"

        # 3) 删除钥匙串来源只删对应钥匙串条目
        rd = c.delete("/api/models/kc-model/secret")
        assert rd.status_code == 200 and rd.json()["configured"] is False
        assert service not in fake.store
        assert c.get("/api/models/kc-model").json()["secret_configured"] is False

        # 4) 切换来源（file → keychain）：未填值前视为未配置；填入值写钥匙串
        assert c.put("/api/models/file-model", json={"secret_source": "keychain"}).status_code == 200
        assert c.get("/api/models/file-model").json()["secret_configured"] is False
        assert c.put("/api/models/file-model/secret", json={"value": "switched-secret-5555"}).status_code == 200
        assert fake.store.get("prompt-workbench-model-file-model-api-key") == "switched-secret-5555"


def test_keychain_unavailable_returns_clear_error_without_crash(wb, monkeypatch):
    monkeypatch.delenv("WB_DISABLE_KEYCHAIN", raising=False)
    # 1) 配置禁用钥匙串（wb 默认 disable_keychain=True）
    with wb.client(start_worker=False, config_patch={"disable_keychain": True}) as c:
        assert c.post("/api/models", json=_openai_payload("kc-off", secret_source="keychain")).status_code == 201
        r = c.put("/api/models/kc-off/secret", json={"value": "should-not-save-1234"})
        assert r.status_code == 409, r.text
        err = r.json()["error"]
        assert err["code"] == "secret_keychain_unavailable"
        assert "钥匙串" in err["message"]
        assert "should-not-save-1234" not in r.text
        mdl = c.get("/api/models/kc-off").json()
        assert mdl["secret_configured"] is False and mdl["secret_source"] == "keychain"
        assert not (wb.home / "secrets.env").exists()

    # 2) 非 macOS 系统
    monkeypatch.setattr(sys, "platform", "linux")
    with wb.client(start_worker=False, config_patch={"disable_keychain": False}) as c:
        assert c.post("/api/models", json=_openai_payload("kc-linux", secret_source="keychain")).status_code == 201
        r2 = c.put("/api/models/kc-linux/secret", json={"value": "should-not-save-5678"})
        assert r2.status_code == 409, r2.text
        err2 = r2.json()["error"]
        assert err2["code"] == "secret_keychain_unavailable"
        assert "macOS" in err2["message"]
        assert c.get("/api/models/kc-linux").json()["secret_configured"] is False


def test_env_keys_not_read_by_default_only_with_explicit_switch(wb, monkeypatch):
    env_name = "MODEL_ENV_LIVE_API_KEY"
    env_val = "env-live-secret-4321"
    monkeypatch.setenv(env_name, env_val)
    monkeypatch.delenv("WB_ALLOW_ENV_KEYS", raising=False)
    with wb.client() as c:
        assert c.post("/api/models", json=_openai_payload("env-live")).status_code == 201
        m = c.get("/api/models/env-live").json()
        assert m["secret_source"] == "file"
        assert m["secret_configured"] is False and m["masked_tail"] is None
        # 环境变量默认不读，密钥文件也没有值
        assert not (wb.home / "secrets.env").exists()
        # 仅显式开关 WB_ALLOW_ENV_KEYS=1 才回退
        monkeypatch.setenv("WB_ALLOW_ENV_KEYS", "1")
        c.app.state.settings.secrets.clear_cache()
        m2 = c.get("/api/models/env-live").json()
        assert m2["secret_configured"] is True and m2["masked_tail"] == "4321"
        assert env_val not in c.get("/api/models/env-live").text
        monkeypatch.delenv("WB_ALLOW_ENV_KEYS", raising=False)
        c.app.state.settings.secrets.clear_cache()
        assert c.get("/api/models/env-live").json()["secret_configured"] is False


def test_default_backend_never_silently_reads_keychain_for_file_source(wb, monkeypatch):
    import workbench.secrets as secrets_mod

    fake = FakeKeychain()
    fake.store["prompt-workbench-silent-model-api-key"] = "keychain-silent-1234"
    monkeypatch.setattr(secrets_mod.subprocess, "run", fake.run)
    monkeypatch.delenv("WB_DISABLE_KEYCHAIN", raising=False)
    with wb.client(start_worker=False, config_patch={"disable_keychain": False}) as c:
        assert c.post("/api/models", json=_openai_payload("silent-model")).status_code == 201
        m = c.get("/api/models/silent-model").json()
        assert m["secret_source"] == "file"
        assert m["secret_configured"] is False  # file 来源不读钥匙串
        assert not any("silent-model" in " ".join(call) for call in fake.calls)


# ---------------------------------------------------------------- 003 迁移升级
def test_migration_003_adds_secret_columns_and_backfills_existing_rows(tmp_path, monkeypatch):
    from workbench.db import connect, migrate

    home = tmp_path / "upgrade-409"
    home.mkdir(mode=0o700)
    os.chmod(home, 0o700)
    conn = sqlite3.connect(str(home / "workbench.sqlite3"))
    conn.executescript((MIGRATIONS_DIR / "001_init.sql").read_text(encoding="utf-8"))
    conn.executescript((MIGRATIONS_DIR / "002_system_config.sql").read_text(encoding="utf-8"))
    conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    conn.executemany("INSERT INTO schema_migrations VALUES (?, '2026-12-29T00:00:00+08:00')", [(1,), (2,)])
    base_sql = (
        "INSERT INTO model_configs(key,display_name,backend_kind,enabled,is_default,capabilities_json,"
        "params_schema_json,default_params_json,backend_config_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
    )
    conn.execute(base_sql, ("old-openai", "旧文本", "openai_compat", 1, 1, '{"chat_rewrite":true}', "{}", "{}",
                            '{"base_url":"http://127.0.0.1:9/v1"}', "t", "t"))
    conn.execute(base_sql, ("old-http", "旧生图", "http_json", 1, 0, '{"modes":["t2i"]}', "{}", "{}",
                            '{"url":"http://127.0.0.1:9/g","headers":{"Authorization":"Bearer {{secret:IMG_KEY}}"}}', "t", "t"))
    conn.execute(base_sql, ("old-paid", "旧付费", "paid_imagegen", 1, 0, '{"modes":["t2i"]}', "{}", "{}",
                            '{"kind":"paid_imagegen"}', "t", "t"))
    conn.commit()
    conn.close()

    monkeypatch.setenv("WB_HOME", str(home))
    monkeypatch.setenv("WB_DISABLE_KEYCHAIN", "1")
    settings = Settings.load(home=home, overrides={"disable_keychain": True})
    assert migrate(settings) == [3]
    assert migrate(settings) == []

    conn = connect(settings)
    try:
        cols = {r["name"]: r for r in conn.execute("PRAGMA table_info(model_configs)").fetchall()}
        assert "secret_name" in cols and "secret_source" in cols
        rows = {r["key"]: r for r in conn.execute("SELECT * FROM model_configs").fetchall()}
        assert rows["old-openai"]["secret_name"] == "MODEL_OLD_OPENAI_API_KEY"
        assert rows["old-openai"]["secret_source"] == "file"
        assert rows["old-http"]["secret_name"] == "IMG_KEY"
        assert rows["old-http"]["secret_source"] == "file"
        assert rows["old-paid"]["secret_name"] is None
        assert rows["old-paid"]["secret_source"] == "external"
        # CHECK 约束生效
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE model_configs SET secret_source='vault' WHERE key='old-openai'"
            )
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


# ---------------------------------------------------------------- 可替换后端兼容
def test_replaceable_custom_backend_without_source_kwarg_still_supported(wb):
    from workbench.secrets import InMemorySecretBackend

    class LegacyBackend(InMemorySecretBackend):
        # 旧式实现只接受 name（不含 source 参数）
        def get(self, name):
            return super().get(name, "file")

        def status(self, name):
            return super().status(name, "file")

        def set(self, name, value):
            return super().set(name, value, "file")

        def delete(self, name):
            return super().delete(name, "file")

    legacy = LegacyBackend()
    settings = Settings.load(home=wb.home, overrides=wb.config(), secrets_backend=legacy)
    from workbench.api.app import create_app

    app = create_app(settings, start_worker=False)
    with WBClient(app, base_url="http://127.0.0.1:8765") as c:
        assert c.post("/api/models", json=_openai_payload("legacy-m")).status_code == 201
        r = c.put("/api/models/legacy-m/secret", json={"value": "legacy-secret-1234"})
        assert r.status_code == 200 and r.json()["masked_tail"] == "1234"
        assert c.get("/api/models/legacy-m").json()["secret_configured"] is True
        assert legacy.get("MODEL_LEGACY_M_API_KEY") == "legacy-secret-1234"
        assert not (wb.home / "secrets.env").exists()
