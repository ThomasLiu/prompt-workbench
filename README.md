# 提示词工作台（Prompt Workbench）

本机单用户 Web 应用：**提示词库 + 不可变版本树/diff + 多轮对话改写 + 一次 N 张生成 + 上传图反推 + 系统配置（模型/能力指派/密钥/额度与用量）＋ 底部常驻额度用量栏**。

- 后端：FastAPI + SQLite（标准库 `sqlite3`），单进程。
- 前端：零构建原生 ES modules（无 npm、无 CDN，离线可用）。
- 模型：工作台自有模型清单与能力声明（`model_configs` + `capability_models`），生成 / 对话改写 / 反推一律按能力指派选模型，不内置任何厂商绑定。
- 生图可选后端：`paid_imagegen` 仅作为可选的第三方脚本后端保留（不选它就不涉及；不预读其预算/硬停/白名单状态）。
- 默认只监听 `127.0.0.1:8765`。

---

## 1. 快速开始

需要 Python 3.12（推荐用 [uv](https://github.com/astral-sh/uv) 管理虚拟环境；也可用其它方式建 `.venv`）。

```sh
# 依赖只装在本目录 .venv（不改系统 Python）
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt

# 运行（默认 127.0.0.1:8765；WB_HOME 默认 ~/.config/prompt-workbench）
./run.sh
# 或：.venv/bin/python -m workbench serve --host 127.0.0.1 --port 8765
```

- 首次启动自动建目录（0700）、迁移 SQLite（`$WB_HOME/workbench.sqlite3`，WAL/外键/触发器）、写入种子模型（`auto-route` 可选付费后端默认模型 + `seedream-readonly` 只读说明项，均不做任何外部厂商绑定）。
- 打开页面后先到「系统配置」：添加模型（生图模型 / 对话与反推模型 / Anthropic 兼容代理 / ComfyUI / 可选付费后端）→ 填密钥 → 在「能力指派」为生图/改图/对话改写/反推提示词各选一个已启用且具备该能力的模型（未指派时回退到「默认」且具备该能力的模型）→ 按需在「额度与用量」开启限额。
- 非回环地址绑定必须带 `--token <随机串>`（`--host 0.0.0.0 --port ... --token ...`）；否则拒绝启动。带 token 时可用 `?token=...` 换 HttpOnly cookie，或 `X-WB-Token` / `Authorization: Bearer`。
- 依赖锁版本：`requirements.txt`（fastapi==0.115.6 / uvicorn==0.34.0 / httpx==0.28.1 / python-multipart==0.0.20 / pytest==8.3.4）。

### CLI

```sh
.venv/bin/python -m workbench serve [--host 127.0.0.1] [--port 8765] [--token ...]
.venv/bin/python -m workbench migrate                 # 执行迁移（幂等，只前进；002 能力指派/模型种类；003 模型表 secret_name/secret_source）
.venv/bin/python -m workbench gc [--dry-run] [--apply] [--days N]   # 上传清理（默认只预览；--apply 才删）
.venv/bin/python -m workbench export [--out dump.json]             # 导出数据库 JSON 备份（0600，导出不含任何密钥值）
```

## 2. 配置、模型与密钥

- **WB_HOME**（默认 `~/.config/prompt-workbench`，可用环境变量 `WB_HOME` 覆盖）：`workbench.sqlite3`、`uploads/`、`outputs/YYYY/MM/<gen_id>/`、`tmp/`、`logs/workbench.log`（轮转 5MB×3，0600）、`secrets.env`（0600，默认本机只读密钥文件）、`secret-meta.json`（0600，仅脱敏尾号等元数据）、`config.json`。目录 0700、文件 0600；密钥目录/文件权限不符、符号链接、属主不符或不可读时拒绝启动（运行期拒绝覆盖）。
- **`$WB_HOME/config.json`**（可选，深合并默认值），常用键：
  - `context_turns`（默认 10，对话改写上下文轮数，也可在模型 `backend_config.context_turns` 覆盖）
  - `max_n_per_generation`（默认 4）
  - `paid_status_ttl_s`（默认 10）、`throttle_min_interval_s`（默认 10）、`requeue_delay_s`（默认 15）、`queue_max_rate_retries`（默认 20）、`imagegen_timeout_s`（默认 690）
  - `imagegen_path`（默认 `scripts/paid/imagegen.py`，仅 `paid_imagegen` 可选后端使用）、`paid_guard_path`（仅可选后端诊断/紧急停用使用）
  - `upload_max_bytes`（默认 10MB）、`gc_min_age_days`（默认 30）、`llm_system_prompt`（对话改写自定义系统提示词）、`disable_keychain`（禁用系统钥匙串；逐条密钥来源另由模型的 `secret_source` 选择）
  - 旧键 `llm`、`vlm`、`aux_daily_cap_cny` **已移除/不再读取**：对话改写、反推和限额全部改用工作台自己的模型配置与账本。

### 2.1 密钥（只进不出、接口可替换）

- **写入方式**：系统配置 → 模型管理 → 模型卡片「填写密钥 / 更换密钥 / 清除密钥」；或接口 `PUT /api/models/{key}/secret`（body `{"value": "..."}`，可选 `secret_name`）/ `DELETE /api/models/{key}/secret`（按该模型 `secret_source` 写入/清除对应位置）。
- **逐条来源**：创建/更新模型可设 `secret_source`（`file` 默认 / `keychain` / `paid_imagegen` 专用 `external`）与顶层 `secret_name`；系统配置 → 模型管理编辑弹窗逐条可选「本机只读密钥文件（默认）/ 系统钥匙串」。切换来源后需重新填写密钥（不自动搬运旧值）。
- **secret 名**：文本模型默认派生为 `MODEL_<KEY>_API_KEY`（`key` 转大写、非字母数字转下划线）；`backend_config.secret_name` 可显式指定；`http_json`/`comfyui` 直接使用模板里的 `{{secret:NAME}}` 名称。
- **不回显**：密钥接口只返回 `configured`（布尔）与 `masked_tail`；模型对象对应字段为 `secret_configured` 与 `masked_tail`（≥12 位显示末 4 位，8–11 位显示末 2 位，4–7 位不显示尾号；尾号另行保存，不从前端可读处推导）；日志、审计（`detail_json` 只记 `model_key`/`secret_name`）、导出（export）、界面都不出现明文或尾号之外的片段。保存时校验空值/空白/过短/超长（>512）/控制字符/引号等非法字符。
- **存储（默认＝本机只读密钥文件）**：`workbench/secrets.py` 定义可替换的 `SecretBackend` 接口（`get/set/delete/status/all_values`，均带可选 `source`；旧式仅 `name` 的后端仍兼容），业务代码只调接口。默认实现 `LocalSecretFileBackend`（旧名 `FileSecretBackend` 为兼容别名）：
  - 值写入 `$WB_HOME/secrets.env`：密钥目录 `$WB_HOME` 必须 0700、文件必须 0600、属主为当前用户、非符号链接、可读；新建目录用 0700 并复核（不受 umask 削弱）；原子写为同目录临时文件（O_EXCL、0600、fsync）→ chmod 0600 → `os.replace`，失败清理临时文件、旧文件保持不动。尾号等元数据单独存 `$WB_HOME/secret-meta.json`（0600，仅尾号/时间/来源，不含密钥值），模型配置与 DB 永不存密钥值。
  - **默认只读文件**：`secret_source=file`（默认）时只查 `secrets.env`，不再静默混读钥匙串或环境变量。**钥匙串逐条可选**：模型可设 `secret_source=keychain`，此时该条密钥才读写 macOS 系统钥匙串（`prompt-workbench-<name>` 服务名；`disable_keychain`/`WB_DISABLE_KEYCHAIN=1` 或非 macOS 时保存/状态/列表/连通测试返回 409 `secret_keychain_unavailable` 清晰错误、不崩）。写入经 Security.framework（ctypes）直接调用，明文不进子进程 argv；读取/删除用 `security` 命令且不含密钥参数。**环境变量默认不读**：仅显式设置 `WB_ALLOW_ENV_KEYS=1` 时才在未命中时回退进程环境变量。日志脱敏 `all_values()` 在无 keychain 引用（meta/cache 无 source=keychain）时零子进程，有引用时缓存优先、不重复扫描已知服务。旧式自定义 `SecretBackend` 未实现 `source` 参数时，keychain 请求会按旧接口调用（兼容预期，不具备钥匙串能力）。
  - **不可信拒绝**：目录/文件/元数据权限不符（含 group/other 位）、符号链接、属主不符、不可读 → 启动期校验拒绝启动并给出明确错误；运行期保存/删除/状态/列表/连通测试返回 409 `secret_store_untrusted`（中文提示修复 0700/0600 与属主），删除在校验通过前不动真值、原文件与权限保持不变。
  - 模型配置表 `model_configs` 只落引用名与来源（`secret_name` + `secret_source`，枚举 `file`/`keychain`/`external`；`external` 仅用于 `paid_imagegen`，其凭据由外部脚本自管）。测试可用 `InMemorySecretBackend` 注入。
- **`paid_imagegen` 可选后端**：其凭据由外部脚本自行管理，不使用工作台密钥（对其调用密钥接口返回 422 `secret_not_supported`）。
- 不再读取 `config.json` 的 `llm`/`vlm`、`ANTHROPIC_AUTH_TOKEN`、百炼 `DASHSCOPE_API_KEY` 作为固定通道；任何模型都可以使用工作台密钥里的任意名称（例如给 `openai_compat` 模型设 `secret_name: "DASHSCOPE_API_KEY"` 即可复用旧密钥文件里的值）。

### 2.2 模型种类与能力

| `backend_kind` | 用途 | 允许声明的能力 |
|---|---|---|
| `http_json` | 生图（通用 HTTP 接口 + 模板/透传） | 生图 `t2i` / 改图 `edit`（`capabilities.modes`，至少一个） |
| `comfyui` | 生图（ComfyUI 占位后端） | 生图 `t2i` / 改图 `edit` |
| `paid_imagegen` | 可选付费后端（外部脚本） | 生图 `t2i` / 改图 `edit` |
| `openai_compat` | 对话改写 / 反推提示词（OpenAI 兼容 chat/completions） | `capabilities.chat_rewrite` / `capabilities.img2prompt`（至少一个） |
| `anthropic_proxy` | 对话改写（Anthropic 兼容 Messages API） | 仅 `capabilities.chat_rewrite=true` |

- `capabilities_json` 结构在原字段（`modes`/`max_n`/`supports_*`/`sizes`/`language_hint`）基础上新增 `chat_rewrite: bool`、`img2prompt: bool`；保存时校验能力非空、与后端种类相容（文本后端 `modes` 必须为空；生图后端不能声明 `chat_rewrite`/`img2prompt`）。接口另返回 `capability_tags`（如 `["chat_rewrite","img2prompt"]`）供前端渲染 chips。
- 文本模型必须提供模型名（`model_name` 或 `backend_config.model`）与 http(s) `base_url`；`max_tokens`/`timeout_s`/`temperature`/`cost_cny_per_1k_in/out`/`context_turns`/`secret_name` 均在模型 `backend_config` 配置。
- 文本接口：`POST /api/models/{key}/test`：未配置密钥时不发网络请求并返回 `ok=false`；已配置时对 `base_url` 发一次 GET（¥0），结果记入 `last_test` 并显示在运行状态页。

### 2.3 按能力选模型

- `GET /api/capabilities` 返回四种能力（`t2i` 生图 / `edit` 改图 / `chat_rewrite` 对话改写 / `img2prompt` 反推提示词）各自的选项（仅已启用且具备该能力的模型）、当前指派、生效模型与警示。
- `PUT /api/capabilities/{capability}` body `{"model_key": "..."}` 改选即保存；`model_key: null` 清除指派。只能选已启用且具备该能力的模型（停用 409 `model_disabled`、不具备能力 422 `capability_mismatch`）。
- 生效规则：**能力指派优先** → 未单独指派时回退到「默认」且具备该能力的模型 → 都没有则明确中文错误（409 `model_unavailable`），不静默换模型、不发网络请求。
- 生成页模型下拉只列已启用且具备生图/改图能力的模型，默认选中「生图」能力指派/默认模型；`POST /api/generations` 与 `/api/generations/estimate` 的 `model_key` 可省略（按 `t2i`/`edit` 能力指派 → 默认模型解析），显式传入时作为按次指定并校验能力相容。对话改写与反推提示词服务按 `chat_rewrite` / `img2prompt` 解析（`POST /api/threads/{id}/messages` 与 `POST /api/img2prompt` 同样支持可选 `model_key` 按次指定）。
- 选中模型被停用/不再具备能力 → 能力页警示「已选的『X』已停用，请重新选择。」，执行处 409 并提示去系统配置；未填密钥 → 能力页提示去填写，执行处 409 `model_secret_missing`，不发任何网络请求。

### 2.4 工作台自有额度与用量账本（与旧付费守卫解耦）

- 配置存 `app_settings.quota = {enabled, daily_cny, total_cny}`（默认 `enabled=false`、两项上限 `null` = 不设上限）。接口：`GET /api/system/quota`、`PUT /api/system/quota`（校验：`enabled` 布尔、上限为大于 0 的有限数字或 `null`，拒绝 0/负数/非数字/布尔/超大值 422 `quota_invalid`）。
- **用量口径（展示、限额判断、报表共用同一套聚合）**：只统计工作台自己的记录——`generations.total_cost_cny` + `chat_messages.cost_cny` + `img2prompt_runs.cost_cny`；「今日」按本机本地日期（`+08:00` 时间戳日期前缀），「累计」为全部；按类型返回 `generation` / `chat_rewrite` / `img2prompt`（`usage` 为已记账用量，响应另含 `pending_cny` 在途预占）。
- **限额执行（`enabled=true` 时）**：
  - 生成提交前：以「已记账已用 + 在途预占」为基数再叠加本次预估——队列中/运行中的生成批次按 `max(est_cost_cny - total_cost_cny, 0)` 计入 `pending_cny`；若已用达到上限，或 `预估 > 0 且 已用 + 预估 > 上限`（含负/零估价仍按已用达到上限拦截），返回 409 `blocked_quota`（`details.scope = daily|total`，附 `used`/`recorded_used`/`pending_cny`/`cap`/`estimated_cny`），不建批次、不调用后端；
  - 对话改写与反推提示词创建前：当日/累计（已用 + 在途预占）达到上限即 409 `blocked_quota`（`scope`/`used`/`cap`），不落消息/不建 run、不发网络请求；
  - `enabled=false`：只统计展示、不拦截。
- **旧硬编码限额统一收口**：`aux_daily_cap_cny` 已移除且不生效；`http_json` 的 `backend_config.daily_cap_cny`/`total_cap_cny`/`single_max_cny` 仍可按非负数或 `null` 保存（兼容旧配置），但默认不设限、也不参与拦截（统一以「系统配置 → 额度与用量」为唯一限额来源）。
- **解耦**：`submit_generation` 预检不再调用 `paid.snapshot()`/`paid.estimate()` 的预算/白名单/硬停/审批判断；`paid_imagegen` 仅用于生图估价 dry-run 与执行。`/api/system/paid-status` 与 `POST /api/system/kill` 保留为可选付费后端诊断/控制（响应带 `diagnostic_only: true`），不参与工作台限额、底部栏与提交预检；`/api/reports/spend` 改为工作台自有账本（`quota` + `workbench_usage`）。

## 3. 功能与页面（四分区 + 系统配置四页签 + 底部额度栏）

- **提示词库**：搜索（标题/描述/标签/正文全文）/标签筛选/含归档/新建提示词；卡片显示头版本、版本数、最近缩略图与最近生成状态。
- **提示词详情工作区**（三栏）：
  - 编辑区（Positive/Negative/Note；旧版本只读，点「基于此版本编辑」；保存为新版本；重复内容 409 确认；分支提示）；
  - 版本历史树（父指针缩进、head 星标、来源、查看/diff/设为 head/基于此新建）+ 并排/内联 diff；
  - 对话改写（线程、上下文版本、候选卡 + 与 base 的 diff、存为新版本、复制、以候选继续对话；无可用模型/无密钥/额度用完时内联提示并禁用发送，输入内容保留不丢）；
  - 生成面板：模型下拉（仅已启用且具备生图/改图能力的模型）+ `params_schema` 驱动表单 + 参考图（edit）+ 原始 JSON 透传（仅开启模型）+ 费用预估（dry-run ¥0）+ 额度预检（超限时内联提示并禁用按钮，服务端 409 `blocked_quota` 兜底）+ 确认弹窗；
  - 结果区：批次卡片、2 列缩略图（灯箱/下载/取消排队项/重试失败项）、费用/缓存/错误码展示、轮询刷新。
- **反推提示词**：首次使用同意声明（记入 `app_settings.consent_img2prompt_at`）；上传（类型+魔数+宽高+sha256 去重）；三档风格；202 异步 run + 轮询；草稿可编辑；存为新提示词 v1 或追加为既有提示词新版本；历史 20 次；无可用模型/无密钥/额度用完时明确中文提示且不建 run。
- **生成历史**：全部批次（状态筛选，跳回提示词详情）；花费与对账改用工作台自有账本（今日/累计已用、按类型、按模型/提示词，`/api/reports/spend`）。
- **系统配置**（旧 `#/models`、`#/settings` 自动跳到对应页签）：
  - **模型管理**：模型卡片（显示名、启用/默认徽章、能力 chips、类型、`密钥：已配置（尾号 xxxx）/未配置`、最近连通测试）；填写/更换/清除密钥弹窗（`type=password`、永不回显、清除二次确认）；启用/停用（若被能力选用则确认）、设为默认、测试连通（¥0）、编辑（简化表单 + 高级 JSON：capabilities / params_schema / default_params / backend_config）、复制；空状态引导。
  - **能力指派**：生图/改图/对话改写/反推提示词四行，下拉只列已启用且具备能力的模型，改选即保存；未单独指派回退默认模型说明、停用/未填密钥警示与跳转、无模型空状态「去添加模型 →」。
  - **额度与用量**：`开启限额` 开关（`role=switch`）、`每日额度（¥）`/`总额度（¥）`（留空不设上限）、`保存额度`（未保存提示、校验、每日>总额提示、低于今日已用需确认）、当前用量卡（与底部栏同源）与按类型明细、规则说明。
  - **运行状态**：WB_HOME/DB/目录占用/版本/计数/gc 预览/同意声明、仅本机配置、可选付费后端说明（未使用/已启用为可选后端）、每个模型最近连通测试、能力指派现状、边界与安全说明；不再展示旧付费守卫硬停/白名单/额度原始 JSON。
- **底部额度用量栏**（`position: fixed; bottom: 0`，约 34px，不遮挡内容）：显示 `今日剩余/上限 · 总额剩余/上限` 或未开限额时的已用文案；状态含读取中、未开启、正常、≥80%「快用完了」、已用完（`#ff9b9e`，说明文字）、读取失败；右侧 `查看额度/查看原因/去设置限额/去系统配置` 跳转系统配置对应页签；`role="status" aria-live="polite"`；启动、路由切换、每 10 秒、额度保存后、生成/改写/反推完成后刷新；窄屏单行省略并保留 `title` 全文。

## 4. 安全边界

- 默认绑定 `127.0.0.1`；中间件校验 `Host` 白名单（`127.0.0.1:<port>`/`localhost:<port>`，防 DNS rebinding）、变更请求 `Origin` 同源（仅接受 `http://` 同 Host）、`X-WB-Request: 1` 自定义头；可选 `--token` 鉴权（常量时间比较）。
- `--host 0.0.0.0 --token <T>` 或绑定非回环地址时，Host 校验改为放行任意 Host（由 token 作为访问闸门，便于用局域网 IP 访问）；回环绑定仍严格校验。需要在回环绑定下额外允许某 Host 名时，在 `$WB_HOME/config.json` 配 `"extra_allowed_hosts": ["myhost.local:8765"]`。
- 所有响应带 `Content-Security-Policy: default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'`、`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`。
- 文件读回只走 DB 的 `rel_path` + `realpath` 必须在 WB_HOME 内（拒绝 `..`/绝对路径/符号链接逃逸）；上传/产物文件名由 sha256 生成，不使用客户端文件名作路径；拒绝 SVG。
- 密钥：写入走 `SecretBackend` 接口；默认本机只读密钥文件（目录 0700 / `secrets.env` 与 `secret-meta.json` 0600、属主校验、非符号链接、原子写）；钥匙串逐条可选（`secret_source=keychain`，写入经 Security.framework 不经 argv）；环境变量默认不读（仅 `WB_ALLOW_ENV_KEYS=1` 显式回退）；权限/属主/符号链接不符时拒绝启动，运行期保存/删除/状态返回 409 `secret_store_untrusted`，钥匙串不可用返回 409 `secret_keychain_unavailable`；密钥接口只返回 `configured` + `masked_tail`（模型对象为 `secret_configured` + `masked_tail` + `secret_source`，≥12 位末 4 位 / 8–11 位末 2 位 / 更短不显示）；日志统一脱敏（secret 原值、`Bearer …`、`sk-…`、`key=/token=/password=`、URL query、长随机串）并截断，默认 file 模式脱敏零子进程；审计 `detail_json` 只放 id/金额/名称/配置键（密钥事件只记 `model_key` + `secret_name`）；导出只含引用名与来源、不含任何密钥值。
- 日志只写方法/路径/状态码/耗时/队列元数据（call_id/退出码）；**不写 prompt 正文、negative、消息原文、图片 base64、密钥/Authorization**。
- 上传校验：仅 `image/png|jpeg|webp`、≤10MB、扩展名与魔数一致；去重（同 sha256 复用）；存储 0600。
- 提交前拦截（409）：工作台自有额度超限 `blocked_quota`（含 `scope`/`used`/`cap`）；`client_token` 幂等（重复 409 `duplicate_submit` 带 `generation_id`）；`paid_imagegen` 只读说明项不可执行（409 `model_not_executable`）；模型停用（409 `model_disabled`）；缺少密钥（409 `model_secret_missing`）；能力不相容（422 `capability_mismatch`）。

## 5. 生成队列与可选的 `paid_imagegen` 后端

- 单进程单 worker 串行队列；每次生成 N 张 = N 次后端调用（`paid_imagegen` 为 `imagegen.py --n 1` 子进程，共享 `task_key = wb/<prompt_id>/v<version_no>/g<generation_id>`；`http_json`/`comfyui` 每张一次 HTTP 调用）。
- **可选、非强耦合**：`paid_imagegen` 仅在用户把它添加/保留为模型并提交该模型时才会执行；工作台不预读其预算/白名单/硬停/审批状态做拦截，也不要求安装它。其自身退出码按后端失败展示：2 `E_USAGE`、10 `E_INTERNAL`、11 `E_ALLOWLIST`、12 `E_KILLED`（全失败则批次 `blocked`）、13 `E_BUDGET`、14 `E_APPROVAL`、15 回队（`not_before=now+15s`，上限 20 次 → `E_RATE`）、16 `E_HARDSTOP`/`E_BREAKER`、17 `E_UPSTREAM`（超时文案 → `uncertain`，不自动重提）。
- 队列节流：`paid_imagegen` 默认本地节流 10s；`http_json`/`comfyui` 可选模型级 `rate`（`min_interval_s`/`max_per_minute`/`max_concurrent`）。
- 启动恢复：`running` item → `uncertain`（`E_RESTART`），不自动重发；批次状态重算。
- `--prompt-file` 临时文件 0600、调用后删除；Prompt 不进命令行/日志。
- 产物落 `$WB_HOME/outputs/YYYY/MM/<gid>/<idx>-<sha8>.<ext>`（0600），DB 存 sha256/宽高/mime/大小；读回接口同源。

## 6. 模型配置示例

### 6.1 对话 / 反推模型（OpenAI 兼容）

```json
{
  "key": "my-openai-compat",
  "display_name": "我的对话与反推模型",
  "backend_kind": "openai_compat",
  "enabled": true,
  "model_name": "your-model-name",
  "capabilities": {"modes": [], "chat_rewrite": true, "img2prompt": true, "max_n": 1},
  "params_schema": {"version": 1, "params": []},
  "default_params": {},
  "backend_config": {
    "base_url": "https://api.example.com/v1",
    "max_tokens": 1200,
    "timeout_s": 60,
    "temperature": 0.1,
    "cost_cny_per_1k_in": 0.01,
    "cost_cny_per_1k_out": 0.03
  }
}
```

> 创建后通过系统配置页「填写密钥」或 `PUT /api/models/my-openai-compat/secret` 写入密钥（默认 secret 名 `MODEL_MY_OPENAI_COMPAT_API_KEY`；也可在 `backend_config.secret_name` 指定已有名称）。

### 6.2 对话改写模型（Anthropic 兼容 Messages API）

```json
{
  "key": "my-anthropic-proxy",
  "display_name": "本机 Anthropic 兼容代理",
  "backend_kind": "anthropic_proxy",
  "enabled": true,
  "model_name": "your-chat-model",
  "capabilities": {"modes": [], "chat_rewrite": true, "img2prompt": false, "max_n": 1},
  "params_schema": {"version": 1, "params": []},
  "default_params": {},
  "backend_config": {
    "base_url": "http://127.0.0.1:15721",
    "max_tokens": 1200,
    "timeout_s": 60,
    "cost_cny_per_1k_in": 0.002,
    "cost_cny_per_1k_out": 0.008
  }
}
```

### 6.3 生图模型（`http_json`，新增模型不改代码）

```json
{
  "key": "qwen-image",
  "display_name": "示例 HTTP 生图模型（端点/参数请以官方文档为准）",
  "backend_kind": "http_json",
  "enabled": true,
  "is_default": false,
  "capabilities": {"modes": ["t2i"], "max_n": 4, "supports_negative": true, "supports_seed": true, "supports_refs": false, "max_refs": 0, "sizes": ["1K", "2K"]},
  "params_schema": {
    "version": 1,
    "groups": [
      {"id": "basic", "label": "基础", "params": ["size", "n"]},
      {"id": "advanced", "label": "高级", "collapsed": true, "params": ["negative_prompt", "seed"]}
    ],
    "params": [
      {"key": "size", "label": "尺寸", "type": "size", "default": "1K", "options": ["1K", "2K"], "allow_custom": true},
      {"key": "n", "label": "张数", "type": "integer", "min": 1, "max": 4, "default": 1},
      {"key": "negative_prompt", "label": "负向提示", "type": "textarea", "default": ""},
      {"key": "seed", "label": "种子", "type": "integer", "min": 0, "max": 2147483647, "nullable": true}
    ],
    "raw_passthrough": {"enabled": true, "label": "额外 JSON（合并到 parameters）"}
  },
  "default_params": {"size": "1K", "n": 1},
  "backend_config": {
    "kind": "http_json",
    "url": "https://api.example.com/generate",
    "method": "POST",
    "timeout_s": 120,
    "headers": {"Authorization": "Bearer {{secret:MY_IMAGE_KEY}}", "Content-Type": "application/json"},
    "body_template": {
      "model": "your-image-model",
      "input": {"prompt": "{{positive}}", "negative_prompt": "{{param.negative_prompt}}"},
      "parameters": {"size": "{{param.size}}", "n": "{{param.n}}", "seed": "{{param.seed}}"}
    },
    "passthrough_path": "parameters",
    "response": {"images_path": "data[].url", "error_path": "code", "message_path": "message"},
    "pricing": {"unit_cny": 0.10, "by_size": {"1K": 0.10, "2K": 0.18}}
  }
}
```

> `backend_config.daily_cap_cny`/`total_cap_cny`/`single_max_cny` 仅为旧配置兼容字段：可留 `null`/省略，默认不设限且不拦截（限额统一在「系统配置 → 额度与用量」）。
> `comfyui` 为占位后端（`workbench/backends/comfyui.py`：`/prompt` → `/history/{id}` → `/view` → `/object_info`），已用 mock HTTP 与假适配器测试，不默认依赖 GPU；不支持 `raw_passthrough`。
> `/api/docs` 与 `/api/redoc` 已关闭；`GET /api/openapi.json` 仍可用。

## 7. 测试

```sh
.venv/bin/python -m pytest -q
```

- 全部测试在 `WB_HOME=<临时目录>`、禁外网 socket 守卫（仅允许 127.0.0.1/::1 与 unix socket）、fake `imagegen.py` 脚本 + 本地 mock HTTP 服务器下运行：**零真实网络、零真实付费**。
- 测试文件：
  - `tests/test_m1_prompts.py`：提示词库、不可变版本、分支、回滚、diff、搜索/标签/归档、审计
  - `tests/test_m2_models.py`：模型配置（种子/校验/脱敏/http_json 新模型不改代码/raw_passthrough）+ 可选后端诊断代理缓存
  - `tests/test_m2_generations.py`：生成链路（fan-out N、产物/sha/费用、退出码映射、幂等、重启恢复、估价、生成日/总额度拦截与边界/在途预占、解耦断言、取消/重试）
  - `tests/test_m3_chat.py`：对话改写（mock LLM，模型来自工作台配置）— 候选/adopt/旧版本不变、非法 JSON 重试、不可用/超时、无模型/无密钥零请求、额度拦截
  - `tests/test_m4_img2prompt.py`：上传校验/魔数/去重 + 反推（mock VLM，模型来自工作台配置）run 流转、adopt、缺 key/超时/重试、额度拦截、同意声明
  - `tests/test_m5_security.py`：Host/Origin/X-WB-Request/CSP、路径穿越、日志/脱敏、token 模式、密钥文件权限/符号链接/环境变量回退、禁外网守卫
  - `tests/test_m5_maintenance.py`：gc/export/CLI、comfyui 占位接口与假适配器/端到端、模型连通测试
  - `tests/test_m5_e2e_smoke.py`：离线全链路冒烟（建 v1 → 存 v2 → diff → fake 生成 4 张 → 回滚 → 上传 → mock 反推 → adopt）
  - `tests/test_fix_round1.py`：回归测试（exit 17 超时→uncertain 及若干安全/一致性加固）
  - `tests/test_m405_system_config.py`：模型能力声明与后端相容校验、能力指派与解析/按次指定（含改能力/改 kind 后 `incompatible`）、密钥设置/清除/不回显/校验/不可信文件拒绝覆盖/审计/导出、可替换 `SecretBackend`、用量聚合与额度状态、额度边界/负估价/在途预占、对话/反推限额拦截、无模型/无密钥零网络请求、旧付费守卫解耦断言、新种类连通与 `last_test`、生成按能力解析、v1→002→003 迁移升级
  - `tests/test_m409_secret_file_backend.py`：默认本机只读密钥文件（目录 0700/文件 0600/符号链接/属主/不可读/启动拒绝）、原子写失败保留旧文件且无临时残留、脱敏（API/日志/审计/导出无明文）、不可信拒绝覆盖 409 与删除前校验（meta 0644 时真值不丢）、逐条钥匙串选择与不可用清晰报错（含状态/test 409 信号）、Security.framework 写入不吃 argv、`all_values` 零子进程/缓存优先、环境变量默认不读+显式开关、DB 只存引用名与来源、003 迁移回填/幂等/崩溃恢复、`_call_with_source` 签名判定、meta 来源刷新
- 测试不会调用真实 `imagegen.py`（测试配置中的脚本路径指向 `tests/fake_imagegen.py`）。

## 8. 边界与不做的事

- 本仓库只包含工作台代码本身；不包含部署脚本、不包含真实生图脚本与密钥。
- 不发起真实付费生成 / 真实 LLM / 真实反推调用（实现中存在真实调用路径，但只在有密钥/配置且触发时执行；测试不触发）。
- 产物只落 `$WB_HOME/outputs/`，由用户手动下载/另存；不自动写入其它目录。
- 不做训练/LoRA/ControlNet 画布/局部重绘编辑器/视频/语音/排版/发布/GPU 推理/自动拉起 ComfyUI/团队审批流；不做多用户/登录系统。
- 已知取舍/待定：
  - 密钥存放已定：默认本机只读密钥文件（`$WB_HOME/secrets.env` 0600、目录 0700、原子写）；系统钥匙串在设置里逐条可选（模型 `secret_source=keychain`）；环境变量默认不读，仅 `WB_ALLOW_ENV_KEYS=1` 显式回退；模型配置表只存引用名 `secret_name` 与来源 `secret_source`，不存密钥值；是否加密留待后续按需扩展（已隔离在 `workbench/secrets.py` 的 `SecretBackend` 接口）。
  - 不提供 `DELETE /api/models/{key}` 路由：当前不支持删除模型（可停用模型；能力指派/历史批次仍保留引用）。
  - 旧模型级限额字段（`daily_cap_cny`/`total_cap_cny`/`single_max_cny`）与 `aux_daily_cap_cny` 不再生效；只在「系统配置 → 额度与用量」配置唯一限额。
  - 额度拦截口径：生成按 `queued/running` 批次 `max(est_cost_cny - total_cost_cny, 0)` 计入在途预占，消除连续提交同一估价的整批超额窗口；`img2prompt` 异步 run 创建前已按已用（+在途）≥上限拦截、但其运行耗时短且无预估价字段，不另占额度；并发对话在请求期间（同步调用）也不占在途额度，极端并发下有单次超额小窗口（单用户本机可接受）。
  - 模型级 `capabilities.max_n` 仍按 1–10 校验；文本模型 `max_n` 恒为 1。
  - `/api/docs`、`/api/redoc` 关闭（`GET /api/openapi.json` 可用）；`http_json` 按张 fan-out（单次请求体 `{{param.n}}` 恒为 1）；`raw_passthrough` 仅 `http_json` 且 schema 允许时生效，保留字段（model/prompt/positive/negative/input/messages/image/images）覆盖 → 422；`POST /cancel` 只取消 `queued` item，运行中的 item 跑完后按实际结果落终态；`not_before` 使用带微秒的 ISO-8601（`+08:00`）；上传同 sha256 去重保留首次 `purpose`；`paid_imagegen` 新建/编辑仅允许 `provider=auto`，种子 `seedream-readonly` 为停用只读说明项；`estimate` 同时给出 `unit_cost_cny`/`est_total_cny` 与别名 `est_cost`，并返回 `quota`/`quota_block`；模型配置 `backend_config` 返回时对非占位符的敏感头/疑似明文密钥打码。

## 9. 目录结构

```
.
  pyproject.toml / requirements.txt / run.sh / .gitignore / README.md
  workbench/
    __main__.py            # serve | migrate | gc | export
    config.py              # WB_HOME、Settings、日志（不绑定厂商通道）
    secrets.py             # SecretBackend 接口 + LocalSecretFileBackend（默认本机只读密钥文件 secrets.env + 逐条钥匙串 + secret-meta.json + 启动校验）+ InMemorySecretBackend
    db.py                  # sqlite 连接、迁移、事务、种子
    migrations/001_init.sql / 002_system_config.sql / 003_secret_source.sql  # 002：模型种类扩展、capability_models、last_test；003：secret_name/secret_source
    paid.py                # 可选 paid_imagegen/paid_guard 子进程封装（status/budget/report/estimate/probe/kill + 缓存）
    queue.py               # 单 worker 串行队列（fan-out/节流/回队/恢复/产物）
    services/              # prompts, versions, diffing, models(能力/密钥/指派), quota(账本), generations, chat, img2prompt, images, audit, llm_json, maintenance
    backends/              # base, paid_imagegen(可选), http_json, comfyui(占位)
    llm/                   # base, anthropic_proxy, openai_compat（按模型配置与 SecretBackend 调用）
    api/                   # app(中间件/错误体/静态) + routes_{system,prompts,chat,img2prompt,models,config,generations}
    static/                # index.html + styles.css + app.js + js/{api,ui}.js + js/views/{prompts,img2prompt,history,config}.js
  tests/                   # conftest(禁外网/夹具) + fake_imagegen.py + mock_http.py + 测试文件（含 test_m405_system_config.py）
```
