"""密钥存取的可替换接口（SecretBackend）。

- 业务代码只依赖本接口：get / set / delete / status（含脱敏尾号）/ all_values。
- 默认实现 LocalSecretFileBackend（本机只读密钥文件）：
  * 值存 $WB_HOME/secrets.env：目录 0700、文件 0600、属主校验、非符号链接、原子写；
  * 默认读取只查该文件；只有模型配置 secret_source=keychain 时才显式走 macOS 钥匙串；
  * 进程环境变量默认不读，仅 WB_ALLOW_ENV_KEYS=1 显式开关时回退；
  * 尾号等元数据单独存 $WB_HOME/secret-meta.json（0600），不与模型配置混存、不入库、不含密钥值。
- 若密钥目录/文件/元数据不可信（权限不符/符号链接/属主不符/不可读）：
  启动期拒绝启动，运行期写入拒绝覆盖（SecretStoreError）。
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TYPE_CHECKING

from .util import now_iso, write_file_0600

if TYPE_CHECKING:  # pragma: no cover
    from .config import Settings

SECRET_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
SECRET_VALUE_RE = re.compile(r"^[\x21-\x7e]{4,512}$")

SECRET_SOURCES = ("file", "keychain", "external")
SECRET_SOURCE_LABELS = {
    "file": "本机只读密钥文件（默认）",
    "keychain": "系统钥匙串",
    "external": "由可选付费后端脚本自行管理",
}

SECRET_DIR_MODE = 0o700
SECRET_FILE_MODE = 0o600

KNOWN_KEYCHAIN_SERVICES = {
    "DASHSCOPE_API_KEY": "prompt-workbench-dashscope",
    "OPENAI_API_KEY": "prompt-workbench-openai",
    "DEEPSEEK_API_KEY": "prompt-workbench-deepseek",
}


class SecretValidationError(ValueError):
    pass


class SecretStoreError(RuntimeError):
    """密钥存储本身不可信（权限/属主/符号链接/读取失败）时拒绝覆盖。"""


class SecretStoreUnavailableError(SecretStoreError):
    """请求的密钥来源（如系统钥匙串）在当前环境不可用。"""


def validate_secret_name(name: str) -> str:
    if not isinstance(name, str) or not SECRET_NAME_RE.match(name):
        raise SecretValidationError("密钥名非法（需大写字母/数字/下划线）")
    return name


def validate_secret_value(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SecretValidationError("密钥不能为空")
    if value != value.strip():
        raise SecretValidationError("密钥含非法字符（不能包含空白、引号或控制字符）")
    if len(value) > 512:
        raise SecretValidationError("密钥过长（最多 512 字符）")
    if len(value) < 4:
        raise SecretValidationError("密钥过短（至少 4 个字符）")
    if '"' in value or "'" in value or not SECRET_VALUE_RE.match(value):
        raise SecretValidationError("密钥含非法字符（不能包含空白、引号或控制字符）")
    return value


def masked_tail_of(value: str | None) -> str | None:
    """脱敏尾号：≥12 位取末 4 位，8–11 位只取末 2 位，4–7 位不返回尾号。"""
    if not value:
        return None
    n = len(value)
    if n >= 12:
        return value[-4:]
    if n >= 8:
        return value[-2:]
    return None


def _secret_dir_state(path: Path) -> tuple[str, str]:
    """返回 ("missing"|"ok"|"unsafe", reason)。目录必须 0700、属主当前用户、非符号链接。"""
    try:
        st = os.lstat(str(path))
    except FileNotFoundError:
        return "missing", ""
    except OSError as e:
        return "unsafe", "无法读取目录状态（%s）" % type(e).__name__
    if stat.S_ISLNK(st.st_mode):
        return "unsafe", "目录是符号链接"
    if not stat.S_ISDIR(st.st_mode):
        return "unsafe", "不是目录"
    if st.st_uid != os.getuid():
        return "unsafe", "属主不是当前用户"
    mode = stat.S_IMODE(st.st_mode)
    if mode != SECRET_DIR_MODE:
        return "unsafe", "权限不符（需 0700，当前 %04o）" % mode
    if not os.access(str(path), os.R_OK | os.W_OK | os.X_OK):
        return "unsafe", "不可读写"
    return "ok", ""


def _secret_file_state(path: Path) -> tuple[str, str]:
    """返回 ("missing"|"ok"|"unsafe", reason)。文件必须 0600、属主当前用户、非符号链接、可读。"""
    try:
        st = os.lstat(str(path))
    except FileNotFoundError:
        return "missing", ""
    except OSError as e:
        return "unsafe", "无法读取文件状态（%s）" % type(e).__name__
    if stat.S_ISLNK(st.st_mode):
        return "unsafe", "文件是符号链接"
    if not stat.S_ISREG(st.st_mode):
        return "unsafe", "不是普通文件"
    if st.st_uid != os.getuid():
        return "unsafe", "属主不是当前用户"
    mode = stat.S_IMODE(st.st_mode)
    if mode != SECRET_FILE_MODE:
        return "unsafe", "权限不符（需 0600，当前 %04o）" % mode
    try:
        with open(str(path), "rb") as fh:
            fh.read(1)
    except OSError as e:
        return "unsafe", "不可读（%s）" % type(e).__name__
    return "ok", ""


def _create_private_dir(path: Path) -> None:
    path.mkdir(parents=True, mode=SECRET_DIR_MODE, exist_ok=True)
    # umask 只能收紧权限，这里再显式 chmod 0700 并交由 _secret_dir_state 复核
    os.chmod(str(path), SECRET_DIR_MODE)


def validate_secret_store(settings: "Settings") -> None:
    """启动期硬校验：密钥目录 0700、密钥文件/元数据 0600；不符则拒绝启动。"""
    home = settings.home
    state, reason = _secret_dir_state(home)
    if state == "missing":
        _create_private_dir(home)
        state, reason = _secret_dir_state(home)
    if state != "ok":
        raise SecretStoreError(
            "密钥目录 %s 不可信（%s）；要求目录权限 0700、属主为当前用户且不是符号链接。拒绝启动。"
            % (home, reason)
        )
    for label, path in (("密钥文件", settings.secrets_path), ("密钥元数据文件", home / "secret-meta.json")):
        fstate, freason = _secret_file_state(path)
        if fstate == "unsafe":
            raise SecretStoreError(
                "%s %s 不可信（%s）；要求文件权限 0600、属主为当前用户且不是符号链接。拒绝启动。"
                % (label, path, freason)
            )


@dataclass
class SecretStatus:
    name: str
    configured: bool
    masked_tail: str | None = None
    updated_at: str | None = None
    source: str = "file"

    def to_dict(self) -> dict[str, Any]:
        return {
            "secret_name": self.name,
            "configured": bool(self.configured),
            "masked_tail": self.masked_tail if self.configured else None,
            "updated_at": self.updated_at,
        }


class SecretBackend(ABC):
    """密钥后端接口。绝不在日志/响应/审计中暴露密钥值。"""

    @abstractmethod
    def get(self, name: str, source: str = "file") -> str | None: ...

    @abstractmethod
    def set(self, name: str, value: str, source: str = "file") -> SecretStatus: ...

    @abstractmethod
    def delete(self, name: str, source: str = "file") -> bool: ...

    @abstractmethod
    def status(self, name: str, source: str = "file") -> SecretStatus: ...

    @abstractmethod
    def all_values(self) -> list[str]: ...

    def clear_cache(self) -> None:  # pragma: no cover - 默认无缓存
        return None

    def configured(self, name: str, source: str = "file") -> bool:
        return bool(self.get(name, source=source))

    def secret_names_in_text(self, text: str) -> list[str]:
        return sorted(set(re.findall(r"\{\{secret:([A-Za-z0-9_]+)\}\}", text or "")))


def _call_with_source(fn, name: str, source: str, *args):
    """兼容未声明 source 参数的自定义 SecretBackend 实现。"""
    try:
        return fn(name, *args, source=source)
    except TypeError:
        return fn(name, *args)


def secret_get(backend: SecretBackend, name: str, source: str = "file") -> str | None:
    return _call_with_source(backend.get, name, source or "file")


def secret_status(backend: SecretBackend, name: str, source: str = "file") -> SecretStatus:
    return _call_with_source(backend.status, name, source or "file")


def secret_set(backend: SecretBackend, name: str, value: str, source: str = "file") -> SecretStatus:
    return _call_with_source(backend.set, name, source or "file", value)


def secret_delete(backend: SecretBackend, name: str, source: str = "file") -> bool:
    return _call_with_source(backend.delete, name, source or "file")


class LocalSecretFileBackend(SecretBackend):
    """默认后端（本机只读密钥文件）：secrets.env（0600）+ secret-meta.json 元数据。

    默认只读文件；仅 source=keychain 时显式走 macOS 钥匙串；环境变量仅在
    WB_ALLOW_ENV_KEYS=1 时回退，不再静默混读 Keychain/env。
    """

    def __init__(self, settings: "Settings"):
        self.settings = settings
        self._cache: dict[tuple[str, str], str | None] = {}

    # ---------- 路径 / 状态 ----------
    def _secret_dir(self) -> Path:
        return self.settings.home

    def _meta_path(self) -> Path:
        return self.settings.home / "secret-meta.json"

    def _env_file_state(self) -> tuple[str, str]:
        """返回 ("missing"|"ok"|"unsafe", reason)。同时校验密钥目录与密钥文件。"""
        dstate, dreason = _secret_dir_state(self._secret_dir())
        if dstate == "unsafe":
            return "unsafe", "密钥目录不可信（%s）" % dreason
        if dstate == "missing":
            return "missing", ""
        return _secret_file_state(self.settings.secrets_path)

    def _ensure_dir_for_write(self) -> None:
        dstate, dreason = _secret_dir_state(self._secret_dir())
        if dstate == "missing":
            _create_private_dir(self._secret_dir())
            dstate, dreason = _secret_dir_state(self._secret_dir())
        if dstate != "ok":
            raise SecretStoreError(
                "密钥目录 %s 不可信（%s），拒绝写入；请修复权限为 0700、属主为当前用户并确保不是符号链接"
                % (self._secret_dir(), dreason)
            )

    def _read_env_file_checked(self) -> dict[str, str]:
        state, reason = self._env_file_state()
        if state == "missing":
            return {}
        if state != "ok":
            raise SecretStoreError(
                "密钥文件 %s 不可信（%s），拒绝覆盖；请修复权限为 0600、目录为 0700、属主为当前用户并确保不是符号链接后再保存"
                % (self.settings.secrets_path, reason)
            )
        return self._parse_env_file()

    def _parse_env_file(self) -> dict[str, str]:
        try:
            text = self.settings.secrets_path.read_text(encoding="utf-8")
        except OSError as e:
            raise SecretStoreError(
                "无法读取密钥文件 %s（%s），拒绝覆盖；请修复权限后重试"
                % (self.settings.secrets_path, type(e).__name__)
            )
        out: dict[str, str] = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k:
                out[k] = v
        return out

    def _read_env_file(self) -> dict[str, str]:
        try:
            return self._read_env_file_checked()
        except SecretStoreError:
            return {}

    def _write_env_file(self, values: dict[str, str]) -> None:
        lines = ["# prompt-workbench secrets (0600) — 由系统配置页写入，请勿提交到版本库"]
        for k in sorted(values):
            lines.append("%s=%s" % (k, values[k]))
        write_file_0600(self.settings.secrets_path, ("\n".join(lines) + "\n").encode("utf-8"))

    def _read_meta(self) -> dict[str, Any]:
        path = self._meta_path()
        state, _reason = _secret_file_state(path)
        if state != "ok":
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _meta_for_write(self) -> dict[str, Any]:
        self._ensure_dir_for_write()
        path = self._meta_path()
        state, reason = _secret_file_state(path)
        if state == "unsafe":
            raise SecretStoreError(
                "密钥元数据文件 %s 不可信（%s），拒绝覆盖；请修复权限为 0600、属主为当前用户并确保不是符号链接"
                % (path, reason)
            )
        if state == "missing":
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write_meta(self, meta: dict[str, Any]) -> None:
        write_file_0600(self._meta_path(), json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))

    @staticmethod
    def _env_allowed() -> bool:
        return os.environ.get("WB_ALLOW_ENV_KEYS") == "1"

    # ---------- 系统钥匙串（显式逐条选用） ----------
    def keychain_available(self) -> tuple[bool, str]:
        if self.settings.config.get("disable_keychain") or os.environ.get("WB_DISABLE_KEYCHAIN") == "1":
            return False, "已禁用系统钥匙串（disable_keychain / WB_DISABLE_KEYCHAIN）"
        if sys.platform != "darwin":
            return False, "当前系统不是 macOS，不支持系统钥匙串"
        return True, ""

    @staticmethod
    def _keychain_service(name: str) -> str:
        return KNOWN_KEYCHAIN_SERVICES.get(name, "prompt-workbench-" + name.lower().replace("_", "-"))

    def _read_keychain(self, name: str) -> str | None:
        ok, _reason = self.keychain_available()
        if not ok:
            return None
        service = self._keychain_service(name)
        try:
            res = subprocess.run(
                ["security", "find-generic-password", "-s", service, "-w"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        except Exception:
            return None
        return None

    def _write_keychain(self, name: str, value: str) -> None:
        ok, reason = self.keychain_available()
        if not ok:
            raise SecretStoreUnavailableError("系统钥匙串不可用：%s" % reason)
        service = self._keychain_service(name)
        try:
            res = subprocess.run(
                ["security", "add-generic-password", "-U", "-s", service, "-a", "prompt-workbench", "-w", value],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except FileNotFoundError:
            raise SecretStoreUnavailableError("系统钥匙串不可用：未找到 security 命令")
        except Exception as e:  # noqa: BLE001
            raise SecretStoreUnavailableError("系统钥匙串不可用：调用 security 失败（%s）" % type(e).__name__)
        if res.returncode != 0:
            raise SecretStoreError(
                "写入系统钥匙串失败（service=%s, exit=%s）；请检查钥匙串是否已解锁" % (service, res.returncode)
            )

    def _delete_keychain(self, name: str) -> bool:
        ok, reason = self.keychain_available()
        if not ok:
            raise SecretStoreUnavailableError("系统钥匙串不可用：%s" % reason)
        service = self._keychain_service(name)
        try:
            res = subprocess.run(
                ["security", "delete-generic-password", "-s", service],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except FileNotFoundError:
            raise SecretStoreUnavailableError("系统钥匙串不可用：未找到 security 命令")
        except Exception as e:  # noqa: BLE001
            raise SecretStoreUnavailableError("系统钥匙串不可用：调用 security 失败（%s）" % type(e).__name__)
        return res.returncode == 0

    # ---------- 读取 ----------
    def get(self, name: str, source: str = "file") -> str | None:
        source = source or "file"
        if source == "external":
            return None
        if source == "keychain":
            cache_key = ("keychain", name)
            if cache_key in self._cache:
                return self._cache[cache_key]
            val = self._read_keychain(name)
            if val is None and self._env_allowed():
                ev = os.environ.get(name)
                if ev:
                    val = ev
            self._cache[cache_key] = val
            return val
        # 默认：本机只读密钥文件（每次重读，便于本地手工/脚本更新密钥）
        file_values = self._read_env_file()
        if file_values.get(name):
            return file_values[name]
        if self._env_allowed():
            cache_key = ("env", name)
            if cache_key in self._cache:
                return self._cache[cache_key]
            ev = os.environ.get(name)
            val = ev if ev else None
            self._cache[cache_key] = val
            return val
        return None

    def clear_cache(self) -> None:
        self._cache.clear()

    # ---------- 写入 / 删除 / 状态 ----------
    def set(self, name: str, value: str, source: str = "file") -> SecretStatus:
        validate_secret_name(name)
        value = validate_secret_value(value)
        source = source or "file"
        if source not in ("file", "keychain"):
            raise SecretValidationError("不支持的密钥来源：%s" % source)
        self._ensure_dir_for_write()
        meta = self._meta_for_write()
        ts = now_iso()
        tail = masked_tail_of(value)
        if source == "keychain":
            self._write_keychain(name, value)
            self._cache[("keychain", name)] = value
        else:
            # 文件存在但不可信时拒绝覆盖，避免丢失既有密钥
            values = self._read_env_file_checked()
            values[name] = value
            self._write_env_file(values)
            self._cache.pop(("env", name), None)
        meta[name] = {"masked_tail": tail, "updated_at": ts, "source": source}
        self._write_meta(meta)
        return SecretStatus(name=name, configured=True, masked_tail=tail, updated_at=ts, source=source)

    def delete(self, name: str, source: str = "file") -> bool:
        source = source or "file"
        if source == "external":
            return False
        if source == "keychain":
            existed = self._delete_keychain(name)
            self._cache.pop(("keychain", name), None)
            meta = self._meta_for_write() if self._secret_dir_state_ok() else {}
        else:
            dstate, dreason = _secret_dir_state(self._secret_dir())
            if dstate == "missing":
                return False
            if dstate != "ok":
                raise SecretStoreError(
                    "密钥目录 %s 不可信（%s），拒绝写入；请修复权限为 0700、属主为当前用户并确保不是符号链接"
                    % (self._secret_dir(), dreason)
                )
            values = self._read_env_file_checked()
            existed = bool(values.pop(name, ""))
            if existed:
                self._write_env_file(values)
            meta = self._meta_for_write()
        if name in meta:
            meta.pop(name, None)
            self._write_meta(meta)
        self._cache.pop(("env", name), None)
        return existed

    def _secret_dir_state_ok(self) -> bool:
        return _secret_dir_state(self._secret_dir())[0] == "ok"

    def status(self, name: str, source: str = "file") -> SecretStatus:
        source = source or "file"
        value = self.get(name, source=source)
        if not value:
            return SecretStatus(name=name, configured=False, source=source)
        tail = masked_tail_of(value)
        meta = self._read_meta()
        entry = meta.get(name) if isinstance(meta.get(name), dict) else {}
        updated_at = entry.get("updated_at")
        if entry.get("masked_tail") != tail:
            try:
                meta = self._meta_for_write()
                prev = meta.get(name) if isinstance(meta.get(name), dict) else {}
                meta[name] = {
                    "masked_tail": tail,
                    "updated_at": prev.get("updated_at") or now_iso(),
                    "source": source,
                }
                self._write_meta(meta)
            except Exception:
                pass
        return SecretStatus(name=name, configured=True, masked_tail=tail, updated_at=updated_at, source=source)

    def all_values(self) -> list[str]:
        """已配置的密钥值（仅用于日志脱敏）；不落盘、不外传。"""
        values: list[str] = []

        def _add(v: str | None) -> None:
            if v and len(v) >= 4 and v not in values:
                values.append(v)

        for _k, v in self._read_env_file().items():
            _add(v)
        ok, _reason = self.keychain_available()
        if ok:
            names = set(KNOWN_KEYCHAIN_SERVICES.keys())
            meta = self._read_meta()
            for n, entry in meta.items():
                if isinstance(entry, dict) and entry.get("source") == "keychain":
                    names.add(str(n))
            for (src, n) in self._cache.keys():
                if src == "keychain":
                    names.add(n)
            for name in names:
                _add(self._read_keychain(name))
        for (src, _n), v in self._cache.items():
            if src == "env":
                _add(v)
        return values


# 兼容旧名：默认后端即本机只读密钥文件后端
FileSecretBackend = LocalSecretFileBackend


class InMemorySecretBackend(SecretBackend):
    """内存替身（测试/可替换后端示例）：不触碰文件、Keychain 或环境变量。"""

    def __init__(self, initial: dict[str, str] | None = None):
        self._values: dict[tuple[str, str], str] = {}
        self._meta: dict[tuple[str, str], dict[str, Any]] = {}
        for name, value in dict(initial or {}).items():
            self._values[("file", name)] = value
            self._meta[("file", name)] = {"masked_tail": masked_tail_of(value), "updated_at": now_iso(), "source": "file"}

    def get(self, name: str, source: str = "file") -> str | None:
        return self._values.get((source or "file", name))

    def set(self, name: str, value: str, source: str = "file") -> SecretStatus:
        validate_secret_name(name)
        value = validate_secret_value(value)
        source = source or "file"
        ts = now_iso()
        self._values[(source, name)] = value
        tail = masked_tail_of(value)
        self._meta[(source, name)] = {"masked_tail": tail, "updated_at": ts, "source": source}
        return SecretStatus(name=name, configured=True, masked_tail=tail, updated_at=ts, source=source)

    def delete(self, name: str, source: str = "file") -> bool:
        key = (source or "file", name)
        existed = key in self._values
        self._values.pop(key, None)
        self._meta.pop(key, None)
        return existed

    def status(self, name: str, source: str = "file") -> SecretStatus:
        key = (source or "file", name)
        value = self._values.get(key)
        if not value:
            return SecretStatus(name=name, configured=False, source=source or "file")
        entry = self._meta.get(key) or {}
        return SecretStatus(
            name=name,
            configured=True,
            masked_tail=entry.get("masked_tail") or masked_tail_of(value),
            updated_at=entry.get("updated_at"),
            source=source or "file",
        )

    def all_values(self) -> list[str]:
        return [v for v in self._values.values() if v and len(v) >= 4]
