"""item 472 会话/草稿/敲定与对话助手投递（AC-9~AC-17，AC-10 投递错误分类与重试）。"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

from wb_helpers import (
    assistant_post,
    bot,
    create_folder,
    create_project,
    folder_with_version,
    make_draft,
    owner_post_message,
    put_assistant,
    setup_folder,
    tok,
)

FAKE_ORCA_CLI = Path(__file__).resolve().parent / "fake_orca_cli.py"


def _ledger_total(c) -> int:
    return c.get("/api/wb/usage/ledger").json()["total"]


def _gen_total(c) -> int:
    return c.get("/api/wb/generations").json()["total"]


def test_ac9_owner_message_persist(wb):
    with wb.client() as c:
        _pid, fid = setup_folder(c)
        r = owner_post_message(c, fid, "请帮我写一条雨夜街头的提示词", token="tok-ac9")
        assert r.status_code == 201, r.text
        msg = r.json()["message"]
        assert msg["sender_type"] == "owner" and msg["sender_name"] == "主人"
        assert msg["kind"] == "text" and msg["body"] == "请帮我写一条雨夜街头的提示词"
        assert msg["delivery_status"] == "delivered"
        assert msg["delivered_at"] and msg["delivery_attempts"] == 1
        assert msg["client_token"] == "tok-ac9"
        # 幂等：同 token 重复 POST → 200 duplicate，不重复投递
        r2 = owner_post_message(c, fid, "重复内容", token="tok-ac9")
        assert r2.status_code == 200 and r2.json()["duplicate"] is True
        assert r2.json()["message"]["id"] == msg["id"]
        # 列表
        lst = c.get("/api/wb/folders/%d/messages" % fid).json()
        assert lst["assistant_name"] == "管家" and lst["assistant_set"] is True
        assert [m["id"] for m in lst["items"]] == [msg["id"]]
    # 重启保留
    with wb.client() as c2:
        items = c2.get("/api/wb/folders/%d/messages" % fid).json()["items"]
        assert items[0]["body"] == "请帮我写一条雨夜街头的提示词"


def test_ac10_delivery_and_assistant_reply(wb):
    with wb.client() as c:
        _pid, fid = setup_folder(c)
        r = owner_post_message(c, fid, "你好，帮我出个草稿")
        assert r.status_code == 201
        msg = r.json()["message"]
        # MockDelivery 记录到 assistant_delivery_log.jsonl
        log_path = wb.home / "tmp" / "assistant_delivery_log.jsonl"
        lines = [json.loads(x) for x in log_path.read_text(encoding="utf-8").splitlines() if x.strip()]
        assert len(lines) == 1
        rec = lines[0]
        assert rec["assistant_name"] == "管家" and rec["folder_id"] == fid and rec["message_id"] == msg["id"]
        assert "示例项目 / 文件夹甲" in rec["subject"]
        assert "你好，帮我出个草稿" in rec["body"]
        assert "/api/wb/folders/%d/messages" % fid in rec["body"]
        # 助手回帖（X-WB-Bot = 管家）
        rr = assistant_post(c, fid, "管家", body="收到，我来写草稿", reply_to_id=msg["id"])
        assert rr.status_code == 201, rr.text
        amsg = rr.json()["message"]
        assert amsg["sender_type"] == "assistant" and amsg["sender_name"] == "管家"
        assert amsg["delivery_status"] == "not_applicable"
        # 非助手 bot 回帖 → 403 且不落库
        bad = assistant_post(c, fid, "路人助手", body="我不该出现")
        assert bad.status_code == 403 and bad.json()["error"]["code"] == "not_chat_assistant"
        # 主人可见完整对话
        items = c.get("/api/wb/folders/%d/messages" % fid).json()["items"]
        assert [m["sender_type"] for m in items] == ["owner", "assistant"]
        assert items[1]["body"] == "收到，我来写草稿"
        # 零费用
        assert _ledger_total(c) == 0 and _gen_total(c) == 0


def test_ac10_unset_assistant_not_applicable(wb):
    with wb.client() as c:
        _pid, fid = setup_folder(c, assistant=None)
        r = owner_post_message(c, fid, "还没设置助手时发的消息")
        assert r.status_code == 201, r.text
        msg = r.json()["message"]
        assert msg["delivery_status"] == "not_applicable"
        assert "尚未设置对话助手" in msg["delivery_error"]
        lst = c.get("/api/wb/folders/%d/messages" % fid).json()
        assert lst["assistant_set"] is False and lst["assistant_name"] is None
        # 未设置时重试仍 not_applicable（不建新消息、不 409）
        r2 = c.post("/api/wb/folders/%d/messages/%d/retry" % (fid, msg["id"]), json={})
        assert r2.status_code == 200
        assert r2.json()["message"]["delivery_status"] == "not_applicable"
        # 设置助手后重试同一消息 → delivered，attempts 累加，消息数不变
        put_assistant(c, "管家")
        r3 = c.post("/api/wb/folders/%d/messages/%d/retry" % (fid, msg["id"]), json={})
        assert r3.status_code == 200, r3.text
        m3 = r3.json()["message"]
        assert m3["id"] == msg["id"] and m3["delivery_status"] == "delivered" and m3["delivery_attempts"] == 1
        assert len(c.get("/api/wb/folders/%d/messages" % fid).json()["items"]) == 1
        # 已送达消息重试 → 409 delivery_not_retryable
        r4 = c.post("/api/wb/folders/%d/messages/%d/retry" % (fid, msg["id"]), json={})
        assert r4.status_code == 409 and r4.json()["error"]["code"] == "delivery_not_retryable"
        # bot 重试 → 403 owner_only
        r5 = c.post("/api/wb/folders/%d/messages/%d/retry" % (fid, msg["id"]), json={}, headers=bot("管家"))
        assert r5.status_code == 403 and r5.json()["error"]["code"] == "owner_only"


@pytest.mark.parametrize(
    "mode,code,needle",
    [
        ("fail", "assistant_unreachable", "投递失败"),
        ("timeout", "assistant_timeout", "未在"),
        ("not_found", "assistant_not_found", "不存在"),
    ],
)
def test_ac10_delivery_error_classification(wb, monkeypatch, mode, code, needle):
    with wb.client(config_patch={"assistant_delivery_mock_result": mode}) as c:
        _pid, fid = setup_folder(c)
        r = owner_post_message(c, fid, "测试失败分类")
        assert r.status_code == 201
        msg = r.json()["message"]
        assert msg["delivery_status"] == "failed"
        assert msg["delivery_error_code"] == code
        assert needle in msg["delivery_error"]
        # 消息保留在会话中
        assert len(c.get("/api/wb/folders/%d/messages" % fid).json()["items"]) == 1
        assert _ledger_total(c) == 0 and _gen_total(c) == 0


def test_ac10_retry_same_message(wb, monkeypatch):
    with wb.client(config_patch={"assistant_delivery_mock_result": "fail"}) as c:
        _pid, fid = setup_folder(c)
        r = owner_post_message(c, fid, "重试消息")
        msg = r.json()["message"]
        assert msg["delivery_status"] == "failed" and msg["delivery_attempts"] == 1
        # 同消息重试（不新建消息、不产生费用）
        monkeypatch.setenv("WB_ASSISTANT_DELIVERY_MOCK_RESULT", "ok")
        r2 = c.post("/api/wb/folders/%d/messages/%d/retry" % (fid, msg["id"]), json={})
        assert r2.status_code == 200, r2.text
        m2 = r2.json()["message"]
        assert m2["id"] == msg["id"] and m2["delivery_status"] == "delivered"
        assert m2["delivery_attempts"] == 2 and m2["delivered_at"]
        items = c.get("/api/wb/folders/%d/messages" % fid).json()["items"]
        assert len(items) == 1
        assert _ledger_total(c) == 0 and _gen_total(c) == 0


def test_ac10_command_and_orca_delivery_modes(wb, monkeypatch):
    orca_dir = wb.tmp / "orca"
    orca_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FAKE_ORCA_DIR", str(orca_dir))
    cmd = [
        sys.executable,
        str(FAKE_ORCA_CLI),
        "--to",
        "bot:{assistant}",
        "--type",
        "question",
        "--subject",
        "{subject}",
        "--body-file",
        "{body_file}",
    ]
    # CommandDelivery 成功
    monkeypatch.setenv("FAKE_ORCA_MODE", "ok")
    with wb.client(
        config_patch={
            "assistant_delivery_backend": "command",
            "assistant_delivery_command": cmd,
            "assistant_delivery_timeout_s": 2.0,
        }
    ) as c:
        _pid, fid = setup_folder(c)
        r = owner_post_message(c, fid, "command 投递")
        assert r.status_code == 201
        msg = r.json()["message"]
        assert msg["delivery_status"] == "delivered"
        calls_path = orca_dir / "calls.jsonl"
        rec = json.loads(calls_path.read_text(encoding="utf-8").splitlines()[0])
        assert rec["to"] == "bot:管家" and rec["type"] == "question"
        assert "示例项目 / 文件夹甲" in rec["subject"]
        assert "command 投递" in rec["body"]
        # 失败分类：not_found / fail / timeout
        for mode, code in (("not_found", "assistant_not_found"), ("fail", "assistant_unreachable"), ("timeout", "assistant_timeout")):
            monkeypatch.setenv("FAKE_ORCA_MODE", mode)
            rr = owner_post_message(c, fid, "mode %s" % mode)
            m = rr.json()["message"]
            assert m["delivery_status"] == "failed", (mode, m)
            assert m["delivery_error_code"] == code

    # OrcaDelivery（默认后端）：argv 形态为 orca orchestration send --to bot:<名> --type question --subject … --body-file …
    monkeypatch.setenv("FAKE_ORCA_MODE", "ok")
    with wb.client(
        config_patch={
            "assistant_delivery_backend": "orca",
            "orca_cli_path": str(FAKE_ORCA_CLI),
            "assistant_delivery_command": [],
            "assistant_delivery_timeout_s": 2.0,
        }
    ) as c:
        _pid2, fid2 = setup_folder(c, project_name="P2", folder_name="F2", assistant="助手乙")
        r = owner_post_message(c, fid2, "orca 投递正文")
        assert r.status_code == 201, r.text
        assert r.json()["message"]["delivery_status"] == "delivered"
        recs = [json.loads(x) for x in (orca_dir / "calls.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        last = recs[-1]
        assert last["to"] == "bot:助手乙" and last["type"] == "question"
        assert last["subject"] == "P2 / F2 · 新消息"
        assert "orca 投递正文" in last["body"]
        # 找不到 orca 命令 → assistant_cli_missing
    with wb.client(
        config_patch={
            "assistant_delivery_backend": "orca",
            "orca_cli_path": "/nonexistent/orca-cli-472",
            "assistant_delivery_command": [],
        }
    ) as c:
        _pid3, fid3 = setup_folder(c, project_name="P3", folder_name="F3", assistant="管家")
        r = owner_post_message(c, fid3, "missing cli")
        m = r.json()["message"]
        assert m["delivery_status"] == "failed" and m["delivery_error_code"] == "assistant_cli_missing"
        assert "orca 命令" in m["delivery_error"]


def test_ac11_draft_card_fields(wb):
    with wb.client() as c:
        _pid, fid = setup_folder(c)
        msg, draft = make_draft(c, fid, positive="雨夜霓虹街头的橘猫", negative="模糊，低清", note="第一版", body="草稿如下")
        assert draft["folder_id"] == fid and draft["message_id"] == msg["id"]
        assert draft["positive"] == "雨夜霓虹街头的橘猫"
        assert draft["negative"] == "模糊，低清" and draft["note"] == "第一版"
        assert draft["author"] == "管家" and draft["author_type"] == "bot"
        assert draft["status"] == "draft" and draft["editor_name"] is None
        assert draft["cited_annotation_ids"] == []
        assert msg["draft"]["id"] == draft["id"]
        assert msg["sender_type"] == "assistant"
        # C4 列表倒序
        _m2, d2 = make_draft(c, fid, positive="第二版")
        items = c.get("/api/wb/folders/%d/drafts" % fid).json()["items"]
        assert [d["id"] for d in items] == [d2["id"], draft["id"]]
        # 主人不能带 draft 发消息
        r = c.post(
            "/api/wb/folders/%d/messages" % fid,
            json={"body": "x", "client_token": tok("o"), "draft": {"positive": "p"}},
        )
        assert r.status_code == 422 and r.json()["error"]["code"] == "owner_cannot_attach_draft"
        # 草稿长度校验（O13）：空正文/超长/负向超长/说明超长 → 422 draft_invalid
        for bad in (
            {"positive": "   "},
            {"positive": "p" * 4001},
            {"positive": "ok", "negative": "n" * 1001},
            {"positive": "ok", "note": "z" * 1001},
        ):
            r = assistant_post(c, fid, "管家", draft=bad)
            assert r.status_code == 422, (bad, r.text)
            assert r.json()["error"]["code"] == "draft_invalid"


def test_ac12_multi_turn_and_edit_draft(wb):
    with wb.client() as c:
        _pid, fid = setup_folder(c)
        m1, d1 = make_draft(c, fid, positive="第一轮")
        m2, d2 = make_draft(c, fid, positive="第二轮")
        # 回看两轮
        drafts = c.get("/api/wb/folders/%d/drafts" % fid).json()["items"]
        assert len(drafts) == 2
        # 主人编辑草稿，记录 editor_name/edited_at
        r = c.patch("/api/wb/drafts/%d" % d2["id"], json={"positive": "编辑后的第二轮", "negative": "阴影", "note": "补充"})
        assert r.status_code == 200, r.text
        d = r.json()["draft"]
        assert d["positive"] == "编辑后的第二轮" and d["negative"] == "阴影" and d["note"] == "补充"
        assert d["editor_name"] == "主人" and d["edited_at"]
        # 非法编辑
        assert c.patch("/api/wb/drafts/%d" % d2["id"], json={"positive": ""}).json()["error"]["code"] == "draft_invalid"
        assert c.patch("/api/wb/drafts/%d" % d2["id"], json={"positive": "p" * 4001}).status_code == 422
        # 以编辑后文本敲定
        fr = c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": d2["id"]})
        assert fr.status_code == 201
        v = fr.json()["version"]
        assert v["positive"] == "编辑后的第二轮" and v["negative"] == "阴影" and v["note"] == "补充"
        assert fr.json()["draft"]["status"] == "finalized"
        # 已敲定不可改（409 draft_finalized）；废弃已敲定 → 409 draft_finalized
        r2 = c.patch("/api/wb/drafts/%d" % d2["id"], json={"positive": "再改"})
        assert r2.status_code == 409 and r2.json()["error"]["code"] == "draft_finalized"
        r3 = c.post("/api/wb/drafts/%d/discard" % d2["id"], json={})
        assert r3.status_code == 409 and r3.json()["error"]["code"] == "draft_finalized"
        # 废弃草稿
        r4 = c.post("/api/wb/drafts/%d/discard" % d1["id"], json={})
        assert r4.status_code == 200 and r4.json()["draft"]["status"] == "discarded"
        r5 = c.patch("/api/wb/drafts/%d" % d1["id"], json={"positive": "x"})
        assert r5.status_code == 409 and r5.json()["error"]["code"] == "draft_discarded"
        # 草稿编辑/废弃仅主人
        r6 = c.patch("/api/wb/drafts/%d" % d1["id"], json={"positive": "x"}, headers=bot("管家"))
        assert r6.status_code == 403 and r6.json()["error"]["code"] == "owner_only"
        assert c.post("/api/wb/drafts/%d/discard" % d1["id"], json={}, headers=bot("管家")).json()["error"]["code"] == "owner_only"


def test_ac13_finalize_version_increments_and_immutable(wb):
    with wb.client() as c:
        _pid, fid = setup_folder(c)
        _m1, d1 = make_draft(c, fid, positive="v1 文本")
        fr1 = c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": d1["id"]})
        assert fr1.status_code == 201
        v1 = fr1.json()["version"]
        assert v1["version_no"] == 1 and v1["label"] == "v1"
        assert v1["finalized_by"] == "主人" and v1["finalized_by_type"] == "owner"
        assert v1["source_draft_id"] == d1["id"]
        assert fr1.json()["draft"]["status"] == "finalized" and fr1.json()["draft"]["finalized_version_id"] == v1["id"]
        _m2, d2 = make_draft(c, fid, positive="v2 文本")
        fr2 = c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": d2["id"]})
        v2 = fr2.json()["version"]
        assert v2["version_no"] == 2
        # 列表倒序 + current
        vers = c.get("/api/wb/folders/%d/versions" % fid).json()["items"]
        assert [v["version_no"] for v in vers] == [2, 1]
        cur = c.get("/api/wb/folders/%d/versions/current" % fid).json()["version"]
        assert cur["id"] == v2["id"]
        assert c.get("/api/wb/versions/%d" % v1["id"]).json()["version"]["positive"] == "v1 文本"
        # 已敲定草稿再次敲定 → 409 draft_not_draft
        again = c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": d1["id"]})
        assert again.status_code == 409 and again.json()["error"]["code"] == "draft_not_draft"
        # 草稿不属于该文件夹 → 422
        fid2 = create_folder(c, _pid, "另一个文件夹")["id"]
        _m3, d3 = make_draft(c, fid2, positive="别处草稿")
        r_cross = c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": d3["id"]})
        assert r_cross.status_code == 422 and r_cross.json()["error"]["code"] == "draft_not_in_folder"
        # 敲定仅主人
        r_bot = c.post("/api/wb/folders/%d/finalize" % fid2, json={"draft_id": d3["id"]}, headers=bot("管家"))
        assert r_bot.status_code == 403 and r_bot.json()["error"]["code"] == "owner_only"
        # 版本不可变（SQL 触发器拒绝 UPDATE/DELETE）
        db = wb.home / "workbench.sqlite3"
        conn = sqlite3.connect(str(db))
        try:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("UPDATE folder_finalized_versions SET positive='篡改' WHERE id=?", (v1["id"],))
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM folder_finalized_versions WHERE id=?", (v1["id"],))
        finally:
            conn.close()
        # 敲定后草稿仍只读
        assert c.patch("/api/wb/drafts/%d" % d1["id"], json={"positive": "x"}).status_code == 409


def test_ac14_draft_not_effective_and_panel_disabled(wb):
    with wb.client() as c:
        pid = create_project(c, "P")["id"]
        fid = create_folder(c, pid, "F")["id"]
        put_assistant(c, "管家")
        # 没有敲定版本：面板禁用 + 可读提示
        panel = c.get("/api/wb/folders/%d/generation-panel" % fid).json()
        assert panel["can_generate"]["ok"] is False
        assert "敲定" in panel["can_generate"]["reason"]
        assert panel["current_version"] is None and panel["versions"] == []
        # 草稿存在也不生效
        _m, d = make_draft(c, fid, positive="草稿正文")
        panel2 = c.get("/api/wb/folders/%d/generation-panel" % fid).json()
        assert panel2["can_generate"]["ok"] is False
        assert panel2["current_version"] is None
        assert c.get("/api/wb/folders/%d/versions/current" % fid).json()["version"] is None
        assert c.get("/api/wb/folders/%d/generation-defaults" % fid).json()["items"] == []
        assert c.get("/api/wb/folders/%d/generation-defaults" % fid).json()["source"] == "none"


def test_ac15_version_switch_recorded(wb, mock_http):
    from fake_provider_server import setup_provider_server
    from wb_helpers import create_provider_model, images_of_group, submit_group, wait_group

    setup_provider_server(mock_http)
    with wb.client() as c:
        ctx = folder_with_version(c, positive="首版提示词")
        fid = ctx["fid"]
        _m2, d2 = make_draft(c, fid, positive="第二版提示词")
        v2 = c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": d2["id"]}).json()["version"]
        _prov, model_key, _model = create_provider_model(c, mock_http.url)
        # 用历史 v1 生成
        r = submit_group(c, fid, [{"model_key": model_key, "n": 1}], version_id=ctx["version"]["id"])
        assert r.status_code == 202, r.text
        gid = r.json()["group"]["id"]
        wait_group(c, gid)
        detail = c.get("/api/wb/generation-groups/%d" % gid).json()
        assert detail["group"]["prompt"]["version_no"] == 1
        batch = detail["batches"][0]["generation"]
        assert batch["prompt_source"] == "finalized" and batch["version_no"] == 1
        assert batch["finalized_version_id"] == ctx["version"]["id"]
        assert batch["prompt_positive_snapshot"] == "首版提示词"
        img = images_of_group(c, gid)[0]
        imgd = c.get("/api/wb/images/%d" % img["id"]).json()["image"]
        assert imgd["prompt"]["version_no"] == 1 and imgd["prompt"]["positive"] == "首版提示词"
        assert imgd["prompt"]["label"] == "v1"
        # 默认（缺省 version_id）用当前 v2
        r2 = submit_group(c, fid, [{"model_key": model_key, "n": 1}])
        gid2 = r2.json()["group"]["id"]
        wait_group(c, gid2)
        d2g = c.get("/api/wb/generation-groups/%d" % gid2).json()
        assert d2g["group"]["prompt"]["version_no"] == 2
        assert d2g["batches"][0]["generation"]["prompt_positive_snapshot"] == "第二版提示词"
        # version_id 不属于该文件夹 → 422 version_not_in_folder
        fid2 = create_folder(c, ctx["pid"], "F2")["id"]
        r3 = submit_group(c, fid2, [{"model_key": model_key, "n": 1}], version_id=ctx["version"]["id"])
        assert r3.status_code == 422 and r3.json()["error"]["code"] == "version_not_in_folder"


def test_ac16_persistence_after_restart(wb):
    with wb.client() as c:
        _pid, fid = setup_folder(c)
        owner_post_message(c, fid, "第一条")
        m, d1 = make_draft(c, fid, positive="草稿一")
        assistant_post(c, fid, "管家", body="回复一")
        c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": d1["id"]})
        m2, d2 = make_draft(c, fid, positive="草稿二")
        before_msgs = c.get("/api/wb/folders/%d/messages" % fid).json()["items"]
        before_drafts = c.get("/api/wb/folders/%d/drafts" % fid).json()["items"]
        before_vers = c.get("/api/wb/folders/%d/versions" % fid).json()["items"]
    with wb.client() as c2:
        assert c2.get("/api/wb/folders/%d/messages" % fid).json()["items"] == before_msgs
        assert c2.get("/api/wb/folders/%d/drafts" % fid).json()["items"] == before_drafts
        assert c2.get("/api/wb/folders/%d/versions" % fid).json()["items"] == before_vers


def test_ac17_zero_cost_chat_drafts_finalize(wb):
    with wb.client() as c:
        _pid, fid = setup_folder(c)
        owner_post_message(c, fid, "对话")
        _m, d = make_draft(c, fid, positive="草稿")
        c.patch("/api/wb/drafts/%d" % d["id"], json={"note": "改"})
        c.post("/api/wb/folders/%d/finalize" % fid, json={"draft_id": d["id"]})
        assert _ledger_total(c) == 0 and _gen_total(c) == 0


def test_message_validation_and_draft_cited_annotations(wb, mock_http):
    from wb_helpers import create_annotation, quick_generated_image

    with wb.client() as c:
        ctx = quick_generated_image(c, mock_http)
        fid, iid = ctx["fid"], ctx["image"]["id"]
        ann = create_annotation(c, iid, "领带不像")
        # 引用本文件夹批注合法
        msg, draft = make_draft(c, fid, positive="优化后的提示词", cited=[ann["id"]])
        assert draft["cited_annotation_ids"] == [ann["id"]]
        # 引用不存在批注 → 422 draft_invalid
        r = assistant_post(c, fid, "管家", draft={"positive": "ok", "cited_annotation_ids": [99999]})
        assert r.status_code == 422 and r.json()["error"]["code"] == "draft_invalid"
        # 逐条回应合法/非法
        ok = assistant_post(c, fid, "管家", body="逐条回应", replies=[{"annotation_id": ann["id"], "reply": "已加强暖色"}])
        assert ok.status_code == 201
        assert ok.json()["message"]["annotation_replies"] == [{"annotation_id": ann["id"], "reply": "已加强暖色"}]
        bad = assistant_post(c, fid, "管家", body="x", replies=[{"annotation_id": 99999, "reply": "?"}])
        assert bad.status_code == 422 and bad.json()["error"]["code"] == "draft_invalid"
        # 空消息 / 超长消息
        r_empty = c.post("/api/wb/folders/%d/messages" % fid, json={"body": "   ", "client_token": tok("e")})
        assert r_empty.status_code == 422 and r_empty.json()["error"]["code"] == "message_empty"
        r_long = c.post("/api/wb/folders/%d/messages" % fid, json={"body": "x" * 4001, "client_token": tok("l")})
        assert r_long.status_code == 422 and r_long.json()["error"]["code"] == "message_too_long"
        # 缺少 client_token
        r_no = c.post("/api/wb/folders/%d/messages" % fid, json={"body": "hi"})
        assert r_no.status_code == 422
        # 助手消息可空 body（只出草稿）
        r_only = assistant_post(c, fid, "管家", body="", draft={"positive": "只出卡片的草稿"})
        assert r_only.status_code == 201 and r_only.json()["draft"]["positive"] == "只出卡片的草稿"
        # 不存在的文件夹 → 404
        assert c.get("/api/wb/folders/9999/messages").status_code == 404
        assert c.get("/api/wb/folders/9999/drafts").status_code == 404
        assert c.get("/api/wb/folders/9999/versions").status_code == 404


def test_message_pagination_after_before_limit(wb):
    with wb.client() as c:
        _pid, fid = setup_folder(c)
        ids = []
        for i in range(5):
            r = owner_post_message(c, fid, "第 %d 条" % (i + 1))
            assert r.status_code == 201
            ids.append(r.json()["message"]["id"])
        full = c.get("/api/wb/folders/%d/messages" % fid).json()
        assert [m["id"] for m in full["items"]] == ids
        assert full["has_more"] is False
        # limit：取前 N 条 + has_more
        page = c.get("/api/wb/folders/%d/messages?limit=2" % fid).json()
        assert [m["id"] for m in page["items"]] == ids[:2] and page["has_more"] is True
        # after_id 增量游标
        page2 = c.get("/api/wb/folders/%d/messages?after_id=%d&limit=2" % (fid, ids[1])).json()
        assert [m["id"] for m in page2["items"]] == ids[2:4] and page2["has_more"] is True
        page3 = c.get("/api/wb/folders/%d/messages?after_id=%d&limit=10" % (fid, ids[3])).json()
        assert [m["id"] for m in page3["items"]] == ids[4:] and page3["has_more"] is False
        # before_id：取该 id 之前最近 N 条（升序返回）
        page4 = c.get("/api/wb/folders/%d/messages?before_id=%d&limit=2" % (fid, ids[4])).json()
        assert [m["id"] for m in page4["items"]] == ids[2:4]
        # limit 上限 200 不报错
        big = c.get("/api/wb/folders/%d/messages?limit=999" % fid).json()
        assert len(big["items"]) == 5


def test_f03_cross_folder_message_client_token_idempotent(wb):
    """F03 同口径：消息 client_token 跨文件夹重复 POST 也返回 200 duplicate 既有消息（不落新消息/不重复投递）。"""
    with wb.client() as c:
        pid, fid_a = setup_folder(c, project_name="项目甲", folder_name="文件夹甲")
        fid_b = create_folder(c, pid, "文件夹乙")["id"]
        r1 = owner_post_message(c, fid_a, "带 token 的消息", token="cross-msg-token-1")
        assert r1.status_code == 201
        mid = r1.json()["message"]["id"]
        r2 = owner_post_message(c, fid_b, "别处重复 token", token="cross-msg-token-1")
        assert r2.status_code == 200 and r2.json()["duplicate"] is True
        assert r2.json()["message"]["id"] == mid
        # 文件夹乙没有落新消息
        assert c.get("/api/wb/folders/%d/messages" % fid_b).json()["items"] == []
        assert len(c.get("/api/wb/folders/%d/messages" % fid_a).json()["items"]) == 1
        # 非冻结错误码 duplicate_token 已不再使用
        from pathlib import Path

        src = Path("workbench/services/wb_chat.py").read_text(encoding="utf-8")
        assert "duplicate_token" not in src
