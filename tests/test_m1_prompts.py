"""M1 验收：提示词库、不可变版本、分支、回滚、diff、搜索/标签/归档、审计。"""

from __future__ import annotations

import sqlite3


def test_create_prompt_atomic_v1_and_empty_title_422(client):
    r = client.post(
        "/api/prompts",
        json={
            "title": "  雨夜霓虹猫  ",
            "tags": ["实验", "近景", "实验"],
            "description": "测试用",
            "positive": "一只戴红色围巾的橘猫，雨夜霓虹街头，近景，电影感",
            "negative": "模糊",
            "note": "初稿",
        },
    )
    assert r.status_code == 201, r.text
    data = r.json()
    prompt = data["prompt"]
    head = data["head_version"]
    assert prompt["title"] == "雨夜霓虹猫"
    assert prompt["tags"] == ["实验", "近景"]
    assert prompt["head_version_id"] == head["id"]
    assert head["version_no"] == 1
    assert head["source"] == "manual"
    assert head["parent_version_id"] is None
    assert head["positive"] == "一只戴红色围巾的橘猫，雨夜霓虹街头，近景，电影感"
    assert head["negative"] == "模糊"

    detail = client.get("/api/prompts/%d" % prompt["id"]).json()
    assert detail["head_version"]["id"] == head["id"]
    assert len(detail["versions"]) == 1
    assert detail["versions"][0]["version_no"] == 1

    # 空标题 / 纯空白标题 → 422
    for bad in ("", "   "):
        r2 = client.post("/api/prompts", json={"title": bad, "positive": "x"})
        assert r2.status_code == 422, r2.text
        assert r2.json()["error"]["code"] == "validation_error"


def test_versions_increment_parent_branch_tree(client):
    pid = client.post("/api/prompts", json={"title": "版本树", "positive": "v1 内容"}).json()["prompt"]["id"]
    v1 = client.get("/api/prompts/%d" % pid).json()["head_version"]["id"]

    r2 = client.post("/api/prompts/%d/versions" % pid, json={"positive": "v2 内容", "note": "改二"})
    assert r2.status_code == 201, r2.text
    v2 = r2.json()["version"]
    assert v2["version_no"] == 2
    assert v2["parent_version_id"] == v1
    v2_id = v2["id"]

    r3 = client.post("/api/prompts/%d/versions" % pid, json={"positive": "v3 内容", "note": "改三"})
    v3 = r3.json()["version"]
    assert v3["version_no"] == 3
    assert v3["parent_version_id"] == v2_id

    # 基于 v1 保存 → 分支 v4（parent=v1，head=v4）
    r4 = client.post(
        "/api/prompts/%d/versions" % pid,
        json={"positive": "v4 从 v1 分支", "parent_version_id": v1, "note": "分支"},
    )
    assert r4.status_code == 201, r4.text
    v4 = r4.json()["version"]
    assert v4["version_no"] == 4
    assert v4["parent_version_id"] == v1
    assert r4.json()["head_version_id"] == v4["id"]
    v4_id = v4["id"]

    # 不 set_head 的版本不移动 head
    r5 = client.post(
        "/api/prompts/%d/versions" % pid,
        json={"positive": "v5 不改 head", "parent_version_id": v2_id, "set_head": False},
    )
    assert r5.status_code == 201
    v5 = r5.json()["version"]
    assert v5["version_no"] == 5
    assert v5["parent_version_id"] == v2_id
    detail = client.get("/api/prompts/%d" % pid).json()
    assert detail["prompt"]["head_version_id"] == v4_id

    # 树结构（按 parent 统计）
    children = {}
    for v in detail["versions"]:
        children.setdefault(v["parent_version_id"], []).append(v["version_no"])
    assert children[None] == [1]
    assert children[v1] == [2, 4]
    assert children[v2_id] == [3, 5]

    # 父版本不属于该提示词 → 400 version_parent_mismatch
    pid2 = client.post("/api/prompts", json={"title": "另一条", "positive": "other"}).json()["prompt"]["id"]
    other_v = client.get("/api/prompts/%d" % pid2).json()["head_version"]["id"]
    bad = client.post("/api/prompts/%d/versions" % pid, json={"positive": "x", "parent_version_id": other_v})
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "version_parent_mismatch"


