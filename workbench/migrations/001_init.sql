-- 001_init.sql — 提示词工作台初始表结构

-- 1) 提示词条目
CREATE TABLE prompts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL CHECK(length(trim(title)) BETWEEN 1 AND 200),
  description TEXT NOT NULL DEFAULT '',
  tags_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(tags_json)),
  head_version_id INTEGER,
  archived_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX idx_prompts_updated ON prompts(updated_at DESC) WHERE archived_at IS NULL;

-- 2) 不可变版本
CREATE TABLE prompt_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  prompt_id INTEGER NOT NULL REFERENCES prompts(id) ON DELETE CASCADE,
  version_no INTEGER NOT NULL CHECK(version_no >= 1),
  parent_version_id INTEGER REFERENCES prompt_versions(id) ON DELETE RESTRICT,
  positive TEXT NOT NULL DEFAULT '',
  negative TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL CHECK(source IN ('manual','chat_rewrite','img2prompt','rollback_copy','import')),
  source_ref_id TEXT,
  content_hash TEXT NOT NULL,
  created_by TEXT NOT NULL DEFAULT 'owner',
  created_at TEXT NOT NULL,
  UNIQUE(prompt_id, version_no)
);
CREATE INDEX idx_pv_prompt_parent ON prompt_versions(prompt_id, parent_version_id);
CREATE INDEX idx_pv_hash ON prompt_versions(prompt_id, content_hash);
CREATE TRIGGER trg_pv_immutable_u BEFORE UPDATE ON prompt_versions
BEGIN SELECT RAISE(ABORT, 'prompt_versions is immutable'); END;
CREATE TRIGGER trg_pv_immutable_d BEFORE DELETE ON prompt_versions
BEGIN SELECT RAISE(ABORT, 'prompt_versions is immutable'); END;

-- 3) 对话线程 / 消息
CREATE TABLE chat_threads (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  prompt_id INTEGER NOT NULL REFERENCES prompts(id) ON DELETE CASCADE,
  title TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX idx_threads_prompt ON chat_threads(prompt_id, updated_at DESC);

CREATE TABLE chat_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  thread_id INTEGER NOT NULL REFERENCES chat_threads(id) ON DELETE CASCADE,
  role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
  content TEXT NOT NULL,
  base_version_id INTEGER REFERENCES prompt_versions(id) ON DELETE SET NULL,
  suggested_positive TEXT,
  suggested_negative TEXT,
  suggested_note TEXT,
  llm_provider TEXT,
  llm_model TEXT,
  tokens_in INTEGER,
  tokens_out INTEGER,
  cost_cny REAL NOT NULL DEFAULT 0,
  error TEXT,
  adopted_version_id INTEGER REFERENCES prompt_versions(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX idx_messages_thread ON chat_messages(thread_id, id);

-- 4) 上传文件（去重）
CREATE TABLE uploads (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sha256 TEXT NOT NULL UNIQUE,
  rel_path TEXT NOT NULL,
  mime TEXT NOT NULL CHECK(mime IN ('image/png','image/jpeg','image/webp')),
  bytes INTEGER NOT NULL CHECK(bytes > 0),
  width INTEGER,
  height INTEGER,
  purpose TEXT NOT NULL CHECK(purpose IN ('img2prompt','edit_ref')),
  last_used_at TEXT NOT NULL,
  created_at TEXT NOT NULL
);

-- 5) 反推运行
CREATE TABLE img2prompt_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  upload_id INTEGER NOT NULL REFERENCES uploads(id) ON DELETE RESTRICT,
  style TEXT NOT NULL CHECK(style IN ('zh_natural','en_natural','en_tags')),
  extra_instruction TEXT NOT NULL DEFAULT '',
  vlm_key TEXT NOT NULL,
  vlm_model TEXT,
  status TEXT NOT NULL CHECK(status IN ('queued','running','succeeded','failed')),
  raw_output TEXT,
  description TEXT,
  parsed_positive TEXT,
  parsed_negative TEXT,
  parsed_tags_json TEXT,
  error TEXT,
  cost_cny REAL NOT NULL DEFAULT 0,
  created_prompt_id INTEGER REFERENCES prompts(id) ON DELETE SET NULL,
  created_version_id INTEGER REFERENCES prompt_versions(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL,
  finished_at TEXT
);
CREATE INDEX idx_i2p_created ON img2prompt_runs(created_at DESC);

