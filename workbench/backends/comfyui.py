"""ComfyUI 后端占位接口（M5）：不默认依赖 GPU，提供 workflow 渲染与提交/轮询/下载接口 + 可测试假适配器。"""

from __future__ import annotations

import copy
import time
import uuid
from typing import Any
from urllib.parse import urlencode

import httpx

from .base import SecretMissing, render_string, render_template


class ComfyUIError(RuntimeError):
    def __init__(self, message: str, code: str = "E_UPSTREAM"):
        super().__init__(message)
        self.code = code


def render_workflow(
    workflow_template: dict[str, Any],
    node_map: dict[str, Any],
    *,
    params: dict[str, Any],
    positive: str,
    negative: str,
    secrets: Any = None,
    secret_source: str = "file",
) -> dict[str, Any]:
    """深拷贝 workflow 模板并按 node_map 替换占位符（{{positive}} / {{param.X}} / {{secret:NAME}}）。"""
    ctx = {
        "positive": positive,
        "negative": negative,
        "params": params,
        "secrets": secrets,
        "secret_source": secret_source or "file",
    }
    wf = copy.deepcopy(workflow_template or {})
    for node_id, mapping in (node_map or {}).items():
        if not isinstance(mapping, dict):
            continue
        node = wf.setdefault(str(node_id), {"inputs": {}})
        inputs = node.setdefault("inputs", {})
        src_inputs = mapping.get("inputs") or {}
        for key, tmpl in src_inputs.items():
            try:
                inputs[key] = render_template(tmpl, ctx)
            except SecretMissing as e:
                raise ComfyUIError(str(e), "E_SECRET_MISSING")
    return wf


class ComfyUIAdapter:
    """接口草案：POST /prompt → 轮询 GET /history/{prompt_id} → GET /view → GET /object_info。"""

    def __init__(self, base_url: str, timeout_s: float = 30.0, client: httpx.Client | None = None):
        self.base_url = str(base_url).rstrip("/")
        self.timeout_s = float(timeout_s)
        self._external_client = client

    def _client(self) -> httpx.Client:
        if self._external_client is not None:
            return self._external_client
        return httpx.Client(timeout=self.timeout_s)

    def submit(self, workflow: dict[str, Any], client_id: str | None = None) -> str:
        client_id = client_id or uuid.uuid4().hex
        own = self._external_client is None
        hc = self._client()
        try:
            resp = hc.post(f"{self.base_url}/prompt", json={"prompt": workflow, "client_id": client_id})
        except Exception as e:  # noqa: BLE001
            raise ComfyUIError("ComfyUI 提交失败: %s" % type(e).__name__)
        finally:
            if own:
                hc.close()
        if resp.status_code != 200:
            raise ComfyUIError("ComfyUI 提交失败: HTTP %d" % resp.status_code)
        try:
            data = resp.json()
        except Exception:
            raise ComfyUIError("ComfyUI 提交响应不是 JSON")
        prompt_id = data.get("prompt_id")
        if not prompt_id:
            raise ComfyUIError("ComfyUI 响应缺少 prompt_id")
        return str(prompt_id)

    def history(self, prompt_id: str) -> dict[str, Any]:
        own = self._external_client is None
        hc = self._client()
        try:
            resp = hc.get(f"{self.base_url}/history/{prompt_id}")
        except Exception as e:  # noqa: BLE001
            raise ComfyUIError("ComfyUI 轮询失败: %s" % type(e).__name__)
        finally:
            if own:
                hc.close()
        if resp.status_code != 200:
            raise ComfyUIError("ComfyUI 轮询失败: HTTP %d" % resp.status_code)
        try:
            data = resp.json()
        except Exception:
            raise ComfyUIError("ComfyUI 历史响应不是 JSON")
        return data.get(prompt_id) or {}

    def poll(self, prompt_id: str, *, timeout_s: float = 120.0, interval_s: float = 0.25) -> list[dict[str, Any]]:
        deadline = time.monotonic() + float(timeout_s)
        while time.monotonic() < deadline:
            entry = self.history(prompt_id)
            outputs = entry.get("outputs") if isinstance(entry, dict) else None
            if isinstance(outputs, dict):
                imgs: list[dict[str, Any]] = []
                for node_out in outputs.values():
                    if isinstance(node_out, dict):
                        for img in node_out.get("images") or []:
                            if isinstance(img, dict):
                                imgs.append(img)
                if imgs:
                    return imgs
            time.sleep(interval_s)
        raise ComfyUIError("ComfyUI 生成超时")

    def fetch_image(self, image_info: dict[str, Any]) -> bytes:
        qs = urlencode(
            {
                "filename": image_info.get("filename", ""),
                "subfolder": image_info.get("subfolder", ""),
                "type": image_info.get("type", "output"),
            }
        )
        own = self._external_client is None
        hc = self._client()
        try:
            resp = hc.get(f"{self.base_url}/view?{qs}")
        except Exception as e:  # noqa: BLE001
            raise ComfyUIError("ComfyUI 下载失败: %s" % type(e).__name__)
        finally:
            if own:
                hc.close()
        if resp.status_code != 200:
            raise ComfyUIError("ComfyUI 下载失败: HTTP %d" % resp.status_code)
        return resp.content

    def object_info(self) -> dict[str, Any]:
        own = self._external_client is None
        hc = self._client()
        try:
            resp = hc.get(f"{self.base_url}/object_info")
        except Exception as e:  # noqa: BLE001
            raise ComfyUIError("ComfyUI object_info 失败: %s" % type(e).__name__)
        finally:
            if own:
                hc.close()
        if resp.status_code != 200:
            raise ComfyUIError("ComfyUI object_info 失败: HTTP %d" % resp.status_code)
        return resp.json()

    def execute(
        self,
        model_cfg: dict[str, Any],
        *,
        params: dict[str, Any],
        positive: str,
        negative: str,
        secrets: Any = None,
        timeout_s: float | None = None,
        interval_s: float = 0.2,
    ) -> dict[str, Any]:
        backend = model_cfg.get("backend_config") or {}
        wf = render_workflow(
            backend.get("workflow_template") or {},
            backend.get("node_map") or {},
            params=params,
            positive=positive,
            negative=negative,
            secrets=secrets,
            secret_source=str(model_cfg.get("secret_source") or "file"),
        )
        prompt_id = self.submit(wf)
        images = self.poll(prompt_id, timeout_s=timeout_s or 120.0, interval_s=interval_s)
        data = self.fetch_image(images[0])
        return {
            "ok": True,
            "images": [data],
            "provider": "comfyui",
            "model": str(model_cfg.get("model_name") or model_cfg.get("key") or "comfyui"),
            "size": params.get("size"),
            "cost_cny": 0.0,
            "call_id": None,
            "raw_meta": {"prompt_id": prompt_id},
        }