def test_rollback_only_head_audit_and_duplicate_version(client):
    pid = client.post("/api/prompts", json={"title": "回滚", "positive": "原始"}).json()["prompt"]["id"]
    v1 = client.get("/api/prompts/%d" % pid).json()["head_version"]["id"]
    v2 = client.post("/api/prompts/%d/versions" % pid, json={"positive": "新内容"}).json()["version"]["id"]
    assert client.get("/api/prompts/%d" % pid).json()["prompt"]["head_version_id"] == v2

    # 回滚只改 head
    rb = client.post("/api/prompts/%d/versions/%d/rollback" % (pid, v1))
    assert rb.status_code == 200, rb.text
    assert rb.json()["head_version_id"] == v1
    detail = client.get("/api/prompts/%d" % pid).json()
    assert detail["prompt"]["head_version_id"] == v1
    assert len(detail["versions"]) == 2  # 版本数不变
    # 旧版本内容未变
    assert client.get("/api/prompts/%d/versions/%d" % (pid, v2)).json()["positive"] == "新内容"

    # 审计有 version.rollback，且不含 prompt 正文
    conn = sqlite3.connect(str(client.app.state.settings.db_path))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM audit_events WHERE action='version.rollback'").fetchall()
    assert len(rows) == 1
    assert rows[0]["entity_id"] == str(pid)
    assert "新内容" not in rows[0]["detail_json"] and "原始" not in rows[0]["detail_json"]
    conn.close()

    # 重复内容 → 409 duplicate_version，附已有版本号
    dup = client.post("/api/prompts/%d/versions" % pid, json={"positive": "新内容"})
    assert dup.status_code == 409
    err = dup.json()["error"]
    assert err["code"] == "duplicate_version"
    assert err["details"]["existing_version_no"] == 2

    # allow_duplicate=true 允许
    ok = client.post("/api/prompts/%d/versions" % pid, json={"positive": "新内容", "allow_duplicate": True})
    assert ok.status_code == 201
    assert ok.json()["version"]["version_no"] == 3


