"""TODO: 项目与文件夹服务（T2-1 实现；T2-0 契约冻结占位）。"""

from __future__ import annotations

from typing import Any

from ..api.errors import ApiError


def _todo():
    raise ApiError(501, "not_implemented", "接口契约已冻结，实现进行中")


def list_projects(conn, settings, actor, include_deleted=False): _todo()

def create_project(conn, settings, actor, name): _todo()

def get_project(conn, settings, pid): _todo()

def patch_project(conn, settings, actor, pid, name): _todo()

def delete_project(conn, settings, actor, pid): _todo()

def list_folders(conn, settings, pid, name=None): _todo()

def create_folder(conn, settings, actor, pid, name): _todo()

def get_folder(conn, settings, fid): _todo()

def patch_folder(conn, settings, actor, fid, name): _todo()

def delete_folder(conn, settings, actor, fid): _todo()

def folder_counts(conn, settings, fid): _todo()

