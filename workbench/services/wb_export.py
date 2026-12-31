"""定稿集导出与单张下载（item 472 §4.6 F12–F13）。"""

from __future__ import annotations

import io
import json
import os
import sqlite3
import zipfile
from typing import Any

from ..api.actor import require_owner
from ..api.errors import ApiError, conflict, not_found
from ..config import Settings
from ..util import MIME_EXT, now_iso, safe_join_inside, write_file_0600
from . import wb_images as images_svc
from . import wb_projects as projects_svc


def _safe_filename_part(name: str) -> str:
    s = str(name or "").strip()
    for ch in ("/", "\\", "\x00", "\n", "\r"):
        s = s.replace(ch, "_")
    return s or "文件夹"


def download_image(conn: sqlite3.Connection, settings: Settings, iid: int, actor):
    from fastapi.responses import FileResponse

    require_owner(actor, "GET /api/wb/images/{iid}/download")
    item = images_svc.get_item_row(conn, iid)
    if item["status"] != "succeeded":
        raise conflict(
            "image_not_success",
            "仅成功生成的图片可以下载",
            {"image_id": int(iid), "status": item["status"]},
        )
    if not item["output_rel_path"]:
        raise not_found("产物不存在", "output_not_found", {"image_id": int(iid)})
    try:
        path = safe_join_inside(settings.home, str(item["output_rel_path"]))
    except ValueError:
        raise ApiError(400, "invalid_path", "产物路径越界")
    if not path.is_file():
        raise not_found("产物文件已丢失", "output_not_found", {"image_id": int(iid)})
    mime = str(item["mime"] or "application/octet-stream")
    ext = MIME_EXT.get(mime) or (path.suffix.lstrip(".") or "bin")
    filename = "image-%d.%s" % (int(iid), ext)
    return FileResponse(
        str(path),
        media_type=mime,
        filename=filename,
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"},
    )


def _amount_display(amount_cents: int | None) -> str:
    if amount_cents is None:
        return "无单价记录"
    return "¥%.2f" % (int(amount_cents) / 100.0)


def build_finalized_zip(conn: sqlite3.Connection, settings: Settings, fid: int) -> tuple[bytes, dict[str, Any]]:
    folder = projects_svc.get_folder_row(conn, fid)
    project = conn.execute("SELECT * FROM projects WHERE id=?", (int(folder["project_id"]),)).fetchone()
    rows = conn.execute(
        """SELECT i.* FROM generation_items i JOIN generations g ON g.id = i.generation_id
           WHERE g.folder_id=? AND i.finalized_at IS NOT NULL ORDER BY i.finalized_at ASC, i.id ASC""",
        (int(fid),),
    ).fetchall()
    if not rows:
        raise not_found("这个文件夹还没有定稿图片", "no_finalized_images", {"folder_id": int(fid)})
    ts = now_iso()
    project_name = str(project["name"]) if project is not None else ""
    folder_name = str(folder["name"])
    buf = io.BytesIO()
    manifest_images: list[dict[str, Any]] = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for seq, item_row in enumerate(rows, start=1):
            item = dict(item_row)
            iid = int(item["id"])
            if not item["output_rel_path"]:
                raise not_found("产物文件已丢失", "output_not_found", {"image_id": iid})
            try:
                path = safe_join_inside(settings.home, str(item["output_rel_path"]))
            except ValueError:
                raise ApiError(400, "invalid_path", "产物路径越界")
            if not path.is_file():
                raise not_found("产物文件已丢失", "output_not_found", {"image_id": iid})
            data = path.read_bytes()
            mime = str(item["mime"] or "application/octet-stream")
            ext = MIME_EXT.get(mime) or (path.suffix.lstrip(".") or "bin")
            sha = str(item["sha256"] or "")
            arcname = "images/%02d-%d-%s.%s" % (seq, iid, sha[:8] or "00000000", ext)
            zf.writestr(arcname, data)
            ctx = images_svc.item_context(conn, item)
            gen = ctx["gen"]
            snap = ctx["snapshot"]
            p_info = images_svc.prompt_info(conn, gen)
            _provider_id, provider_name = images_svc.provider_info(conn, snap)
            ap = images_svc.api_params_detail(conn, gen, snap)
            price = images_svc._price_fields(ctx["ledger"], gen)
            display_name = str(snap.get("display_name") or gen.get("model_key") or "")
            manifest_images.append(
                {
                    "filename": arcname,
                    "image_id": iid,
                    "project": project_name,
                    "folder": folder_name,
                    "prompt": gen.get("prompt_positive_snapshot") or "",
                    "prompt_version": p_info["label"],
                    "prompt_owner_finalized": p_info["owner_finalized"],
                    "model": display_name,
                    "model_key": gen.get("model_key"),
                    "provider": provider_name,
                    "api_params": {"recorded": ap["recorded"], "not_recorded": ap["not_recorded"]},
                    "generated_at": item.get("finished_at") or gen.get("created_at"),
                    "finalized_at": item.get("finalized_at"),
                    "finalized_by": item.get("finalized_by"),
                    "finalized_by_type": item.get("finalized_by_type"),
                    "unit_price_cents": price["unit_price_cents"],
                    "amount_cents": price["amount_cents"],
                    "amount_display": _amount_display(price["amount_cents"]),
                }
            )
        manifest = {
            "exported_at": ts,
            "project": {"id": int(project["id"]) if project is not None else None, "name": project_name},
            "folder": {"id": int(folder["id"]), "name": folder_name},
            "count": len(manifest_images),
            "images": manifest_images,
        }
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return buf.getvalue(), manifest


def export_finalized_zip(conn: sqlite3.Connection, settings: Settings, fid: int, actor):
    from fastapi.responses import FileResponse

    require_owner(actor, "GET /api/wb/folders/{fid}/finalized/export")
    data, _manifest = build_finalized_zip(conn, settings, fid)
    folder = projects_svc.get_folder_row(conn, fid)
    date_part = now_iso()[:10].replace("-", "")
    base = "%s-定稿集-%s" % (_safe_filename_part(folder["name"]), date_part)
    out_dir = settings.home / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(str(out_dir), 0o700)
    except OSError:
        pass
    # 同名已存在则 -1、-2… 不覆盖（O_EXCL 原子占名）
    chosen: str | None = None
    for idx in range(0, 1000):
        name = (base + ("" if idx == 0 else "-%d" % idx)) + ".zip"
        candidate = out_dir / name
        try:
            fd = os.open(str(candidate), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
        except FileExistsError:
            continue
        chosen = name
        break
    if chosen is None:
        raise conflict("export_name_conflict", "导出文件名冲突过多", {"base": base})
    target = out_dir / chosen
    write_file_0600(target, data)
    return FileResponse(
        str(target),
        media_type="application/zip",
        filename=chosen,
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
    )
