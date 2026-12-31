"""item 472 通用工作台测试辅助（仅经公开 API，不直连数据库）。"""

from __future__ import annotations

import base64
import uuid
from typing import Any

from fake_provider_server import TEST_API_KEY
from testutil import make_png, wait_until


def tok(prefix: str = "t") -> str:
    return "%s-%s" % (prefix, uuid.uuid4().hex[:12])


def bot(name: str) -> dict[str, bytes]:
    # 中文 bot 名按 UTF-8 字节发送（服务端按 UTF-8 回译）
    return {"X-WB-Bot": name.encode("utf-8")}


def put_assistant(client, name: str = "管家"):
    r = client.put("/api/wb/settings/chat-assistant", json={"name": name})
    assert r.status_code == 200, r.text
    return r.json()


def create_project(client, name: str = "示例项目", *, as_bot: str | None = None) -> dict[str, Any]:
    r = client.post("/api/wb/projects", json={"name": name}, headers=bot(as_bot) if as_bot else None)
    assert r.status_code == 201, r.text
    return r.json()["project"]


def create_folder(client, pid: int, name: str = "文件夹甲", *, as_bot: str | None = None) -> dict[str, Any]:
    r = client.post(
        "/api/wb/projects/%d/folders" % pid, json={"name": name}, headers=bot(as_bot) if as_bot else None
    )
    assert r.status_code == 201, r.text
    return r.json()["folder"]


def setup_folder(
    client, *, project_name: str = "示例项目", folder_name: str = "文件夹甲", assistant: str | None = "管家"
) -> tuple[int, int]:
    pid = create_project(client, project_name)["id"]
    fid = create_folder(client, pid, folder_name)["id"]
    if assistant is not None:
        put_assistant(client, assistant)
    return pid, fid


def owner_post_message(client, fid: int, body: str, *, token: str | None = None, reply_to_id: int | None = None):
    payload: dict[str, Any] = {"body": body, "client_token": token or tok("msg")}
    if reply_to_id is not None:
        payload["reply_to_id"] = reply_to_id
    return client.post("/api/wb/folders/%d/messages" % fid, json=payload)


def assistant_post(
    client,
    fid: int,
    assistant: str = "管家",
    *,
    body: str = "",
    draft: dict[str, Any] | None = None,
    replies: list[dict[str, Any]] | None = None,
    token: str | None = None,
    reply_to_id: int | None = None,
):
    payload: dict[str, Any] = {"body": body, "client_token": token or tok("amsg")}
    if draft is not None:
        payload["draft"] = draft
    if replies is not None:
        payload["annotation_replies"] = replies
    if reply_to_id is not None:
        payload["reply_to_id"] = reply_to_id
    return client.post("/api/wb/folders/%d/messages" % fid, json=payload, headers=bot(assistant))


def make_draft(
    client,
    fid: int,
    *,
    assistant: str = "管家",
    positive: str = "一只戴红色围巾的橘猫，雨夜霓虹街头，近景，电影感",
    negative: str = "",
    note: str = "",
    cited: list[int] | None = None,
    body: str = "我写好了一版草稿",
) -> tuple[dict[str, Any], dict[str, Any]]:
    draft = {"positive": positive, "negative": negative, "note": note}
    if cited is not None:
        draft["cited_annotation_ids"] = cited
    r = assistant_post(client, fid, assistant, body=body, draft=draft)
    assert r.status_code == 201, r.text
    data = r.json()
    return data["message"], data["draft"]


def folder_with_version(
    client,
    *,
    assistant: str = "管家",
    positive: str = "一只戴红色围巾的橘猫，雨夜霓虹街头，近景，电影感",
    negative: str = "",
    project_name: str = "示例项目",
    folder_name: str = "文件夹甲",
) -> dict[str, Any]:
    pid, fid = setup_folder(client, project_name=project_name, folder_name=folder_name, assistant=assistant)
    msg, draft = make_draft(client, fid, assistant=assistant, positive=positive, negative=negative)
    r = client.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": draft["id"]})
    assert r.status_code == 201, r.text
    version = r.json()["version"]
    return {
        "pid": pid,
        "fid": fid,
        "version": version,
        "draft": r.json()["draft"],
        "message": msg,
        "assistant": assistant,
    }


