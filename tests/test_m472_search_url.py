"""item 472 搜索、筛选、直接 URL 与零副作用（AC-67~AC-74）。"""

from __future__ import annotations

from fake_provider_server import setup_provider_server
from wb_helpers import (
    assistant_post,
    bot,
    create_annotation,
    create_provider_model,
    create_project,
    create_folder,
    folder_with_version,
    images_of_group,
    make_draft,
    owner_post_message,
    quick_generated_image,
    submit_group,
    tok,
    wait_group,
)


def _rich_image(c, mock_http):
    """构造一个可被所有搜索字段命中的图片。"""
    setup_provider_server(mock_http, models=[{"id": "doubao-seedream-5-5-261028"}])
    pid = create_project(c, "项目关键词F")["id"]
    fid = create_folder(c, pid, "文件夹关键词G")["id"]
    c.put("/api/wb/settings/chat-assistant", json={"name": "管家"})
    owner_post_message(c, fid, "对话关键词J 请看 https://example.local/doc")
    _m0, d0 = make_draft(c, fid, positive="提示词关键词A 雨夜街头")
    c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": d0["id"]})
    # 另有一份未敲定草稿，含草稿关键词I
    _m1, d1 = make_draft(c, fid, positive="草稿关键词I 备选方案")
    _p, key, _model = create_provider_model(
        c, mock_http.url, template="openai_compat", name="服务商关键词L", remote_id="doubao-seedream-5-5-261028", display_name="模型关键词K"
    )
    r = submit_group(c, fid, [{"model_key": key, "n": 1}])
    gid = r.json()["group"]["id"]
    wait_group(c, gid)
    iid = images_of_group(c, gid)[0]["id"]
    ann = create_annotation(c, iid, "批注关键词B")
    c.put("/api/wb/images/%d/good" % iid, json={"good": True, "note": "不错关键词C"})
    c.post("/api/wb/images/%d/review/request" % iid, json={"note": "审阅关键词D"}, headers=bot("助手甲"))
    c.post("/api/wb/images/%d/review/return" % iid, json={"note": "退回关键词E"})
    return {"pid": pid, "fid": fid, "iid": iid, "ann": ann, "key": key, "gid": gid}


def _search(c, q, **extra):
    qs = "&".join("%s=%s" % (k, v) for k, v in extra.items())
    url = "/api/wb/search?q=%s" % q + ("&" + qs if qs else "")
    return c.get(url)


def test_ac67_search_hits_each_field(wb, mock_http):
    with wb.client() as c:
        ctx = _rich_image(c, mock_http)
        iid = ctx["iid"]
        cases = [
            ("提示词关键词A", "prompt_snapshot"),
            ("批注关键词B", "annotation"),
            ("不错关键词C", "good_note"),
            ("审阅关键词D", "review_note"),
            ("退回关键词E", "return_note"),
            ("项目关键词F", "project_name"),
            ("文件夹关键词G", "folder_name"),
            ("模型关键词K", "model"),
            ("服务商关键词L", "provider"),
            ("草稿关键词I", "draft"),
            ("对话关键词J", "folder_message"),
        ]
        for q, field in cases:
            r = _search(c, q)
            assert r.status_code == 200, (q, r.text)
            j = r.json()
            ids = [i["id"] for i in j["items"]]
            assert iid in ids, (q, field, j)
            item = [i for i in j["items"] if i["id"] == iid][0]
            assert field in item["matched_fields"], (q, field, item["matched_fields"])
            assert 1 <= len(item["snippets"]) <= 2
            assert any(s["highlights"] for s in item["snippets"])
        # 无结果空态
        empty = _search(c, "完全不存在的关键词xyz")
        assert empty.status_code == 200
        assert empty.json()["items"] == [] and empty.json()["total"] == 0
        # 大小写不敏感（英文）
        r = _search(c, "雨夜")  # 中文子串
        assert iid in [i["id"] for i in r.json()["items"]]
        # 空 q 纯筛选
        all_items = c.get("/api/wb/search").json()
        assert iid in [i["id"] for i in all_items["items"]]
        assert all_items["q"] == ""


