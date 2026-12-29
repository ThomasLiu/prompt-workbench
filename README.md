# 提示词工作台（Prompt Workbench）

本机单用户 Web 应用：**提示词库 + 不可变版本树/diff + 多轮对话改写 + 一次 N 张生成 + 上传图反推 + 模型配置/高级参数/JSON 透传**。

- 后端：FastAPI + SQLite（标准库 `sqlite3`），单进程。
- 前端：零构建原生 ES modules（无 npm、无 CDN，离线可用）。
- 生图：通过外部脚本子进程调用（默认 `scripts/paid/imagegen.py`，可配置），工作台本身不经手生图密钥。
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

- 首次启动会自动建目录（0700）、迁移 SQLite（`$WB_HOME/workbench.sqlite3`，WAL/外键/触发器）、写入种子（`auto-route` 默认模型 + `seedream-readonly` 只读说明项）。
- 非回环地址绑定必须带 `--token <随机串>`（`--host 0.0.0.0 --port ... --token ...`）；否则拒绝启动。带 token 时可用 `?token=...` 换 HttpOnly cookie，或 `X-WB-Token` / `Authorization: Bearer`。
- 依赖锁版本：`requirements.txt`（fastapi==0.115.6 / uvicorn==0.34.0 / httpx==0.28.1 / python-multipart==0.0.20 / pytest==8.3.4）。

### CLI

```sh
.venv/bin/python -m workbench serve [--host 127.0.0.1] [--port 8765] [--token ...]
.venv/bin/python -m workbench migrate                 # 执行迁移（幂等，只前进）
.venv/bin/python -m workbench gc [--dry-run] [--apply] [--days N]   # 上传清理（默认只预览；--apply 才删）
.venv/bin/python -m workbench export [--out dump.json]             # 导出数据库 JSON 备份（0600，模型配置脱敏）
```

## 2. 配置与密钥

- **WB_HOME**（默认 `~/.config/prompt-workbench`，可用环境变量 `WB_HOME` 覆盖）：`workbench.sqlite3`、`uploads/`、`outputs/YYYY/MM/<gen_id>/`、`tmp/`、`logs/workbench.log`（轮转 5MB×3，0600）、`secrets.env`、`config.json`。目录 0700、文件 0600。
- **`$WB_HOME/config.json`**（可选，深合并默认值），常用键：
  - `llm`: `{kind:"anthropic_proxy", base_url, model, max_tokens, timeout_s, context_turns, cost_cny_per_1k_in/out}`（`kind` 亦可 `openai_compat`，密钥名 `secret_name` 默认 `OPENAI_API_KEY`）
  - `vlm`: `{kind:"openai_compat", base_url, model, secret_name:"DASHSCOPE_API_KEY", max_tokens, timeout_s, temperature, vlm_key}`
  - `aux_daily_cap_cny`（默认 2.0）、`max_n_per_generation`（默认 4）
  - `paid_status_ttl_s`（默认 10）、`throttle_min_interval_s`（默认 10）、`requeue_delay_s`（默认 15）、`queue_max_rate_retries`（默认 20）、`imagegen_timeout_s`（默认 690）
  - `imagegen_path`（默认 `scripts/paid/imagegen.py`，相对项目根）、`paid_guard_path`（默认同目录 `paid_guard.py`）
  - `upload_max_bytes`（默认 10MB）、`gc_min_age_days`（默认 30）
- **密钥读取顺序**（`SecretsStore`）：
  1. `$WB_HOME/secrets.env`（必须 0600、属主当前用户、非符号链接）：`KEY=value` 每行一个；
  2. macOS Keychain：`security find-generic-password -s prompt-workbench-<name> -w`（`DASHSCOPE_API_KEY→prompt-workbench-dashscope` 等）；
  3. 进程环境变量**默认不读**，仅 `WB_ALLOW_ENV_KEYS=1` 时作为最后回退。
- **唯一例外**：本机 Anthropic 兼容代理（如 cc-switch）的 `ANTHROPIC_BASE_URL` / `ANTHROPIC_AUTH_TOKEN` 只从进程环境读（仅内存请求头，不落库/日志/响应/前端）。
- **生图密钥完全不进工作台**：只由 `imagegen.py` 子进程用其自己的凭据配置。模型配置模板只存 `{{secret:NAME}}` 引用；保存时拒绝疑似明文密钥/未用占位符的敏感请求头。
- **反推（图生文）key**：`$WB_HOME/secrets.env` 写入 `DASHSCOPE_API_KEY=...`（0600）或 Keychain `prompt-workbench-dashscope`。未配置时反推 run 立即 `failed`（error 明示「未配置百炼密钥 DASHSCOPE_API_KEY」），**不发任何网络请求、不静默降级**。
- **外部生图脚本**：本仓库默认不捆绑 `scripts/paid/imagegen.py` / `paid_guard.py`。使用付费生图通道时，请自备符合接口约定的脚本，或用 `config.json` 的 `imagegen_path` / `paid_guard_path` 指向你的实现；测试使用 `tests/fake_imagegen.py`，无需真实脚本即可跑通。