def create_provider_model(
    client,
    server_url: str,
    *,
    template: str = "openai_compat",
    name: str | None = None,
    base_url: str | None = None,
    api_key: str = TEST_API_KEY,
    remote_id: str = "doubao-seedream-5-5-261028",
    capabilities: dict[str, Any] | None = None,
    display_name: str | None = None,
    provider_payload: dict[str, Any] | None = None,
) -> tuple[int, str, dict[str, Any]]:
    """创建服务商并入库 1 个模型；返回 (provider_id, model_key, model_summary)。"""
    body: dict[str, Any] = {
        "template": template,
        "base_url": base_url if base_url is not None else server_url,
        "api_key": api_key,
    }
    if name is not None:
        body["name"] = name
    if provider_payload:
        body.update(provider_payload)
    r = client.post("/api/wb/providers", json=body)
    assert r.status_code == 201, r.text
    pdata = r.json()
    pid = pdata["provider"]["id"]
    assert pdata["test"] and pdata["test"]["status"] in ("ok", "unverified"), pdata
    sel: dict[str, Any] = {"remote_id": remote_id}
    if capabilities is not None:
        sel["capabilities"] = capabilities
    if display_name is not None:
        sel["display_name"] = display_name
    r2 = client.post("/api/wb/providers/%d/models" % pid, json={"selections": [sel]})
    assert r2.status_code == 200, r2.text
    mdata = r2.json()
    assert mdata["created"], mdata
    model = mdata["created"][0]
    return pid, model["key"], model


def submit_group(
    client,
    fid: int,
    items: list[dict[str, Any]],
    *,
    prompt_source: str = "finalized",
    version_id: int | None = None,
    draft_id: int | None = None,
    token: str | None = None,
    origin_type: str | None = None,
    source_image_id: int | None = None,
    reuse_recorded_params: bool | None = None,
    use_ref_image: bool | None = None,
    as_bot: str | None = None,
):
    body: dict[str, Any] = {
        "items": items,
        "prompt_source": prompt_source,
        "client_token": token or tok("grp"),
    }
    if version_id is not None:
        body["version_id"] = version_id
    if draft_id is not None:
        body["draft_id"] = draft_id
    if origin_type is not None:
        body["origin_type"] = origin_type
    if source_image_id is not None:
        body["source_image_id"] = source_image_id
    if reuse_recorded_params is not None:
        body["reuse_recorded_params"] = reuse_recorded_params
    if use_ref_image is not None:
        body["use_ref_image"] = use_ref_image
    return client.post(
        "/api/wb/folders/%d/generations" % fid, json=body, headers=bot(as_bot) if as_bot else None
    )


def wait_group(client, gid: int, timeout: float = 12.0) -> dict[str, Any]:
    def _poll():
        r = client.get("/api/wb/generation-groups/%d/progress" % gid)
        if r.status_code != 200:
            return None
        d = r.json()
        return d if d.get("finished") else None

    return wait_until(_poll, timeout=timeout, desc="group %d finished" % gid)


def group_detail(client, gid: int) -> dict[str, Any]:
    r = client.get("/api/wb/generation-groups/%d" % gid)
    assert r.status_code == 200, r.text
    return r.json()


def images_of_group(client, gid: int) -> list[dict[str, Any]]:
    d = group_detail(client, gid)
    out: list[dict[str, Any]] = []
    for b in d["batches"]:
        out.extend(b["items"])
    return out


def overlay_b64(width: int = 8, height: int = 8) -> str:
    return base64.b64encode(make_png(width, height)).decode("ascii")


def create_annotation(client, iid: int, text: str = "领带不像它，希望更稳重", *, shape: str = "rect", geometry: dict | None = None) -> dict[str, Any]:
    if geometry is None:
        geometry = {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.25} if shape == "rect" else {"points": [[0.1, 0.2], [0.3, 0.25], [0.5, 0.4]]}
    r = client.post(
        "/api/wb/images/%d/annotations" % iid,
        json={"shape": shape, "geometry": geometry, "text": text},
    )
    assert r.status_code == 201, r.text
    return r.json()["annotation"]


def quick_generated_image(
    client,
    mock_http,
    *,
    template: str = "openai_compat",
    positive: str = "一只戴红色围巾的橘猫，雨夜霓虹街头，近景，电影感",
    negative: str = "",
    project_name: str = "示例项目",
    folder_name: str = "文件夹甲",
    assistant: str = "管家",
    capabilities: dict[str, Any] | None = None,
    n: int = 1,
) -> dict[str, Any]:
    """一步到位：建项目/文件夹/草稿/v1 → 建 mock 服务商并入库模型 → 生成 1 组 → 返回图片等上下文。"""
    from fake_provider_server import setup_provider_server

    ctrl = setup_provider_server(mock_http)
    v = folder_with_version(
        client,
        assistant=assistant,
        positive=positive,
        negative=negative,
        project_name=project_name,
        folder_name=folder_name,
    )
    prov_pid, model_key, model = create_provider_model(
        client, mock_http.url, template=template, name="服务商-%s" % uuid.uuid4().hex[:8], capabilities=capabilities
    )
    r = submit_group(
        client,
        v["fid"],
        [{"model_key": model_key, "n": n}],
        version_id=v["version"]["id"],
    )
    assert r.status_code == 202, r.text
    gid = r.json()["group"]["id"]
    wait_group(client, gid)
    items = images_of_group(client, gid)
    return {
        **v,
        "provider_id": prov_pid,
        "model_key": model_key,
        "model": model,
        "group_id": gid,
        "items": items,
        "image": items[0] if items else None,
        "server": ctrl,
    }
