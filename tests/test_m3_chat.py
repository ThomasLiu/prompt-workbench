"""M3 验收：对话改写（mock LLM，模型来自工作台模型配置 + 能力指派）— 候选/adopt/旧版本不变、非法 JSON 重试 1 次、已采纳 409、不可用/超时、无限额/无模型/无密钥拦截。"""

from __future__ import annotations

import json
import socket
import time

import pytest

ORIGINAL = "一只戴红色围巾的橘猫，雨夜霓虹街头，近景，电影感"


def _setup_llm(mock_http, monkeypatch, responder, usage=(120, 60)):
    """responder(body: dict, call_idx: int) -> str（返回模型文本输出）"""
    state = {"calls": []}

    def handler(req):
        body = json.loads(req["body"].decode("utf-8"))
        idx = len(state["calls"])
        state["calls"].append({"body": body, "headers": req["headers"]})
        text = responder(body, idx)
        resp = {
            "content": [{"type": "text", "text": text}],
            "usage": {"input_tokens": usage[0], "output_tokens": usage[1]},
            "model": "deepseek-v4.1-flash-1214",
            "stop_reason": "end_turn",
        }
        return 200, {"Content-Type": "application/json"}, resp

    mock_http.route("/v1/messages", handler)
    return state


def _configure_chat(
    client,
    base_url,
    *,
    key="chat-model",
    token="mock-token-xyz-123",
    model_name="claude-sonnet-5",
    timeout_s=60,
    max_tokens=1200,
    cost_in=0.002,
    cost_out=0.008,
    secret=True,
    assign=True,
):
    r = client.post(
        "/api/models",
        json={
            "key": key,
            "display_name": "对话改写模型",
            "backend_kind": "anthropic_proxy",
            "enabled": True,
            "model_name": model_name,
            "capabilities": {"chat_rewrite": True, "img2prompt": False, "max_n": 1},
            "params_schema": {"version": 1, "params": []},
            "default_params": {},
            "backend_config": {
                "base_url": base_url,
                "max_tokens": max_tokens,
                "timeout_s": timeout_s,
                "cost_cny_per_1k_in": cost_in,
                "cost_cny_per_1k_out": cost_out,
            },
        },
    )
    assert r.status_code == 201, r.text
    if secret:
        rs = client.put("/api/models/%s/secret" % key, json={"value": token})
        assert rs.status_code == 200, rs.text
    if assign:
        ra = client.put("/api/capabilities/chat_rewrite", json={"model_key": key})
        assert ra.status_code == 200, ra.text
    return r.json()


def _create_prompt(client, positive=ORIGINAL):
    r = client.post("/api/prompts", json={"title": "对话改写测试", "positive": positive})
    assert r.status_code == 201, r.text
    d = r.json()
    return d["prompt"]["id"], d["head_version"]["id"]


