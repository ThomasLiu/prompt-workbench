"""配置、路径、密钥读取与日志。

- WB_HOME 默认 ~/.config/prompt-workbench（目录 0700，文件 0600），可用环境变量 WB_HOME 覆盖（测试用临时目录）。
- 密钥存取统一经 workbench.secrets.SecretBackend（默认 LocalSecretFileBackend：本机只读密钥文件 secrets.env 0600；
  钥匙串仅在模型逐条 secret_source=keychain 时使用；环境变量默认不读，仅 WB_ALLOW_ENV_KEYS=1 显式回退）。
- 模型（含对话改写、反推提示词）一律来自工作台自己的 model_configs + 能力指派；不再读取 config.json 的 llm/vlm 通道。
"""

from __future__ import annotations

import copy
import json
import logging
import os
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from . import APP_VERSION
from .secrets import KNOWN_KEYCHAIN_SERVICES, LocalSecretFileBackend, SecretBackend, SecretStatus, validate_secret_store
from .util import redact

__all__ = [
    "DEFAULT_CONFIG",
    "KNOWN_KEYCHAIN_SERVICES",
    "SecretBackend",
    "SecretStatus",
    "Settings",
    "deep_merge",
    "repo_root",
]

DEFAULT_CONFIG: dict[str, Any] = {
    "context_turns": 10,
    "max_n_per_generation": 4,
    "paid_status_ttl_s": 10.0,
    "paid_status_timeout_s": 20.0,
    "imagegen_path": "scripts/paid/imagegen.py",
    "paid_guard_path": "",  # 空 = 与 imagegen 同目录的 paid_guard.py
    "throttle_min_interval_s": 10.0,
    "requeue_delay_s": 15.0,
    "queue_max_rate_retries": 20,
    "queue_poll_interval_s": 0.25,
    "imagegen_timeout_s": 690.0,
    "upload_max_bytes": 10 * 1024 * 1024,
    "gc_min_age_days": 30,
    "extra_allowed_hosts": [],
    "disable_keychain": False,
    "llm_system_prompt": "",
    # item 472 通用工作台：对话助手投递 / 服务商探针 / 评审叠加预览图
    "assistant_delivery_backend": "orca",  # orca | mock | command
    "assistant_delivery_command": [],
    "assistant_delivery_timeout_s": 15.0,
    "assistant_delivery_mock_result": "ok",  # ok | fail | timeout | not_found
    "assistant_delivery_mock_auto_reply": False,
    "orca_cli_path": "orca",
    "provider_http_timeout_s": 30.0,
    "overlay_max_bytes": 10 * 1024 * 1024,
}

_LOGGER_NAME = "workbench"


def _default_home() -> Path:
    env = os.environ.get("WB_HOME")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".config" / "prompt-workbench"


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def repo_root() -> Path:
    # 定位项目根：含 pyproject.toml 的目录；若位于 <repo>/tools/prompt-workbench 则回到仓库根
    here = Path(__file__).resolve()
    for d in here.parents:
        if (d / "pyproject.toml").is_file():
            if d.parent.name == "tools" and (d.parent.parent / ".git").exists():
                return d.parent.parent
            return d
    return here.parents[1]


@dataclass
class Settings:
    home: Path
    config: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(DEFAULT_CONFIG))
    _secrets: SecretBackend | None = None
    _logger: logging.Logger | None = None

    @classmethod
    def load(
        cls,
        home: str | Path | None = None,
        overrides: dict | None = None,
        *,
        secrets_backend: SecretBackend | None = None,
    ) -> "Settings":
        h = Path(home).expanduser() if home is not None else _default_home()
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg_path = h / "config.json"
        if cfg_path.is_file():
            try:
                loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cfg = deep_merge(cfg, loaded)
            except Exception:
                # 配置坏不阻止启动（保留默认值），但记录在 log
                pass
        if overrides:
            cfg = deep_merge(cfg, overrides)
        s = cls(home=h, config=cfg)
        s._secrets = secrets_backend
        return s

    # ---- 目录与路径 ----
    @property
    def db_path(self) -> Path:
        return self.home / "workbench.sqlite3"

    @property
    def uploads_dir(self) -> Path:
        return self.home / "uploads"

    @property
    def outputs_dir(self) -> Path:
        return self.home / "outputs"

    @property
    def tmp_dir(self) -> Path:
        return self.home / "tmp"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def secrets_path(self) -> Path:
        return self.home / "secrets.env"

    @property
    def log_path(self) -> Path:
        return self.logs_dir / "workbench.log"

    @property
    def imagegen_path(self) -> Path:
        p = Path(str(self.config.get("imagegen_path") or DEFAULT_CONFIG["imagegen_path"])).expanduser()
        if not p.is_absolute():
            p = repo_root() / p
        return p

    @property
    def paid_guard_path(self) -> Path:
        raw = str(self.config.get("paid_guard_path") or "").strip()
        if raw:
            p = Path(raw).expanduser()
            return p if p.is_absolute() else repo_root() / p
        return self.imagegen_path.parent / "paid_guard.py"

    @property
    def max_n(self) -> int:
        try:
            return max(1, min(10, int(self.config.get("max_n_per_generation", 4))))
        except Exception:
            return 4

    def ensure_dirs(self) -> None:
        # 密钥目录（WB_HOME）：不存在时以 0700 新建；已存在则不改权限，由启动校验拒绝不符合 0700 的目录
        if not self.home.exists() and not self.home.is_symlink():
            self.home.mkdir(parents=True, mode=0o700, exist_ok=True)
            try:
                os.chmod(str(self.home), 0o700)
            except OSError:
                pass
        if not self.home.is_dir() or self.home.is_symlink():
            # 由 validate_secret_store() 给出明确拒绝原因，避免在坏路径下继续建子目录
            return
        for d in (self.uploads_dir, self.outputs_dir, self.tmp_dir, self.logs_dir):
            d.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(str(d), 0o700)
            except OSError:
                pass
        (self.tmp_dir / "out").mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(str(self.tmp_dir / "out"), 0o700)
        except OSError:
            pass

    def validate_secrets(self) -> None:
        validate_secret_store(self)

    @property
    def secrets(self) -> SecretBackend:
        if self._secrets is None:
            self._secrets = LocalSecretFileBackend(self)
        return self._secrets

    # ---- 日志 ----
    def logger(self) -> logging.Logger:
        if self._logger is not None:
            return self._logger
        lg = logging.getLogger(f"{_LOGGER_NAME}.{id(self)}")
        lg.setLevel(logging.INFO)
        lg.propagate = False
        try:
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(str(self.logs_dir), 0o700)
            handler = RotatingFileHandler(
                str(self.log_path), maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
            )
            try:
                os.chmod(str(self.log_path), 0o600)
            except OSError:
                pass
        except Exception:
            handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        lg.addHandler(handler)
        self._logger = lg
        return lg

    def log(self, message: str, level: int = logging.INFO) -> None:
        """写运行日志：调用方只能传方法/路径模板/状态码/耗时/元数据，禁止传 prompt/token 正文。"""
        try:
            lg = self.logger()
            safe = redact(message, self.secrets.all_values(), limit=2000)
            lg.log(level, safe)
        except Exception:
            pass

    def safe_public_config(self) -> dict[str, Any]:
        """可展示给设置/状态页的配置摘要（绝不含密钥值/明文 header）。"""
        return {
            "version": APP_VERSION,
            "max_n_per_generation": self.max_n,
            "context_turns": max(1, int(self.config.get("context_turns", 10) or 10)),
            "optional_paid_imagegen_path": str(self.imagegen_path),
        }
