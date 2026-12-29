"""配置、路径、密钥读取与日志。

- WB_HOME 默认 ~/.config/prompt-workbench（目录 0700，文件 0600），可用环境变量 WB_HOME 覆盖（测试用临时目录）。
- 密钥：优先 $WB_HOME/secrets.env（0600、属主校验、非符号链接）；其次 macOS Keychain（prompt-workbench-*）；
  进程环境变量仅当 WB_ALLOW_ENV_KEYS=1 时作为回退（默认关闭）。
- 例外：本机 cc-switch 代理的 ANTHROPIC_AUTH_TOKEN / ANTHROPIC_BASE_URL 只从进程环境读取（不落库/不落日志/不返回前端）。
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from . import APP_VERSION
from .util import redact

DEFAULT_CONFIG: dict[str, Any] = {
    "llm": {
        "kind": "anthropic_proxy",
        "base_url": "http://127.0.0.1:15721",
        "model": "claude-sonnet-5",
        "max_tokens": 1200,
        "timeout_s": 60,
        "context_turns": 10,
        "cost_cny_per_1k_in": 0.002,
        "cost_cny_per_1k_out": 0.008,
    },
    "vlm": {
        "kind": "openai_compat",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen3-vl-plus",
        "secret_name": "DASHSCOPE_API_KEY",
        "max_tokens": 600,
        "timeout_s": 45,
        "temperature": 0.1,
        "cost_cny_per_1k_in": 0.01,
        "cost_cny_per_1k_out": 0.03,
        "vlm_key": "dashscope-qwen-vl",
    },
    "aux_daily_cap_cny": 2.0,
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
}

# 密钥名 → Keychain service 名
KNOWN_KEYCHAIN_SERVICES = {
    "DASHSCOPE_API_KEY": "prompt-workbench-dashscope",
    "OPENAI_API_KEY": "prompt-workbench-openai",
    "DEEPSEEK_API_KEY": "prompt-workbench-deepseek",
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


class SecretError(RuntimeError):
    pass


class SecretsStore:
    """读取工作台自身密钥（绝不返回给前端；绝不写日志）。"""

    def __init__(self, settings: "Settings"):
        self.settings = settings
        self._cache: dict[str, str | None] = {}

    def _read_env_file(self) -> dict[str, str]:
        path = self.settings.secrets_path
        try:
            if not path.exists():
                return {}
            st = os.lstat(str(path))
            if stat.S_ISLNK(st.st_mode):
                return {}
            if st.st_uid != os.getuid():
                return {}
            if st.st_mode & 0o077:
                return {}
            text = path.read_text(encoding="utf-8")
        except OSError:
            return {}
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
        if name in self._cache:
            return self._cache[name]
        val: str | None = None
        env_file = self._read_env_file()
        if name in env_file and env_file[name]:
            val = env_file[name]
        if val is None:
            val = self._read_keychain(name)
        if val is None and os.environ.get("WB_ALLOW_ENV_KEYS") == "1":
            ev = os.environ.get(name)
            if ev:
                val = ev
        self._cache[name] = val
        return val

    def clear_cache(self) -> None:
        self._cache.clear()

    def configured(self, name: str) -> bool:
        return bool(self.get(name))

    def all_values(self) -> list[str]:
        """已配置的密钥值（用于脱敏）；不落盘、不外传。"""
        values: list[str] = []
        for k, v in self._read_env_file().items():
            if v and len(v) >= 4:
                values.append(v)
        for name in list(KNOWN_KEYCHAIN_SERVICES.keys()) + list(self._cache.keys()):
            v = self.get(name)
            if v and len(v) >= 4:
                values.append(v)
        return values

    def secret_names_in_text(self, text: str) -> list[str]:
        return sorted(set(re.findall(r"\{\{secret:([A-Za-z0-9_]+)\}\}", text or "")))


@dataclass
class Settings:
    home: Path
    config: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(DEFAULT_CONFIG))
    _secrets: SecretsStore | None = None
    _logger: logging.Logger | None = None

    @classmethod
    def load(cls, home: str | Path | None = None, overrides: dict | None = None) -> "Settings":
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
        return cls(home=h, config=cfg)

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
        for d in (self.home, self.uploads_dir, self.outputs_dir, self.tmp_dir, self.logs_dir):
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

    @property
    def secrets(self) -> SecretsStore:
        if self._secrets is None:
            self._secrets = SecretsStore(self)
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

    def llm_config(self) -> dict[str, Any]:
        return dict(self.config.get("llm") or {})

    def vlm_config(self) -> dict[str, Any]:
        return dict(self.config.get("vlm") or {})

    def safe_public_config(self) -> dict[str, Any]:
        """可展示给设置页的配置摘要（绝不含密钥值/明文 header）。"""
        llm = self.llm_config()
        vlm = self.vlm_config()
        return {
            "llm": {
                "kind": llm.get("kind"),
                "base_url": os.environ.get("ANTHROPIC_BASE_URL") or llm.get("base_url"),
                "model": llm.get("model"),
                "timeout_s": llm.get("timeout_s"),
                "context_turns": llm.get("context_turns"),
                "token_configured": bool(os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")),
                "token_source": "env:ANTHROPIC_AUTH_TOKEN（仅内存，不落库/日志）",
            },
            "vlm": {
                "kind": vlm.get("kind"),
                "base_url": vlm.get("base_url"),
                "model": vlm.get("model"),
                "secret_name": vlm.get("secret_name", "DASHSCOPE_API_KEY"),
                "key_configured": self.secrets.configured(str(vlm.get("secret_name", "DASHSCOPE_API_KEY"))),
                "key_source": "secrets.env(0600) / Keychain",
            },
            "aux_daily_cap_cny": self.config.get("aux_daily_cap_cny"),
            "max_n_per_generation": self.max_n,
            "paid_status_ttl_s": self.config.get("paid_status_ttl_s"),
            "imagegen_path": str(self.imagegen_path),
            "version": APP_VERSION,
        }