def _create_thread(client, pid, base_version_id=None):
    body = {} if base_version_id is None else {"base_version_id": base_version_id}
    r = client.post("/api/prompts/%d/threads" % pid, json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _closed_local_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_chat_rewrite_adopt_new_version_and_context(client, mock_http, monkeypatch):
    candidate = "一只戴红色围巾的橘猫，老城区巷子，暖色光线，近景，电影感"
    state = _setup_llm(
        mock_http,
        monkeypatch,
        lambda body, idx: "```json\n"
        + json.dumps(
            {
                "reply": "保留猫与围巾，把背景改为老城区巷子并调暖光线",
                "positive": candidate,
                "negative": "",
                "note": "改为老巷暖光",
            },
            ensure_ascii=False,
        )
        + "\n```",
    )
    _configure_chat(client, mock_http.url)
    pid, v1 = _create_prompt(client)
    thread = _create_thread(client, pid)
    tid = thread["id"]
    assert thread["base_version_id"] == v1

    r = client.post(
        "/api/threads/%d/messages" % tid,
        json={"content": "把背景改成老城区巷子，光线更暖，保留猫和围巾"},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    um = data["user_message"]
    am = data["assistant_message"]
    assert um["role"] == "user" and um["content"] == "把背景改成老城区巷子，光线更暖，保留猫和围巾"
    assert am["role"] == "assistant"
    assert am["reply"] == "保留猫与围巾，把背景改为老城区巷子并调暖光线"
    assert am["suggested"]["positive"] == candidate
    assert am["suggested"]["negative"] == ""
    assert am["suggested"]["note"] == "改为老巷暖光"
    assert am["llm_provider"] == "anthropic_proxy"
    assert am["llm_model"] == "deepseek-v4.1-flash-1214"
    assert am["tokens_in"] == 120 and am["tokens_out"] == 60
    assert am["cost_cny"] == pytest.approx(0.00072, abs=1e-9)
    assert am["adopted_version_id"] is None
    assert am["diff_vs_base"]["base_version_no"] == 1
    pos_diff = am["diff_vs_base"]["fields"]["positive"]
    assert pos_diff["stats"]["added_chars"] > 0 and pos_diff["stats"]["removed_chars"] > 0

    # mock LLM 收到的请求（密钥来自工作台密钥接口）
    assert len(state["calls"]) == 1
    call = state["calls"][0]
    assert call["headers"]["authorization"] == "Bearer mock-token-xyz-123"
    assert call["body"]["model"] == "claude-sonnet-5"
    assert call["body"]["max_tokens"] == 1200
    assert "提示词改写助手" in call["body"]["system"]
    assert "目标模型语境" in call["body"]["system"]
    msgs = call["body"]["messages"]
    assert msgs[-1]["role"] == "user"
    assert "把背景改成老城区巷子" in msgs[-1]["content"]
    assert "当前版本（v1）" in msgs[-1]["content"]
    assert ORIGINAL in msgs[-1]["content"]

    # 采纳 → 新版本 v2（source=chat_rewrite，ref=message_id，parent=v1），旧版本不变
    mid = am["id"]
    ad = client.post("/api/chat/messages/%d/adopt" % mid, json={})
    assert ad.status_code == 201, ad.text
    adj = ad.json()
    v2 = adj["version"]
    assert v2["version_no"] == 2
    assert v2["source"] == "chat_rewrite"
    assert v2["source_ref_id"] == str(mid)
    assert v2["parent_version_id"] == v1
    assert v2["positive"] == candidate
    assert v2["note"] == "改为老巷暖光"
    assert adj["adopted_version_id"] == v2["id"]
    assert client.get("/api/prompts/%d" % pid).json()["prompt"]["head_version_id"] == v2["id"]
    # 旧版 v1 未变
    old = client.get("/api/prompts/%d/versions/%d" % (pid, v1)).json()
    assert old["positive"] == ORIGINAL

    # 重复采纳 → 409
    ad2 = client.post("/api/chat/messages/%d/adopt" % mid, json={})
    assert ad2.status_code == 409
    assert ad2.json()["error"]["code"] == "already_adopted"

    # 消息列表带 adopted_version_id
    msgs_list = client.get("/api/threads/%d/messages" % tid).json()
    assert len(msgs_list) == 2
    a_item = [m for m in msgs_list if m["id"] == mid][0]
    assert a_item["adopted_version_id"] == v2["id"]
    assert a_item["suggested"]["positive"] == candidate

    # 审计：version.adopt 存在且不含 prompt 正文/消息原文
    conn = __import__("sqlite3").connect(str(client.app.state.settings.db_path))
    conn.row_factory = __import__("sqlite3").Row
    rows = conn.execute("SELECT * FROM audit_events WHERE action='version.adopt'").fetchall()
    conn.close()
    assert len(rows) == 1
    assert rows[0]["entity_id"] == str(v2["id"])
    assert "橘猫" not in rows[0]["detail_json"]
    assert "老城区" not in rows[0]["detail_json"]

    # 线程列表
    threads = client.get("/api/prompts/%d/threads" % pid).json()
    assert threads[0]["message_count"] == 2

    # 日志不含 prompt 正文 / token
    log_text = (client.app.state.settings.home / "logs" / "workbench.log").read_text(encoding="utf-8")
    assert ORIGINAL not in log_text
    assert "mock-token-xyz-123" not in log_text
    assert candidate not in log_text


def test_chat_multiturn_context_and_branch_parent(client, mock_http, monkeypatch):
    def responder(body, idx):
        return json.dumps(
            {
                "reply": "第%d轮改写" % (idx + 1),
                "positive": "候选 v%d：橘猫 霓虹 街头" % (idx + 2),
                "negative": "",
                "note": "第%d轮" % (idx + 1),
            },
            ensure_ascii=False,
        )

    state = _setup_llm(mock_http, monkeypatch, responder)
    _configure_chat(client, mock_http.url)
    pid, v1 = _create_prompt(client)
    # 先手工建 v2，再基于 v1 对话
    v2 = client.post("/api/prompts/%d/versions" % pid, json={"positive": "手工 v2"}).json()["version"]
    thread = _create_thread(client, pid, base_version_id=v1)
    tid = thread["id"]

    for i in range(3):
        r = client.post(
            "/api/threads/%d/messages" % tid,
            json={"content": "第%d条指令" % (i + 1), "base_version_id": v1},
        )
        assert r.status_code == 200, r.text
    # 第 3 次请求带上历史上下文
    assert len(state["calls"]) == 3
    msgs = state["calls"][2]["body"]["messages"]
    joined = "\n".join(m["content"] for m in msgs)
    assert "第1条指令" in joined and "第2条指令" in joined and "第3条指令" in joined
    assert "第1轮改写" in joined and "第2轮改写" in joined
    assert "当前版本（v1）" in msgs[-1]["content"]
    # 历史里角色交替且以 user 结尾
    roles = [m["role"] for m in msgs]
    assert roles[-1] == "user"
    assert all(roles[i] != roles[i + 1] for i in range(len(roles) - 1))

    msgs_list = client.get("/api/threads/%d/messages" % tid).json()
    last_assistant = [m for m in msgs_list if m["role"] == "assistant"][-1]
    # 采纳第 3 轮 → parent=v1（base_version_id）→ 版本号 3（分支），head 指向它
    ad = client.post("/api/chat/messages/%d/adopt" % last_assistant["id"], json={})
    assert ad.status_code == 201, ad.text
    v3 = ad.json()["version"]
    assert v3["version_no"] == 3
    assert v3["parent_version_id"] == v1
    assert v3["positive"] == "候选 v4：橘猫 霓虹 街头"
    assert v3["source"] == "chat_rewrite"
    assert client.get("/api/prompts/%d" % pid).json()["prompt"]["head_version_id"] == v3["id"]

    # 采纳时用户微调 note/positive
    thread2 = _create_thread(client, pid)
    r = client.post("/api/threads/%d/messages" % thread2["id"], json={"content": "再来"})
    mid2 = r.json()["assistant_message"]["id"]
    ad2 = client.post(
        "/api/chat/messages/%d/adopt" % mid2,
        json={"positive": "用户微调后的 positive", "note": "手填备注", "set_head": False},
    )
    assert ad2.status_code == 201
    v4 = ad2.json()["version"]
    assert v4["positive"] == "用户微调后的 positive"
    assert v4["note"] == "手填备注"
    assert v4["parent_version_id"] == v3["id"]  # 默认 base=head 当时 v3
    assert client.get("/api/prompts/%d" % pid).json()["prompt"]["head_version_id"] == v3["id"]


def test_chat_invalid_json_retry_once_then_error(client, mock_http, monkeypatch):
    state = _setup_llm(mock_http, monkeypatch, lambda body, idx: "抱歉，我无法输出 JSON。")
    _configure_chat(client, mock_http.url)
    pid, _ = _create_prompt(client)
    tid = _create_thread(client, pid)["id"]
    r = client.post("/api/threads/%d/messages" % tid, json={"content": "改亮一点"})
    assert r.status_code == 502
    err = r.json()["error"]
    assert err["code"] == "llm_invalid_output"
    assert err["details"]["attempts"] == 2
    assert err["details"]["assistant_message_id"]
    # 共调用 LLM 2 次（重试 1 次），第二次带重试提示
    assert len(state["calls"]) == 2
    assert "上次输出不是合法 JSON" in state["calls"][1]["body"]["messages"][-1]["content"]
    # 消息记录：user + assistant(error=invalid_json)，assistant 无候选
    msgs = client.get("/api/threads/%d/messages" % tid).json()
    assert len(msgs) == 2
    a = msgs[1]
    assert a["error"] == "invalid_json"
    assert a["suggested"]["positive"] is None
    # 该消息不可采纳
    ad = client.post("/api/chat/messages/%d/adopt" % a["id"], json={})
    assert ad.status_code == 400 and ad.json()["error"]["code"] == "not_adoptable"

    # 首次非法、第二次合法 → 重试成功
    mock_http.clear()
    state2 = _setup_llm(
        mock_http,
        monkeypatch,
        lambda body, idx: "oops" if idx == 0 else json.dumps({"reply": "改好了", "positive": "改好了的提示词", "negative": "", "note": ""}, ensure_ascii=False),
    )
    tid2 = _create_thread(client, pid)["id"]
    r2 = client.post("/api/threads/%d/messages" % tid2, json={"content": "改一下"})
    assert r2.status_code == 200, r2.text
    assert len(state2["calls"]) == 2
    assert r2.json()["assistant_message"]["suggested"]["positive"] == "改好了的提示词"


def test_chat_reply_only_null_positive_not_adoptable(client, mock_http, monkeypatch):
    _setup_llm(
        mock_http,
        monkeypatch,
        lambda body, idx: json.dumps(
            {"reply": "请问要把背景改成什么风格？", "positive": None, "negative": None, "note": ""},
            ensure_ascii=False,
        ),
    )
    _configure_chat(client, mock_http.url)
    pid, _ = _create_prompt(client)
    tid = _create_thread(client, pid)["id"]
    r = client.post("/api/threads/%d/messages" % tid, json={"content": "改背景"})
    assert r.status_code == 200, r.text
    am = r.json()["assistant_message"]
    assert am["suggested"]["positive"] is None
    assert am["reply"] == "请问要把背景改成什么风格？"
    ad = client.post("/api/chat/messages/%d/adopt" % am["id"], json={})
    assert ad.status_code == 400
    assert ad.json()["error"]["code"] == "not_adoptable"


def test_chat_llm_unavailable_and_timeout(wb, mock_http, monkeypatch):
    port = _closed_local_port()
    with wb.client() as c:
        _configure_chat(c, "http://127.0.0.1:%d" % port)
        pid, _ = _create_prompt(c)
        tid = _create_thread(c, pid)["id"]
        r = c.post("/api/threads/%d/messages" % tid, json={"content": "改一下"})
        assert r.status_code == 502
        assert r.json()["error"]["code"] == "llm_unavailable"

    # 超时 → 504
    def slow(body, idx):
        time.sleep(0.6)
        return json.dumps({"reply": "late", "positive": "late", "negative": "", "note": ""})

    _setup_llm(mock_http, monkeypatch, slow)
    with wb.client() as c2:
        _configure_chat(c2, mock_http.url, key="chat-model-timeout", timeout_s=0.12)
        pid2, _ = _create_prompt(c2)
        tid2 = _create_thread(c2, pid2)["id"]
        r2 = c2.post("/api/threads/%d/messages" % tid2, json={"content": "慢一点"})
        assert r2.status_code == 504
        assert r2.json()["error"]["code"] == "llm_timeout"


def test_chat_no_model_or_missing_secret_no_network(wb, mock_http):
    state = _setup_llm(mock_http, None, lambda body, idx: json.dumps({"reply": "ok", "positive": "p", "negative": "", "note": ""}))
    with wb.client() as c:
        pid, _ = _create_prompt(c)
        tid = _create_thread(c, pid)["id"]
        # 1) 没有可用模型：明确中文错误，不发网络请求
        r = c.post("/api/threads/%d/messages" % tid, json={"content": "改一下"})
        assert r.status_code == 409
        err = r.json()["error"]
        assert err["code"] == "model_unavailable"
        assert "对话改写" in err["message"] and "能力指派" in err["message"]
        assert state["calls"] == [] and mock_http.requests == []
        # 2) 有模型但未填密钥：明确中文错误，不发网络请求，不落 user 消息
        _configure_chat(c, mock_http.url, secret=False, assign=True)
        r2 = c.post("/api/threads/%d/messages" % tid, json={"content": "改一下"})
        assert r2.status_code == 409
        err2 = r2.json()["error"]
        assert err2["code"] == "model_secret_missing"
        assert "还没配置密钥" in err2["message"]
        assert state["calls"] == [] and mock_http.requests == []
        assert c.get("/api/threads/%d/messages" % tid).json() == []


def test_chat_quota_daily_cap_and_thread_delete(wb, mock_http, monkeypatch):
    state = _setup_llm(
        mock_http,
        monkeypatch,
        lambda body, idx: json.dumps({"reply": "ok", "positive": "p%d" % idx, "negative": "", "note": ""}),
    )
    # 每次成本 0.00072；开启限额日额度 0.0005 → 第一条通过并记账，第二条 409 blocked_quota
    with wb.client() as c:
        _configure_chat(c, mock_http.url)
        q = c.put("/api/system/quota", json={"enabled": True, "daily_cny": 0.0005, "total_cny": None})
        assert q.status_code == 200, q.text
        pid, v1 = _create_prompt(c)
        tid = _create_thread(c, pid)["id"]
        r1 = c.post("/api/threads/%d/messages" % tid, json={"content": "第一次"})
        assert r1.status_code == 200, r1.text
        calls_after_first = len(state["calls"])
        assert calls_after_first == 1
        r2 = c.post("/api/threads/%d/messages" % tid, json={"content": "第二次"})
        assert r2.status_code == 409
        err2 = r2.json()["error"]
        assert err2["code"] == "blocked_quota"
        assert err2["details"]["scope"] == "daily"
        assert err2["details"]["cap"] == 0.0005
        assert err2["details"]["used"] == pytest.approx(0.00072, abs=1e-6)
        assert "今日额度已用完" in err2["message"]
        assert len(state["calls"]) == calls_after_first  # 被拦下，不发网络请求
        assert len(c.get("/api/threads/%d/messages" % tid).json()) == 2
        # 用量账本统计到了这条消息
        st = c.get("/api/system/quota").json()
        assert st["today_used_cny"] == pytest.approx(0.00072, abs=1e-6)
        assert st["usage"]["today"]["chat_rewrite"] == pytest.approx(0.00072, abs=1e-6)
        assert st["today_exceeded"] is True and st["blocked"] is True
        assert st["blocked_scope"] == "daily"
        # 采纳第一条后删除线程：版本仍在
        mid = r1.json()["assistant_message"]["id"]
        ad = c.post("/api/chat/messages/%d/adopt" % mid, json={})
        assert ad.status_code == 201
        vid = ad.json()["version_id"]
        d = c.delete("/api/threads/%d" % tid)
        assert d.status_code == 204
        assert c.get("/api/threads/%d/messages" % tid).status_code == 404
        assert c.get("/api/prompts/%d/versions/%d" % (pid, vid)).status_code == 200
        # 删除不存在的线程 → 404
        assert c.delete("/api/threads/99999").status_code == 404

    # 空内容 / 不存在线程
    with wb.client() as c2:
        pid2, _ = _create_prompt(c2)
        tid2 = _create_thread(c2, pid2)["id"]
        assert c2.post("/api/threads/%d/messages" % tid2, json={"content": "   "}).status_code == 422
        assert c2.post("/api/threads/9999/messages", json={"content": "x"}).status_code == 404
        assert c2.get("/api/prompts/9999/threads").status_code == 404