def test_version_table_immutable_triggers(client):
    pid = client.post("/api/prompts", json={"title": "不可变", "positive": "abc"}).json()["prompt"]["id"]
    vid = client.get("/api/prompts/%d" % pid).json()["head_version"]["id"]
    conn = sqlite3.connect(str(client.app.state.settings.db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        try:
            conn.execute("UPDATE prompt_versions SET positive='hacked' WHERE id=?", (vid,))
            raise AssertionError("UPDATE 应被触发器拒绝")
        except sqlite3.IntegrityError as e:
            assert "immutable" in str(e)
        try:
            conn.execute("DELETE FROM prompt_versions WHERE id=?", (vid,))
            raise AssertionError("DELETE 应被触发器拒绝")
        except sqlite3.IntegrityError as e:
            assert "immutable" in str(e)
    finally:
        conn.close()
    # 数据未变
    assert client.get("/api/prompts/%d/versions/%d" % (pid, vid)).json()["positive"] == "abc"


def test_diff_chinese_english_tag(client):
    pid = client.post(
        "/api/prompts",
        json={"title": "diff", "positive": "一只橘猫，雨夜霓虹街头，近景", "negative": "模糊"},
    ).json()["prompt"]["id"]
    v1 = client.get("/api/prompts/%d" % pid).json()["head_version"]["id"]
    v2 = client.post(
        "/api/prompts/%d/versions" % pid,
        json={
            "positive": "一只橘猫，老城区巷子，暖色光线，近景",
            "negative": "低清晰度",
        },
    ).json()["version"]["id"]

    d = client.get("/api/prompts/%d/diff?from=%d&to=%d" % (pid, v1, v2))
    assert d.status_code == 200, d.text
    body = d.json()
    assert body["identical"] is False
    pos = body["fields"]["positive"]
    assert pos["stats"]["added_chars"] > 0
    assert pos["stats"]["removed_chars"] > 0
    assert any("老城区巷子" in op["new_text"] for op in pos["opcodes"])
    tags = {op["tag"] for op in pos["opcodes"]}
    assert "equal" in tags and ("replace" in tags or "insert" in tags)
    # 增删字符数守恒
    assert pos["stats"]["new_chars"] - pos["stats"]["old_chars"] == pos["stats"]["added_chars"] - pos["stats"]["removed_chars"]
    neg = body["fields"]["negative"]
    assert neg["stats"]["removed_chars"] == 2
    assert neg["stats"]["added_chars"] == 4
    assert isinstance(pos["unified"], str) and pos["unified"]

    # 英文 / tag 式
    pid2 = client.post(
        "/api/prompts",
        json={"title": "en", "positive": "a red cat, neon street, close-up"},
    ).json()["prompt"]["id"]
    e1 = client.get("/api/prompts/%d" % pid2).json()["head_version"]["id"]
    e2 = client.post(
        "/api/prompts/%d/versions" % pid2,
        json={"positive": "a red cat, old town alley, warm light, close-up"},
    ).json()["version"]["id"]
    de = client.get("/api/prompts/%d/diff?from=%d&to=%d" % (pid2, e1, e2)).json()
    ep = de["fields"]["positive"]
    assert ep["stats"]["added_chars"] > 0 and ep["stats"]["removed_chars"] > 0
    assert any(op["new_text"].strip() == "old" for op in ep["opcodes"])
    # identical 同版本
    same = client.get("/api/prompts/%d/diff?from=%d&to=%d" % (pid2, e1, e1)).json()
    assert same["identical"] is True
    assert same["fields"]["positive"]["stats"]["added_chars"] == 0


def test_search_tag_archive_and_branch_copy(client):
    p1 = client.post(
        "/api/prompts",
        json={"title": "雨夜霓虹猫", "tags": ["实验", "近景"], "positive": "橘猫 霓虹 街头"},
    ).json()["prompt"]
    p2 = client.post(
        "/api/prompts",
        json={"title": "白底商品图", "tags": ["电商"], "positive": "白底 产品 静物"},
    ).json()["prompt"]
    vid1 = p1["head_version_id"]

    # 搜索标题
    res = client.get("/api/prompts?query=雨夜").json()
    assert [x["id"] for x in res] == [p1["id"]]
    # 搜索正文（旧版本正文）
    res2 = client.get("/api/prompts?query=静物").json()
    assert [x["id"] for x in res2] == [p2["id"]]
    # 标签筛选
    res3 = client.get("/api/prompts?tag=实验").json()
    assert [x["id"] for x in res3] == [p1["id"]]
    # 列表字段
    row = res3[0]
    assert row["versions_count"] == 1
    assert row["head_version"]["version_no"] == 1
    assert "橘猫" in row["head_version"]["positive_preview"]

    # 归档默认隐藏，include_archived 可见，可恢复
    pa = client.patch("/api/prompts/%d" % p1["id"], json={"archived": True})
    assert pa.status_code == 200 and pa.json()["archived"] is True
    assert [x["id"] for x in client.get("/api/prompts").json()] == [p2["id"]]
    assert len(client.get("/api/prompts?include_archived=true").json()) == 2
    pb = client.patch("/api/prompts/%d" % p1["id"], json={"archived": False, "title": "雨夜霓虹猫（改）"})
    assert pb.json()["archived"] is False and pb.json()["title"] == "雨夜霓虹猫（改）"

    # 分支复制（source=rollback_copy，内容相同也允许）
    br = client.post("/api/prompts/%d/versions/%d/branch" % (p1["id"], vid1), json={})
    assert br.status_code == 201, br.text
    v = br.json()["version"]
    assert v["version_no"] == 2
    assert v["source"] == "rollback_copy"
    assert v["parent_version_id"] == vid1
    assert v["positive"] == "橘猫 霓虹 街头"

    # 审计包含 prompt 动作，不含正文
    conn = sqlite3.connect(str(client.app.state.settings.db_path))
    conn.row_factory = sqlite3.Row
    actions = {r["action"] for r in conn.execute("SELECT action FROM audit_events")}
    assert {"prompt.create", "prompt.update", "version.create"}.issubset(actions)
    for r in conn.execute("SELECT detail_json FROM audit_events"):
        assert "橘猫" not in (r["detail_json"] or "")
    conn.close()


def test_prompt_404_and_validation_errors(client):
    assert client.get("/api/prompts/99999").status_code == 404
    assert client.get("/api/prompts/99999/versions/1").status_code == 404
    r = client.post("/api/prompts/99999/versions", json={"positive": "x"})
    assert r.status_code == 404
    assert "error" in r.json() and r.json()["error"]["code"] == "prompt_not_found"
    r = client.post("/api/prompts", content=b"not json", headers={"Content-Type": "application/json"})
    assert r.status_code in (400, 422)
    assert "error" in r.json()
