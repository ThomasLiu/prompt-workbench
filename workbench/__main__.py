"""CLI 入口：python -m workbench serve|migrate|gc|export。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import APP_VERSION
from .config import Settings
from .db import migrate
from .services import maintenance


def _cmd_migrate(args) -> int:
    settings = Settings.load()
    applied = migrate(settings)
    print(json.dumps({"wb_home": str(settings.home), "applied": applied}, ensure_ascii=False))
    return 0


def _cmd_gc(args) -> int:
    settings = Settings.load()
    if args.apply:
        res = maintenance.gc_apply(settings, min_age_days=args.days)
    else:
        res = maintenance.gc_preview(settings, min_age_days=args.days)
    out = {k: v for k, v in res.items() if k != "orphans"}
    out["dry_run"] = not args.apply
    out["orphans_sample"] = res.get("orphans", [])[:20]
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _cmd_export(args) -> int:
    settings = Settings.load()
    settings.ensure_dirs()
    out_path = args.out or str(settings.home / ("export-%s.json" % __import__("time").strftime("%Y%m%d-%H%M%S")))
    res = maintenance.export_dump(settings, out_path)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_serve(args) -> int:
    host = args.host
    loopback = {"127.0.0.1", "localhost", "::1"}
    token = args.token or ""
    if host not in loopback and not token:
        print("拒绝启动：--host 非回环地址时必须同时提供 --token", file=sys.stderr)
        return 2
    settings = Settings.load()
    settings.ensure_dirs()
    try:
        settings.validate_secrets()
    except Exception as e:
        print("拒绝启动：%s" % e, file=sys.stderr)
        return 2
    migrate(settings)
    import uvicorn

    from .api.app import create_app

    app = create_app(settings, start_worker=True, bind_host=host, bind_port=args.port, token=token)
    print(f"提示词工作台 v{APP_VERSION} → http://{host}:{args.port}  (WB_HOME={settings.home})")
    uvicorn.run(app, host=host, port=args.port, log_level="warning", access_log=False)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="workbench", description="OPC 提示词工作台 CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_serve = sub.add_parser("serve", help="启动本机 Web 服务")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--token", default="", help="访问令牌（非回环绑定必填）")
    p_serve.set_defaults(func=_cmd_serve)

    p_mig = sub.add_parser("migrate", help="执行数据库迁移")
    p_mig.set_defaults(func=_cmd_migrate)

    p_gc = sub.add_parser("gc", help="上传文件清理（默认只预览）")
    p_gc.add_argument("--dry-run", action="store_true", default=False)
    p_gc.add_argument("--apply", action="store_true", default=False)
    p_gc.add_argument("--days", type=int, default=None)
    p_gc.set_defaults(func=_cmd_gc)

    p_exp = sub.add_parser("export", help="导出数据库 JSON 备份")
    p_exp.add_argument("--out", default=None)
    p_exp.set_defaults(func=_cmd_export)

    args = ap.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