def test_ac68_filters_and_combinations(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=2)
        fid, pid = ctx["fid"], ctx["pid"]
        a, b = [i["id"] for i in ctx["items"]]
        c.put("/api/wb/images/%d/good" % a, json={"good": True})
        c.post("/api/wb/images/%d/finalize" % b)
        c.post("/api/wb/images/%d/review/request" % b, headers=bot("助手甲"))
        # 另一个项目/模型/发起方(bot)
        ctx2 = quick_generated_image(c, mock_http, project_name="项目二", folder_name="文件夹二")
        i2 = ctx2["image"]["id"]
        r_bot = submit_group(c, ctx2["fid"], [{"model_key": ctx2["model_key"], "n": 1}], version_id=ctx2["version"]["id"], as_bot="助手甲")
        wait_group(c, r_bot.json()["group"]["id"])
        i3 = images_of_group(c, r_bot.json()["group"]["id"])[0]["id"]
        # 按项目 / 文件夹
        r_proj = c.get("/api/wb/images?project=%d" % pid).json()
        assert {i["id"] for i in r_proj["items"]} == {a, b}
        assert r_proj["total"] == 2
        r_folder = c.get("/api/wb/images?folder=%d" % ctx2["fid"]).json()
        assert {i["id"] for i in r_folder["items"]} == {i2, i3}
        # 按模型
        r_model = c.get("/api/wb/images?model=%s" % ctx["model_key"]).json()
        assert {i["id"] for i in r_model["items"]} == {a, b}
        # 按发起方
        r_by = c.get("/api/wb/images?by=%s" % "助手甲").json()
        assert {i["id"] for i in r_by["items"]} == {i3}
        assert r_by["items"][0]["initiator"] == {"type": "bot", "name": "助手甲"}
        # 按 tag（AND 语义）
        assert [i["id"] for i in c.get("/api/wb/images?tag=good").json()["items"]] == [a]
        assert [i["id"] for i in c.get("/api/wb/images?tag=finalized").json()["items"]] == [b]
        assert [i["id"] for i in c.get("/api/wb/images?tag=pending_owner").json()["items"]] == [b]
        assert c.get("/api/wb/images?tag=good,finalized").json()["items"] == []
        assert [i["id"] for i in c.get("/api/wb/images?tag=seen").json()["items"]] == []
        # 组合：项目 + tag + 模型
        both = c.get("/api/wb/images?project=%d&tag=good&model=%s" % (pid, ctx["model_key"])).json()
        assert [i["id"] for i in both["items"]] == [a]
        # 搜索 + 筛选叠加
        s = c.get("/api/wb/search?q=雨夜&folder=%d" % ctx["fid"]).json()
        assert {i["id"] for i in s["items"]} == {a, b}
        s_tag = c.get("/api/wb/search?q=雨夜&tag=finalized&folder=%d" % ctx["fid"]).json()
        assert [i["id"] for i in s_tag["items"]] == [b]
        # 清空筛选恢复全部
        assert c.get("/api/wb/images").json()["total"] == 4
        # facets（除 tag 外）
        f = c.get("/api/wb/images?project=%d" % pid).json()["facets"]
        assert f == {"good": 1, "finalized": 1, "pending_owner": 1, "seen": 0, "returned": 0, "unclassified": 0, "total": 2}
        # from/to 日期筛选（北京时间自然日）
        today = c.get("/api/wb/images").json()["items"][0]["generated_at"][:10]
        assert c.get("/api/wb/images?from=%s&to=%s" % (today, today)).json()["total"] == 4
        assert c.get("/api/wb/images?from=2099-01-01").json()["total"] == 0
        assert c.get("/api/wb/images?to=2000-01-01").json()["total"] == 0
        # status 筛选与 sort
        assert c.get("/api/wb/images?status=failed").json()["total"] == 0
        assert c.get("/api/wb/images?status=succeeded").json()["total"] == 4
        asc = c.get("/api/wb/images?sort=created_asc").json()["items"]
        desc = c.get("/api/wb/images?sort=created_desc").json()["items"]
        assert [i["id"] for i in asc] == list(reversed([i["id"] for i in desc]))
        # 非法 tag/sort → 422
        assert c.get("/api/wb/images?tag=bogus").status_code == 422
        assert c.get("/api/wb/images?sort=bogus").status_code == 422


