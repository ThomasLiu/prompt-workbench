# prompt-workbench 后端说明（item 472 通用工作台）

本文件补充 item 472 通用版后端的接口、对话助手投递、服务商适配器与去限额实现说明；
契约权威为事项材料库《2026-12-31-技术方案-提示词工作台通用版.md》（§3 DDL / §4 接口契约 / §5 访问控制矩阵 / §12.3 冻结清单）。

## 1. 数据模型：迁移 004

- `workbench/migrations/004_generic_workbench.sql`：项目/文件夹（软删）、设置变更历史、文件夹会话/草稿/敲定版本（不可变触发器）、评审请求与条目、批注、服务商配置、生成组、`generations` 重建（`prompt_id/prompt_version_id` 可空 + 通用工作台新列）、`generation_items` 标记/审阅/定稿/批注计数列、`folder_generation_defaults`、`usage_ledger`（追加写 + 关键列不可改触发器 + 旧批次回填 + 删除旧 `app_settings.quota`）。
- 迁移器（`db.py`）按 `NNN_*.sql` 顺序执行，脚本整体在 `BEGIN IMMEDIATE … COMMIT` 且 `PRAGMA foreign_keys=OFF` 下运行；干净库从 001 依序到 004，旧基线库只补跑 004 并回填旧批次流水。

## 2. `/api/wb` 接口一览（前端按冻结契约编码）

| 模块 | 接口 |
|---|---|
| `routes_wb_projects.py` | A1–A11：项目/文件夹 CRUD、按名查找、计数、软删 |
| `routes_wb_settings.py` | B1–B3：本机设置（对话助手、定稿授权 none/list/all + 历史）仅主人 |
| `routes_wb_chat.py` | C1–C10：会话消息（主人发消息触发投递/助手回帖带草稿/逐条回应）、草稿编辑/废弃、敲定版本 |
| `routes_wb_generations.py` | D1–D11：模型面板、生成面板、预估、提交生成组（1–4 模型 × 1–4 张）、组详情/进度、批次、图片批量读 |
| `routes_wb_images.py` | E1–E11：图片列表（多维筛选 + facets）、详情、原图、批注 CRUD、评审请求、叠加图 |
| `routes_wb_marks.py` | F1–F11：不错、审阅状态机（请主人看仅 bot；已看/退回仅主人）、定稿/取消/批量、定稿列表 |
| `routes_wb_search.py` | G1：全局关键词搜索 + 多维筛选（命中字段与摘要） |
| `routes_wb_usage.py` | H1–H2：使用流水查询、五维汇总（模型/提示词版本/项目文件夹/发起方/日期） |
| `routes_wb_providers.py` | I1–I12：服务商模板/配置/密钥/测试/拉取/候选/入库/启停/重测（全部仅主人） |

身份：请求头 `X-WB-Bot: <bot 名称>`（不带 = 主人；中文名称按 UTF-8 字节传输，服务端按 UTF-8 回译）。
写请求仍需 `X-WB-Request: 1` 且 Origin 同源（既有中间件）。权限错误码：`owner_only`、`finalize_not_authorized`、`not_chat_assistant`、`not_review_requester`、`bot_identity_required`。

## 3. 对话助手投递（`services/assistant_delivery.py`）

- 对话助手是工作台级唯一设置（`app_settings.wb_chat_assistant`），所有文件夹共用，不存在按文件夹绑定字段。
- 选择实现：环境变量 `WB_ASSISTANT_DELIVERY=mock|command|orca` > `config.json` 的 `assistant_delivery_command` 非空 → `CommandDelivery` > `assistant_delivery_backend`（默认 `orca`）。
- **Orca CLI 参数已实测核实**（`orca orchestration send --help`，2026-12-31）：
  `orca orchestration send --to bot:<名称> --type question --subject "<项目名> / <文件夹名> · 新消息" --body-file <临时文件>`；
  `--to bot:<名>` 配合 `--type question`（或 handoff/status）可用，`--body-file` 支持路径（亦支持 `-` 读 stdin）；
  argv 以列表直接传给 `subprocess.run(..., shell=False)`，不经过 shell。可执行名由 `config.orca_cli_path`（默认 `orca`）覆盖，测试用 `tests/fake_orca_cli.py`。