class FakeComfyUIAdapter:
    """假适配器：不联网，供占位接口测试/演示。"""

    def __init__(self, png_bytes: bytes, prompt_id: str = "fake-prompt-1"):
        self.png_bytes = png_bytes
        self.prompt_id = prompt_id
        self.submitted: list[dict[str, Any]] = []
        self.fetched: list[dict[str, Any]] = []

    def submit(self, workflow: dict[str, Any], client_id: str | None = None) -> str:
        self.submitted.append({"workflow": workflow, "client_id": client_id})
        return self.prompt_id

    def poll(self, prompt_id: str, *, timeout_s: float = 120.0, interval_s: float = 0.25) -> list[dict[str, Any]]:
        return [{"filename": "out.png", "subfolder": "", "type": "output"}]

    def fetch_image(self, image_info: dict[str, Any]) -> bytes:
        self.fetched.append(image_info)
        return self.png_bytes

    def object_info(self) -> dict[str, Any]:
        return {"KSampler": {"input": {"required": {}}}}

    def execute(self, model_cfg: dict[str, Any], *, params: dict[str, Any], positive: str, negative: str, **kwargs) -> dict[str, Any]:
        backend = model_cfg.get("backend_config") or {}
        wf = render_workflow(
            backend.get("workflow_template") or {},
            backend.get("node_map") or {},
            params=params,
            positive=positive,
            negative=negative,
            secrets=kwargs.get("secrets"),
            secret_source=str(model_cfg.get("secret_source") or "file"),
        )
        pid = self.submit(wf)
        imgs = self.poll(pid)
        data = self.fetch_image(imgs[0])
        return {
            "ok": True,
            "images": [data],
            "provider": "comfyui",
            "model": str(model_cfg.get("model_name") or model_cfg.get("key") or "comfyui"),
            "size": params.get("size"),
            "cost_cny": 0.0,
            "call_id": None,
            "raw_meta": {"prompt_id": pid},
        }