def test_ac69_search_open_detail_global(wb, mock_http):
    with wb.client() as c:
        ctx_a = quick_generated_image(c, mock_http, project_name="甲项目", folder_name="甲文件夹", positive="独一无二甲项目提示词")
        ctx_b = quick_generated_image(c, mock_http, project_name="乙项目", folder_name="乙文件夹", positive="独一无二乙项目提示词")
        # 全局搜索跨项目
        r = c.get("/api/wb/search?q=独一无二乙项目提示词").json()
        assert [i["id"] for i in r["items"]] == [ctx_b["image"]["id"]]
        # 命中项可打开详情
        hit = r["items"][0]
        det = c.get("/api/wb/images/%d" % hit["id"])
        assert det.status_code == 200
        assert det.json()["image"]["prompt"]["positive"].startswith("独一无二乙项目提示词")
        # 排序：relevance 默认（有 q）；created_desc 可按需
        r_desc = c.get("/api/wb/search?q=提示词&sort=created_desc").json()
        assert len(r_desc["items"]) == 2


def test_ac70_direct_url_and_unfiled(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid, pid, fid = ctx["image"]["id"], ctx["pid"], ctx["fid"]
        d = c.get("/api/wb/images/%d" % iid).json()["image"]
        assert d["direct_url"] == "/p/%d/f/%d/i/%d" % (pid, fid, iid)
        assert d["folder"]["id"] == fid and d["project"]["id"] == pid
        # 复制链接 → 页面路由 200（前端解析）
        assert c.get(d["direct_url"]).status_code == 200
        # 删除文件夹后仍可开并标未归类，direct_url 规范化到 /i/{id}
        c.delete("/api/wb/folders/%d" % fid)
        d2 = c.get("/api/wb/images/%d" % iid).json()["image"]
        assert d2["folder"] is None and d2["project"] is None
        assert d2["direct_url"] == "/i/%d" % iid
        assert c.get(d2["direct_url"]).status_code == 200
        # 旧 URL 页面路由仍 200（前端 replaceState 规范化）
        assert c.get("/p/%d/f/%d/i/%d" % (pid, fid, iid)).status_code == 200
        # 全部图片未归类筛选
        assert iid in [i["id"] for i in c.get("/api/wb/images?tag=unclassified").json()["items"]]
        # 未归类仍可被提示词/批注命中
        assert iid in [i["id"] for i in c.get("/api/wb/search?q=橘猫").json()["items"]]
        ann = create_annotation(c, iid, "未归类批注词")
        assert iid in [i["id"] for i in c.get("/api/wb/search?q=未归类批注词").json()["items"]]
        # 项目名/文件夹名不再命中（未归类）
        assert c.get("/api/wb/search?q=文件夹甲").json()["items"] == []


def test_ac71_compare_url_sync_and_dedup(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=2)
        a, b = [i["id"] for i in ctx["items"]]
        r = c.get("/api/wb/images/batch?ids=%d,%d,%d,%d" % (a, b, a, b)).json()
        assert [i["id"] for i in r["items"]] == [a, b]
        # 对比页面路由 200（URL 由前端同步）
        assert c.get("/compare?images=%d,%d" % (a, b)).status_code == 200


def test_ac72_invalid_ids_readable(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid = ctx["image"]["id"]
        # 混入无效 id：有效照常，无效进 missing
        r = c.get("/api/wb/images/batch?ids=%d,999999" % iid).json()
        assert [i["id"] for i in r["items"]] == [iid] and r["missing"] == [999999]
        # 全无效：空 items + missing
        r2 = c.get("/api/wb/images/batch?ids=111111,222222").json()
        assert r2["items"] == [] and r2["missing"] == [111111, 222222]
        # 无效项目/文件夹/图片页面一律 200 回 SPA；API 404 可读
        assert c.get("/p/99999").status_code == 200
        assert c.get("/api/wb/projects/99999").json()["error"]["message"].startswith("项目不存在或已删除")
        assert c.get("/api/wb/folders/99999").json()["error"]["message"].startswith("文件夹不存在或已删除")
        assert c.get("/api/wb/images/99999").json()["error"]["message"].startswith("图片不存在或已删除")


def test_ac73_message_urls_and_bot_direct_url(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid, fid = ctx["image"]["id"], ctx["fid"]
        d = c.get("/api/wb/images/%d" % iid).json()["image"]
        url = d["direct_url"]
        text = "看这张图 %s 和对比 /compare?images=%d 还有 /i/%d" % (url, iid, iid)
        r = owner_post_message(c, fid, text)
        assert r.status_code == 201
        # 后端原样返回文本（前端渲染可点链接）
        msgs = c.get("/api/wb/folders/%d/messages" % fid, headers=bot("助手甲")).json()["items"]
        assert any(m["body"] == text for m in msgs)
        # bot 可读图片直达 URL 与详情
        dd = c.get("/api/wb/images/%d" % iid, headers=bot("助手甲")).json()["image"]
        assert dd["direct_url"] == url and dd["folder"]["id"] == fid


def test_ac74_search_url_zero_side_effects(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=2)
        a, b = [i["id"] for i in ctx["items"]]
        before = (
            c.get("/api/wb/usage/ledger").json(),
            c.get("/api/wb/generations").json()["total"],
            len(ctx["server"].calls),
            c.get("/api/wb/images/%d" % a).json()["image"],
        )
        c.get("/api/wb/search?q=橘猫")
        c.get("/api/wb/search?q=橘猫&tag=good")
        c.get("/api/wb/images?tag=unclassified&sort=created_asc")
        c.get("/api/wb/images/batch?ids=%d,%d" % (a, b))
        c.get("/api/wb/images/%d" % a)
        c.get("/api/wb/images/%d/file" % a)
        c.get("/api/wb/images/%d/annotations" % a)
        c.get("/api/wb/review/pending")
        after = (
            c.get("/api/wb/usage/ledger").json(),
            c.get("/api/wb/generations").json()["total"],
            len(ctx["server"].calls),
            c.get("/api/wb/images/%d" % a).json()["image"],
        )
        assert after == before


def test_images_q_filter_and_legacy_search_combo(wb, mock_http):
    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http, n=2)
        a, b = [i["id"] for i in ctx["items"]]
        create_annotation(c, a, "独特批注词甲")
        # E1 支持 q 关键词（与搜索同一规则）：按批注命中
        r = c.get("/api/wb/images?q=独特批注词甲")
        assert r.status_code == 200
        assert [i["id"] for i in r.json()["items"]] == [a]
        # 无命中
        assert c.get("/api/wb/images?q=根本不存在词").json()["items"] == []
        # q 与 tag 叠加（AND）
        c.put("/api/wb/images/%d/good" % a, json={"good": True})
        assert [i["id"] for i in c.get("/api/wb/images?q=独特批注词甲&tag=good").json()["items"]] == [a]
        assert c.get("/api/wb/images?q=独特批注词甲&tag=finalized").json()["items"] == []


def test_f15_e1_date_filter_uses_generation_created_date(wb, mock_http):
    """F15：E1 日期筛选与使用历史 ledger_date 同口径（generations.created_at[:10]），不因跨午夜 finished_at 偏移。"""
    import sqlite3

    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        iid = ctx["image"]["id"]
        gid = ctx["image"]["generation_id"]
        conn = sqlite3.connect(str(wb.home / "workbench.sqlite3"))
        try:
            conn.execute("UPDATE generations SET created_at=? WHERE id=?", ("2021-02-03T23:50:00+08:00", gid))
            conn.execute("UPDATE generation_items SET finished_at=? WHERE id=?", ("2021-02-04T00:10:00+08:00", iid))
            conn.commit()
        finally:
            conn.close()
        # 归 2021-02-03（generations.created_at[:10]，与提交时写入的 ledger_date 同口径），不归 finished_at 的次日
        d3 = c.get("/api/wb/images?from=2021-02-03&to=2021-02-03").json()
        assert iid in [i["id"] for i in d3["items"]]
        assert c.get("/api/wb/images?from=2021-02-04&to=2021-02-04").json()["items"] == []
        # 原提交日（今天）不再命中该图（说明不是按 finished_at/入库日）
        today_led = c.get("/api/wb/usage/ledger?limit=1").json()["items"][0]["date"]
        assert today_led != "2021-02-03"
        assert c.get("/api/wb/images?from=%s&to=%s" % (today_led, today_led)).json()["items"] == []
        # 搜索同样口径（created_at）：2021-02-03 命中，2021-02-04 不命中
        s3 = c.get("/api/wb/search?q=橘猫&from=2021-02-03&to=2021-02-03").json()
        assert iid in [i["id"] for i in s3["items"]]
        assert c.get("/api/wb/search?q=橘猫&from=2021-02-04&to=2021-02-04").json()["items"] == []
