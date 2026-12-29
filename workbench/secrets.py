"""密钥存取的可替换接口（SecretBackend）。

- 业务代码只依赖本接口：get / set / delete / status（含脱敏尾号）/ all_values。
- 默认实现 FileSecretBackend：值存 $WB_HOME/secrets.env（0600、属主校验、非符号链接），
  兼容读取 macOS Keychain 与（仅 WB_ALLOW_ENV_KEYS=1 时）进程环境变量；
  尾号等元数据单独存 $WB_HOME/secret-meta.json（0600），不与模型配置混存、不入库。
- 具体存放位置/加密方式/最终表结构待后续调研结论再定；届时替换本后端即可。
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

KNOWN_KEYCHAIN_SERVICES = {
    "DASHSCOPE_API_KEY": "prompt-workbench-dashscope",
    "OPENAI_API_KEY": "prompt-workbench-openai",
    "DEEPSEEK_API_KEY": "prompt-workbench-deepseek",
}


class SecretValidationError(ValueError):
    pass


class SecretStoreError(RuntimeError):
    """密钥存储本身不可信（权限/属主/符号链接/读取失败）时拒绝覆盖。"""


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


@dataclass
class SecretStatus:
    name: str
    configured: bool
    masked_tail: str | None = None
    updated_at: str | None = None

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
    def get(self, name: str) -> str | None: ...

    @abstractmethod
    def set(self, name: str, value: str) -> SecretStatus: ...

    @abstractmethod
    def delete(self, name: str) -> bool: ...

    @abstractmethod
    def status(self, name: str) -> SecretStatus: ...

    @abstractmethod
    def all_values(self) -> list[str]: ...

    def clear_cache(self) -> None:  # pragma: no cover - 默认无缓存
        return None

    def configured(self, name: str) -> bool:
        return bool(self.get(name))

    def secret_names_in_text(self, text: str) -> list[str]:
        return sorted(set(re.findall(r"\{\{secret:([A-Za-z0-9_]+)\}\}", text or "")))


class FileSecretBackend(SecretBackend):
    """默认后端：secrets.env（0600）+ Keychain/可选 env 读取 + secret-meta.json 元数据。"""

    def __init__(self, settings: "Settings"):
        self.settings = settings
        self._cache: dict[str, str | None] = {}

    # ---------- 读取 ----------
    def _env_file_state(self) -> tuple[str, str]:
        """返回 ("missing"|"ok"|"unsafe", reason)。"""
        path = self.settings.secrets_path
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
        if st.st_mode & 0o077:
            return "unsafe", "权限过宽（需 0600）"
        return "ok", ""

    def _read_env_file_checked(self) -> dict[str, str]:
        state, reason = self._env_file_state()
        if state == "missing":
            return {}
        if state != "ok":
            raise SecretStoreError(
                "密钥文件 %s 不可信（%s），拒绝覆盖；请修复权限为 0600、属主为当前用户并确保不是符号链接后再保存"
                % (self.settings.secrets_path, reason)
            )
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

    def _meta_path(self) -> Path:
        return self.settings.home / "secret-meta.json"

    def _read_meta(self) -> dict[str, Any]:
        path = self._meta_path()
        try:
            st = os.lstat(str(path))
            if stat.S_ISLNK(st.st_mode) or st.st_uid != os.getuid() or (st.st_mode & 0o077):
                return {}
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write_meta(self, meta: dict[str, Any]) -> None:
        write_file_0600(self._meta_path(), json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))

    def _read_keychain(self, name: str) -> str | None:
        if self.settings.config.get("disable_keychain") or os.environ.get("WB_DISABLE_KEYCHAIN") == "1":
            return None
        if sys.platform != "darwin":
            return None
        service = KNOWN_KEYCHAIN_SERVICES.get(name, "prompt-workbench-" + name.lower().replace("_", "-"))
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

    def get(self, name: str) -> str | None:
        # 文件来源每次重读（便于本地手工/脚本更新密钥）；仅对 Keychain/环境变量回退做缓存
        env_file = self._read_env_file()
        if name in env_file and env_file[name]:
            return env_file[name]
        if name in self._cache:
            return self._cache[name]
        val = self._read_keychain(name)
        if val is None and os.environ.get("WB_ALLOW_ENV_KEYS") == "1":
            ev = os.environ.get(name)
            if ev:
                val = ev
        self._cache[name] = val
        return val

    def clear_cache(self) -> None:
        self._cache.clear()

    # ---------- 写入 / 删除 / 状态 ----------
    def set(self, name: str, value: str) -> SecretStatus:
        validate_secret_name(name)
        value = validate_secret_value(value)
        # 文件存在但不可信（符号链接/属主不符/权限过宽/读取失败）时拒绝覆盖，避免丢失既有密钥
        values = self._read_env_file_checked()
        values[name] = value
        self._write_env_file(values)
        ts = now_iso()
        meta = self._read_meta()
        meta[name] = {"masked_tail": masked_tail_of(value), "updated_at": ts}
        self._write_meta(meta)
        self._cache[name] = value
        return SecretStatus(name=name, configured=True, masked_tail=masked_tail_of(value), updated_at=ts)

    def delete(self, name: str) -> bool:
        values = self._read_env_file()
        existed = name in values and bool(values.pop(name, ""))
        if existed:
            self._write_env_file(values)
        meta = self._read_meta()
        if name in meta:
            meta.pop(name, None)
            self._write_meta(meta)
        self._cache.pop(name, None)
        if not existed:
            # Keychain/env 来源无法安全删除，但本接口只清除工作台自有存储
            existed = False
        return existed

    def status(self, name: str) -> SecretStatus:
        value = self.get(name)
        if not value:
            return SecretStatus(name=name, configured=False)
        meta = self._read_meta()
        entry = meta.get(name) if isinstance(meta.get(name), dict) else {}
        tail = entry.get("masked_tail")
        if not tail:
            tail = masked_tail_of(value)
            if tail:
                meta[name] = {"masked_tail": tail, "updated_at": now_iso()}
                try:
                    self._write_meta(meta)
                except OSError:
                    pass
        return SecretStatus(name=name, configured=True, masked_tail=tail, updated_at=entry.get("updated_at"))

    def all_values(self) -> list[str]:
        """已配置的密钥值（仅用于日志脱敏）；不落盘、不外传。"""
        values: list[str] = []
        for _k, v in self._read_env_file().items():
            if v and len(v) >= 4:
                values.append(v)
        for name in list(KNOWN_KEYCHAIN_SERVICES.keys()) + list(self._cache.keys()):
            v = self.get(name)
            if v and len(v) >= 4:
                values.append(v)
        return values


class InMemorySecretBackend(SecretBackend):
    """内存替身（测试/可替换后端示例）：不触碰文件、Keychain 或环境变量。"""

    def __init__(self, initial: dict[str, str] | None = None):
        self._values: dict[str, str] = dict(initial or {})
        self._meta: dict[str, dict[str, Any]] = {}
        for name, value in self._values.items():
            self._meta[name] = {"masked_tail": masked_tail_of(value), "updated_at": now_iso()}

    def get(self, name: str) -> str | None:
        return self._values.get(name)

    def set(self, name: str, value: str) -> SecretStatus:
        validate_secret_name(name)
        value = validate_secret_value(value)
        ts = now_iso()
        self._values[name] = value
        tail = masked_tail_of(value)
        self._meta[name] = {"masked_tail": tail, "updated_at": ts}
        return SecretStatus(name=name, configured=True, masked_tail=tail, updated_at=ts)

    def delete(self, name: str) -> bool:
        existed = name in self._values
        self._values.pop(name, None)
        self._meta.pop(name, None)
        return existed

    def status(self, name: str) -> SecretStatus:
        value = self._values.get(name)
        if not value:
            return SecretStatus(name=name, configured=False)
        entry = self._meta.get(name) or {}
        return SecretStatus(
            name=name,
            configured=True,
            masked_tail=entry.get("masked_tail") or masked_tail_of(value),
            updated_at=entry.get("updated_at"),
        )

    def all_values(self) -> list[str]:
        return [v for v in self._values.values() if v and len(v) >= 4]