## 3. 功能与页面（六分区）

- **提示词库**：搜索（标题/描述/标签/正文全文）/标签筛选/含归档/新建提示词；卡片显示头版本、版本数、最近缩略图与最近生成状态。
- **提示词详情工作区**（三栏）：
  - 编辑区（Positive/Negative/Note；旧版本只读，点「基于此版本编辑」；保存为新版本；重复内容 409 确认；分支提示）；
  - 版本历史树（父指针缩进、head 星标、来源、查看/diff/设为 head/基于此新建）+ 并排/内联 diff；
  - 对话改写（线程、上下文版本、快捷指令、候选卡 + 与 base 的 diff、存为新版本、复制、以候选继续对话；已采纳显示「已存为 vN」）；
  - 生成面板：模型下拉 + **params_schema 驱动表单**（基础/高级折叠、按 capability 显隐）+ 参考图（edit）+ 原始 JSON 透传（仅开启模型）+ 费用预估（`--dry-run`，¥0）+ 确认弹窗；
  - 结果区：批次卡片、2 列缩略图（灯箱/下载/取消排队项/重试失败项）、费用/缓存/错误码展示、轮询刷新。
- **反推提示词**：首次使用同意声明（记入 `app_settings.consent_img2prompt_at`）；上传（类型+魔数+宽高+sha256 去重）；三档风格（zh_natural / en_natural / en_tags）；202 异步 run + 轮询；草稿可编辑；存为新提示词 v1 或追加为既有提示词新版本；历史 20 次。
- **模型配置**：卡片列表（后端种类、能力、密钥引用清单、启停/默认/测试连通 ¥0/复制/编辑）；JSON 编辑 capabilities / params_schema / default_params / backend_config + schema 预览。新增 `http_json`/`comfyui` 模型**不改代码**。`http_json` 可选 `rate`：`min_interval_s`、`max_per_minute`（60s 滑动窗口，队列实际等待）、`max_concurrent`（单 worker 串行天然=1，仅校验 1–16）；`comfyui` 为占位后端，不支持 `raw_passthrough`（保存与提交均 422）。
- **生成历史与花费**：全部批次（状态筛选，跳回提示词详情）；花费卡（paid budget/report + 工作台按模型/按提示词统计）。
- **系统设置/状态**：WB_HOME/DB 大小/目录占用/gc 预览/LLM 与 VLM 配置（只显示是否已配置密钥）/paid status 原始 JSON。

## 4. 安全边界

- 默认绑定 `127.0.0.1`；中间件校验 `Host` 白名单（`127.0.0.1:<port>`/`localhost:<port>`，防 DNS rebinding）、变更请求 `Origin` 同源（仅接受 `http://` 同 Host）、`X-WB-Request: 1` 自定义头；可选 `--token` 鉴权（常量时间比较）。
- `--host 0.0.0.0 --token <T>` 或绑定非回环地址时，Host 校验改为放行任意 Host（由 token 作为访问闸门，便于用局域网 IP 访问）；回环绑定仍严格校验。需要在回环绑定下额外允许某 Host 名时，在 `$WB_HOME/config.json` 配 `"extra_allowed_hosts": ["myhost.local:8765"]`。
- 所有响应带 `Content-Security-Policy: default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'`、`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`。
- 文件读回只走 DB 的 `rel_path` + `realpath` 必须在 WB_HOME 内（拒绝 `..`/绝对路径/符号链接逃逸）；上传/产物文件名由 sha256 生成，不使用客户端文件名作路径；拒绝 SVG。
- 日志只写方法/路径/状态码/耗时/队列元数据（call_id/退出码）；审计 `audit_events.detail_json` 只放 id/哈希/金额/退出码/来源。**不写 prompt 正文、negative、消息原文、图片 base64、密钥/Authorization**。
- 错误文本统一脱敏（secret 原值、`Bearer …`、`sk-…`、`key=/token=/password=`、URL query、长随机串）并截断 ≤500。
- 上传校验：仅 `image/png|jpeg|webp`、≤10MB、扩展名与魔数一致；去重（同 sha256 复用）；存储 0600。
- 生图提交前拦截（409）：KILL、主通道硬停、预算（总量/日/单 bot，http_json 走模型级 cap）、超审批阈值未给 approval；`client_token` 幂等（重复 409 `duplicate_submit` 带 `generation_id`）。

