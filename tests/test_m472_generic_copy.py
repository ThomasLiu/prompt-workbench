"""item 472 通用性/禁用词机检（AC-89 前端禁用词、AC-106b 通用文案）。"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STATIC_WB = ROOT / "workbench" / "static" / "wb"

# design-spec v2 §11.1 / 技术方案 §10.4 禁用词（不区分大小写）
FRONTEND_BANNED = (
    # 场景类
    "形象设计", "角色设计", "角色设定", "控制台", "商品卖点", "场景模式", "切换场景",
    "电商", "公众号", "海报",
    # 额度类（含否定句）
    "额度", "限额", "上限", "剩余", "超额", "阈值", "余额", "配额", "预算", "blocked_quota", "quota",
    # 对话对象绑定类
    "绑定对话对象", "对应 Orca bot", "选择对话对象",
    # 旧页文字
    "反推提示词", "查看额度", "额度用量",
)
BACKEND_BANNED = (
    "形象设计", "角色设定", "商品卖点", "场景模式", "切换场景",
    "绑定对话对象", "选择对话对象", "对应 Orca bot",
)


def _scan_frontend() -> list[tuple[str, str]]:
    hits: list[tuple[str, str]] = []
    if not STATIC_WB.is_dir():
        return hits
    for p in sorted(STATIC_WB.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in (".html", ".js", ".css", ".svg", ".json", ".txt"):
            continue
        text = p.read_text(encoding="utf-8", errors="ignore").lower()
        for word in FRONTEND_BANNED:
            if word.lower() in text:
                hits.append((str(p.relative_to(ROOT)), word))
    return hits


def test_ac89_no_quota_words_in_frontend():
    if not STATIC_WB.is_dir():
        pytest.skip("workbench/static/wb 由 T3 前端 worker 交付；未合入前跳过前端源码扫描")
    hits = _scan_frontend()
    assert hits == [], hits
    # 旧深色 SPA 已下线（不再被任何页面加载）：旧静态文件应已由 T3 删除
    for old in ("index.html", "app.js", "styles.css"):
        assert not (ROOT / "workbench" / "static" / old).exists(), old


def test_ac106b_generic_copy_check():
    # 1) 后端新增通用后端代码不含场景专属产品名/绑定措辞
    hits: list[tuple[str, str]] = []
    for p in sorted((ROOT / "workbench").rglob("*.py")):
        if "static" in p.parts:
            continue
        text = p.read_text(encoding="utf-8")
        for word in BACKEND_BANNED:
            if word in text:
                hits.append((str(p.relative_to(ROOT)), word))
    assert hits == [], hits
    # 2) 新接口的公开文案使用中性词（「单次最多选 4 个模型」/「每个模型 1–4 张」）
    gens_src = (ROOT / "workbench" / "services" / "wb_generations.py").read_text(encoding="utf-8")
    assert "单次最多选" in gens_src and "1–4" in gens_src
    # 3) 前端源码（T3 交付后生效）
    if STATIC_WB.is_dir():
        fe_hits = _scan_frontend()
        assert fe_hits == [], fe_hits
        # 导航/空态不得出现绑定字段与旧页入口
        index = (STATIC_WB / "index.html").read_text(encoding="utf-8")
        assert "quota" not in index.lower()