- 超时：`assistant_delivery_timeout_s`（默认 15s；环境变量 `WB_ASSISTANT_TIMEOUT_S` 可覆盖）。
- 结果映射：退出码 0 → `delivered`；超时 → `failed/assistant_timeout`；找不到 orca → `failed/assistant_cli_missing`；输出含 bot not found/不存在/unknown → `failed/assistant_not_found`；其他非 0 → `failed/assistant_unreachable`（错误文本经 `redact`）。
- 未设置对话助手：消息仍落库，`delivery_status='not_applicable'`、`delivery_error` 给可读中文；设置助手后 `POST /api/wb/folders/{fid}/messages/{mid}/retry` 重投**同一消息**（不新建消息、不产生费用）。
- `MockDelivery`（测试/演示）：记录到 `$WB_HOME/tmp/assistant_delivery_log.jsonl`，行为由 `config.assistant_delivery_mock_result`（ok/fail/timeout/not_found）或环境变量 `WB_ASSISTANT_DELIVERY_MOCK_RESULT` 控制；`assistant_delivery_mock_auto_reply` 默认关闭。
- 投递正文包含：文件夹/项目名、`GET /api/wb/folders/<fid>/messages`、回帖 `POST` 示例（带 `X-WB-Bot` 与 `X-WB-Request: 1`）、评审请求读取地址、主人消息原文；不写入日志正文（日志只记 backend/status/exit/耗时）。

## 4. 服务商适配器（`services/provider_adapters.py` + `services/providers.py`）

- 模板：`volcengine`（火山方舟，内置目录 `doubao-seedream-5-5-261028`）、`minimax`（内置目录 `MiniMax-H3-Image`，标生图/改图）、`openai_compat`（自定义 base URL，`GET {base}/models` 拉取候选）。全部 `verified:false`，真实字段未核实项集中在本文件与 `services/providers.py`。
- 勾选入库 = 写 `model_configs`（`backend_kind='http_json'`，`provider_config_id/remote_model_id/model_source/unit_price_cents/price_source`），`backend_config` 由模板生成（`{{secret:PROVIDER_<TEMPLATE>_<8HEX>_API_KEY}}`），队列与 `http_json` 后端零改动。
- ¥0 探针：`GET {base}/models`（Bearer）；401/403 → `provider_auth_failed`；超时 → `provider_timeout`；网络 → `provider_unreachable`；其他非 2xx → `provider_http_error`；404/405/501：`openai_compat` → `failed/provider_not_found`，内置目录模板 → `unverified`（附说明，不阻塞内置目录入库）。
- 单价只读（O9）：候选建议值来自服务商元数据带价（`provider_metadata`）或 `BUILTIN_PRICE_TABLE`（`builtin_table`，首版为空），都没有则为 `NULL`（「无单价记录」，不计入金额合计、计入未计价张数）。入库请求体的 `unit_price_cents` 被忽略。
- 密钥只写入 `SecretBackend`（默认本机只读密钥文件 0600/目录 0700），接口只返回 `configured + masked_tail`；错误消息经 `redact`，日志/审计/导出/DB 不含明文。

## 5. 去限额（AC-89 / 技术方案 §9）

- 已删除：`api/routes_config.py`（`/api/system/quota`）、`services/quota.py` 中的额度配置/拦截/状态函数、`services/generations.py` 的提交前额度预检、`services/chat.py` 与 `services/img2prompt.py` 的 `check_quota_before_spend` 调用；`/api/system/info` 与 `/api/reports/spend` 去掉 `quota` 字段（`/api/system/info` 保留只读 `usage` 聚合）。
- 旧测试同步改为「有历史花费仍可提交」「旧额度路由 404」；`/api/wb/folders/{fid}/generations` 与预估接口不再有任何金额拦截，预估仅展示。
- 旧深色前端的下线（删除 `static/index.html|app.js|styles.css|js/**` 与额度界面）由前端 worker（T3）执行；后端 `/` 与页面路径均回退到 `static/wb/index.html`（T3 未合入前返回最小占位页）。

## 6. 使用流水与核算

- `usage_ledger`：每批次 1 行；提交时插入 queued 初值，`compute_generation_status` 钩子（`services/generations.py`）同步终态（`status/succeeded_n/uncertain_n/amount_cents/uncertain_mark/finished_at`），旧 `/api/generations` 批次也补插（`folder_id=NULL`、`prompt_source='library'`、发起方主人）。
- 金额口径（整数分）：有单价成功 = 单价×成功张数；部分成功/不确定 = 单价×(成功+不确定)，有不确定标待核对；失败/取消 = 0；无单价且未终态失败 → NULL（未计价）。`http_json` 超时（`HttpJsonError.timed_out`）在队列中归为 `uncertain`，不自动重投、不产生第二条流水。
- 五维汇总在 Python 侧对同一筛选结果聚合，保证「每个维度的分组之和 == totals」；日期维度按北京时间自然日（`ledger_date = created_at[:10]`）。

## 7. 测试

- 新增 `tests/test_m472_*.py`（迁移/项目/会话/生成/详情/批注评审/优化流程/再生成/标记定稿导出/搜索 URL/使用历史/服务商/bot 权限/安全/通用文案）与夹具 `tests/fake_provider_server.py`、`tests/fake_orca_cli.py`、`tests/wb_helpers.py`；全部离线（本地 mock HTTP、mock 投递、fake imagegen），零真实网络、零花费。
- 运行：`cd <repo> && .venv/bin/python -m pytest -q`。