## 5. 生成队列与 paid 通道要点

- 单进程单 worker 串行队列；每次生成 N 张 = N 次 `imagegen.py --n 1` 子进程调用，共享 `task_key = wb/<prompt_id>/v<version_no>/g<generation_id>`；默认本地节流 10s；exit 15 回队（`not_before=now+15s`，上限 20 次 → `E_RATE`）。
- 退出码映射：0 成功（cached=true 费用 0）；2 `E_USAGE`；10 `E_INTERNAL`；11 `E_ALLOWLIST`；12 `E_KILLED`（全失败则批次 `blocked`）；13 `E_BUDGET`；14 `E_APPROVAL`；15 回队；16 `E_HARDSTOP`/`E_BREAKER`；17 `E_UPSTREAM`（真实 `timed out` / timeout / 超时 → `uncertain`，不自动重提）。
- 启动恢复：`running` item → `uncertain`（`E_RESTART`），不自动重发；批次状态重算（其余成功 → `partial`）。
- `--prompt-file` 临时文件 0600、调用后删除；Prompt 不进命令行/日志。
- 产物落 `$WB_HOME/outputs/YYYY/MM/<gid>/<idx>-<sha8>.<ext>`（0600），DB 存 sha256/宽高/mime/大小；读回接口同源。

## 6. 模型配置示例（新增 http_json 模型不改代码）

```json
{
  "key": "qwen-image",
  "display_name": "DashScope Qwen-Image（示例，端点/参数请以官方文档为准）",
  "backend_kind": "http_json",
  "enabled": true,
  "is_default": false,
  "capabilities": {"modes":["t2i"],"max_n":4,"supports_negative":true,"supports_seed":true,"supports_refs":false,"max_refs":0,"sizes":["1K","2K"]},
  "params_schema": {
    "version": 1,
    "groups": [
      {"id":"basic","label":"基础","params":["size","n"]},
      {"id":"advanced","label":"高级","collapsed":true,"params":["negative_prompt","seed","prompt_extend"]}
    ],
    "params": [
      {"key":"size","label":"尺寸","type":"size","default":"1K","options":["1K","2K"],"allow_custom":true},
      {"key":"n","label":"张数","type":"integer","min":1,"max":4,"default":1},
      {"key":"negative_prompt","label":"负向提示","type":"textarea","default":""},
      {"key":"seed","label":"种子","type":"integer","min":0,"max":2147483647,"nullable":true},
      {"key":"prompt_extend","label":"提示词扩写","type":"boolean","default":true}
    ],
    "raw_passthrough": {"enabled": true, "label": "额外 JSON（合并到 parameters）"}
  },
  "default_params": {"size":"1K","n":1,"prompt_extend":true},
  "backend_config": {
    "kind": "http_json",
    "url": "https://dashscope.aliyuncs.com/api/v1/services/aigc/text2image/image-synthesis",
    "method": "POST",
    "timeout_s": 120,
    "headers": {"Authorization":"Bearer {{secret:DASHSCOPE_API_KEY}}","Content-Type":"application/json"},
    "body_template": {
      "model": "qwen-image",
      "input": {"prompt":"{{positive}}","negative_prompt":"{{param.negative_prompt}}"},
      "parameters": {"size":"{{param.size}}","n":"{{param.n}}","seed":"{{param.seed}}","prompt_extend":"{{param.prompt_extend}}"}
    },
    "passthrough_path": "parameters",
    "response": {"images_path": "output.results[].url", "error_path": "code", "message_path": "message"},
    "pricing": {"unit_cny": 0.10, "by_size": {"1K": 0.10, "2K": 0.18}},
    "daily_cap_cny": 2, "total_cap_cny": 10, "single_max_cny": 0.5
  }
}
```

> 说明：上面示例的端点/参数/响应路径仅作配置示范，**未经真实付费调用核实**，请按官方文档核对。
> `comfyui` 后端为占位接口（`workbench/backends/comfyui.py`：`/prompt` → `/history/{id}` → `/view` → `/object_info`），已用 mock HTTP 与假适配器测试，不默认依赖 GPU；该后端暂不支持 `raw_passthrough`。
> `/api/docs` 与 `/api/redoc` 已关闭；`GET /api/openapi.json` 仍可用。

## 7. 测试

```sh
.venv/bin/python -m pytest -q
```