-- 6) 模型配置
CREATE TABLE model_configs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT NOT NULL UNIQUE CHECK(key GLOB '[a-z0-9][a-z0-9_-]*'),
  display_name TEXT NOT NULL,
  backend_kind TEXT NOT NULL CHECK(backend_kind IN ('paid_imagegen','http_json','comfyui')),
  enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
  is_default INTEGER NOT NULL DEFAULT 0 CHECK(is_default IN (0,1)),
  provider TEXT,
  model_name TEXT,
  capabilities_json TEXT NOT NULL,
  params_schema_json TEXT NOT NULL,
  default_params_json TEXT NOT NULL,
  backend_config_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX ux_models_default ON model_configs(is_default) WHERE is_default = 1;

-- 7) 生成批次 / 单张
CREATE TABLE generations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  prompt_id INTEGER NOT NULL REFERENCES prompts(id) ON DELETE RESTRICT,
  prompt_version_id INTEGER NOT NULL REFERENCES prompt_versions(id) ON DELETE RESTRICT,
  model_config_id INTEGER NOT NULL REFERENCES model_configs(id) ON DELETE RESTRICT,
  model_key TEXT NOT NULL,
  model_snapshot_json TEXT NOT NULL,
  prompt_positive_snapshot TEXT NOT NULL,
  prompt_negative_snapshot TEXT NOT NULL DEFAULT '',
  params_json TEXT NOT NULL,
  ref_upload_ids_json TEXT NOT NULL DEFAULT '[]',
  mode TEXT NOT NULL DEFAULT 't2i' CHECK(mode IN ('t2i','edit')),
  requested_n INTEGER NOT NULL CHECK(requested_n BETWEEN 1 AND 10),
  task_key TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('queued','running','succeeded','partial','failed','canceled','blocked')),
  est_cost_cny REAL,
  total_cost_cny REAL NOT NULL DEFAULT 0,
  error_code TEXT, error_message TEXT,
  client_token TEXT UNIQUE,
  retry_of_generation_id INTEGER REFERENCES generations(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT
);
CREATE INDEX idx_gen_prompt ON generations(prompt_id, created_at DESC);
CREATE INDEX idx_gen_version ON generations(prompt_version_id);
CREATE INDEX idx_gen_status ON generations(status);

CREATE TABLE generation_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  generation_id INTEGER NOT NULL REFERENCES generations(id) ON DELETE CASCADE,
  idx INTEGER NOT NULL CHECK(idx BETWEEN 1 AND 10),
  status TEXT NOT NULL CHECK(status IN ('queued','running','succeeded','failed','uncertain','canceled')),
  not_before TEXT,
  spawn_count INTEGER NOT NULL DEFAULT 0,
  provider TEXT, model TEXT,
  call_id TEXT UNIQUE,
  route_fallback INTEGER NOT NULL DEFAULT 0,
  cached INTEGER NOT NULL DEFAULT 0,
  size TEXT, cost_cny REAL NOT NULL DEFAULT 0,
  output_rel_path TEXT,
  sha256 TEXT, bytes INTEGER, width INTEGER, height INTEGER, mime TEXT,
  error_code TEXT, error_message TEXT,
  started_at TEXT, finished_at TEXT,
  UNIQUE(generation_id, idx)
);
CREATE INDEX idx_genitem_status ON generation_items(status, not_before);
CREATE INDEX idx_genitem_call ON generation_items(call_id);

-- 8) 审计流水（追加写）
CREATE TABLE audit_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
  action TEXT NOT NULL,
  detail_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX idx_audit_entity ON audit_events(entity_type, entity_id, ts);

-- 9) 设置（键值）
CREATE TABLE app_settings (key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at TEXT NOT NULL);