- 全部测试在 `WB_HOME=<临时目录>`、禁外网 socket 守卫（仅允许 127.0.0.1/::1 与 unix socket）、fake `imagegen.py` 脚本 + 本地 mock HTTP 服务器下运行：**零真实网络、零真实付费**。
- 测试文件：
  - `tests/test_m1_prompts.py`：提示词库、不可变版本、分支、回滚、diff、搜索/标签/归档、审计
  - `tests/test_m2_models.py`：模型配置（种子/校验/脱敏/http_json 新模型不改代码/raw_passthrough）+ 预算状态代理缓存
  - `tests/test_m2_generations.py`：生成链路（fan-out N、共享 task_key、产物/sha/费用、退出码映射、幂等、重启恢复、估价与拦截、取消/重试）
  - `tests/test_m3_chat.py`：对话改写（mock LLM）— 候选/adopt/旧版本不变、非法 JSON 重试 1 次、已采纳 409、不可用/超时、aux cap
  - `tests/test_m4_img2prompt.py`：上传校验/魔数/去重 + 反推（mock VLM）run 流转、adopt 新条目/新版本、空输出/缺 key/超时/重试、aux cap、同意声明
  - `tests/test_m5_security.py`：Host/Origin/X-WB-Request/CSP、路径穿越、日志/脱敏、token 模式、密钥文件权限、禁外网守卫
  - `tests/test_m5_maintenance.py`：gc/export/CLI、comfyui 占位接口与假适配器/端到端、模型连通测试
  - `tests/test_m5_e2e_smoke.py`：离线全链路冒烟（建 v1 → 存 v2 → diff → fake 生成 4 张 → 回滚 → 上传 → mock 反推 → adopt）
  - `tests/test_fix_round1.py`：回归测试（exit 17 超时→uncertain 及若干安全/一致性加固）
- 测试不会调用真实 `imagegen.py`（测试配置中的脚本路径指向 `tests/fake_imagegen.py`）。

## 8. 边界与不做的事

- 本仓库只包含工作台代码本身；不包含部署脚本、不包含真实生图脚本与密钥。
- 不发起真实付费生成 / 真实 LLM / 真实反推调用（实现中存在真实调用路径，但只在有密钥/配置且触发时执行；测试不触发）。
- 产物只落 `$WB_HOME/outputs/`，由用户手动下载/另存；不自动写入其它目录。
- 不做训练/LoRA/ControlNet 画布/局部重绘编辑器/视频/语音/排版/发布/GPU 推理/自动拉起 ComfyUI/团队审批流。
- 已知取舍：`/api/docs`、`/api/redoc` 关闭（`GET /api/openapi.json` 可用）；`http_json` 按张 fan-out（单次请求体 `{{param.n}}` 恒为 1）；`raw_passthrough` 仅 `http_json` 且 schema 允许时生效，保留字段（model/prompt/positive/negative/input/messages/image/images）覆盖 → 422；`POST /cancel` 只取消 `queued` item，运行中的 item 跑完后按实际结果落终态；`not_before` 使用带微秒的 ISO-8601（`+08:00`）；上传同 sha256 去重保留首次 `purpose`；`paid_imagegen` 新建/编辑仅允许 `provider=auto`，种子 `seedream-readonly` 为停用只读说明项；`estimate` 同时给出 `unit_cost_cny`/`est_total_cny` 与别名 `est_cost`；模型配置 `backend_config` 返回时对非占位符的敏感头/疑似明文密钥打码。

## 9. 目录结构

```
.
  pyproject.toml / requirements.txt / run.sh / .gitignore / README.md
  workbench/
    __main__.py            # serve | migrate | gc | export
    config.py              # WB_HOME、Settings、SecretsStore、日志
    db.py                  # sqlite 连接、迁移、事务、种子
    migrations/001_init.sql
    paid.py                # imagegen/paid_guard 子进程封装（status/budget/report/estimate/probe/kill + 缓存）
    queue.py               # 单 worker 串行队列（fan-out/节流/回队/恢复/产物）
    services/              # prompts, versions, diffing, models, generations, chat, img2prompt, images, audit, llm_json, maintenance
    backends/              # base, paid_imagegen, http_json, comfyui(占位)
    llm/                   # base, anthropic_proxy, openai_compat
    api/                   # app(中间件/错误体/静态) + routes_*
    static/                # index.html + styles.css + app.js + js/{api,ui}.js + js/views/{prompts,img2prompt,models,history,settings}.js
  tests/                   # conftest(禁外网/夹具) + fake_imagegen.py + mock_http.py + 测试文件
```
