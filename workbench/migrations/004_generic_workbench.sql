-- 004_generic_workbench.sql — 通用工作台（项目/文件夹、会话与草稿/敲定版本、生成组、批注、评审请求、标记/定稿、服务商、使用流水）

-- ========== A. 项目 / 文件夹 ==========
CREATE TABLE projects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL CHECK(name = trim(name) AND length(name) BETWEEN 1 AND 50),
  created_by TEXT NOT NULL DEFAULT '主人',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  deleted_at TEXT,
  deleted_by TEXT
);
CREATE UNIQUE INDEX ux_projects_name_active ON projects(name) WHERE deleted_at IS NULL;

CREATE TABLE folders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
  name TEXT NOT NULL CHECK(name = trim(name) AND length(name) BETWEEN 1 AND 50),
  created_by TEXT NOT NULL DEFAULT '主人',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  deleted_at TEXT,
  deleted_by TEXT
);
CREATE UNIQUE INDEX ux_folders_project_name_active ON folders(project_id, name) WHERE deleted_at IS NULL;
CREATE INDEX idx_folders_project ON folders(project_id, id);

-- ========== B. 设置变更历史（当前值存 app_settings：wb_chat_assistant / wb_finalize_grants） ==========
CREATE TABLE setting_change_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  setting_key TEXT NOT NULL CHECK(setting_key IN ('chat_assistant','finalize_grants')),
  action TEXT NOT NULL CHECK(action IN ('set_assistant','grant_bot','revoke_bot','grant_all','revoke_all','set_mode_none')),
  subject TEXT NOT NULL DEFAULT '',
  detail_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(detail_json)),
  actor TEXT NOT NULL DEFAULT '主人',
  created_at TEXT NOT NULL
);
CREATE INDEX idx_setting_log_key ON setting_change_log(setting_key, id DESC);

-- ========== C. 文件夹会话、草稿、敲定版本 ==========
CREATE TABLE folder_finalized_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  folder_id INTEGER NOT NULL REFERENCES folders(id) ON DELETE RESTRICT,
  version_no INTEGER NOT NULL CHECK(version_no >= 1),
  positive TEXT NOT NULL,
  negative TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  source_draft_id INTEGER REFERENCES folder_drafts(id) ON DELETE SET NULL,
  finalized_by TEXT NOT NULL DEFAULT '主人',
  finalized_by_type TEXT NOT NULL DEFAULT 'owner' CHECK(finalized_by_type IN ('owner')),
  finalized_at TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(folder_id, version_no)
);
CREATE TRIGGER trg_ffv_immutable_u BEFORE UPDATE ON folder_finalized_versions
BEGIN SELECT RAISE(ABORT, 'folder_finalized_versions is immutable'); END;
CREATE TRIGGER trg_ffv_immutable_d BEFORE DELETE ON folder_finalized_versions
BEGIN SELECT RAISE(ABORT, 'folder_finalized_versions is immutable'); END;

CREATE TABLE folder_drafts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  folder_id INTEGER NOT NULL REFERENCES folders(id) ON DELETE RESTRICT,
  message_id INTEGER REFERENCES folder_messages(id) ON DELETE SET NULL,
  positive TEXT NOT NULL CHECK(length(trim(positive)) >= 1),
  negative TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  author TEXT NOT NULL,
  author_type TEXT NOT NULL DEFAULT 'bot' CHECK(author_type IN ('bot','owner')),
  editor_name TEXT,
  edited_at TEXT,
  cited_annotation_ids_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(cited_annotation_ids_json)),
  status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','finalized','discarded')),
  finalized_version_id INTEGER REFERENCES folder_finalized_versions(id) ON DELETE SET NULL,
  client_token TEXT UNIQUE,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX idx_folder_drafts_folder ON folder_drafts(folder_id, id DESC);

CREATE TABLE folder_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  folder_id INTEGER NOT NULL REFERENCES folders(id) ON DELETE RESTRICT,
  sender_type TEXT NOT NULL CHECK(sender_type IN ('owner','assistant','system')),
  sender_name TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'text' CHECK(kind IN ('text','review_request','system')),
  body TEXT NOT NULL DEFAULT '',
  reply_to_id INTEGER REFERENCES folder_messages(id) ON DELETE SET NULL,
  review_request_id INTEGER REFERENCES review_requests(id) ON DELETE SET NULL,
  meta_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(meta_json)),
  delivery_status TEXT NOT NULL DEFAULT 'not_applicable' CHECK(delivery_status IN ('pending','delivered','failed','not_applicable')),
  delivery_error_code TEXT,
  delivery_error_message TEXT,
  delivery_attempts INTEGER NOT NULL DEFAULT 0,
  delivered_at TEXT,
  client_token TEXT UNIQUE,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX idx_folder_messages_folder ON folder_messages(folder_id, id);

CREATE TABLE review_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  folder_id INTEGER NOT NULL REFERENCES folders(id) ON DELETE RESTRICT,
  message_id INTEGER NOT NULL UNIQUE REFERENCES folder_messages(id) ON DELETE RESTRICT,
  created_by TEXT NOT NULL DEFAULT '主人',
  image_count INTEGER NOT NULL CHECK(image_count >= 1),
  annotation_count INTEGER NOT NULL DEFAULT 0,
  payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
  created_at TEXT NOT NULL
);

CREATE TABLE review_request_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  review_request_id INTEGER NOT NULL REFERENCES review_requests(id) ON DELETE CASCADE,
  image_id INTEGER NOT NULL REFERENCES generation_items(id) ON DELETE RESTRICT,
  seq INTEGER NOT NULL CHECK(seq >= 1),
  overlay_rel_path TEXT NOT NULL,
  overlay_sha256 TEXT NOT NULL,
  overlay_mime TEXT NOT NULL DEFAULT 'image/png',
  overlay_bytes INTEGER NOT NULL CHECK(overlay_bytes > 0),
  overlay_width INTEGER,
  overlay_height INTEGER,
  payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
  created_at TEXT NOT NULL,
  UNIQUE(review_request_id, seq),
  UNIQUE(review_request_id, image_id)
);

-- ========== D. 批注 ==========
CREATE TABLE annotations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  image_id INTEGER NOT NULL REFERENCES generation_items(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL CHECK(seq >= 1),
  shape TEXT NOT NULL CHECK(shape IN ('rect','path')),
  geometry_json TEXT NOT NULL CHECK(json_valid(geometry_json)),
  text TEXT NOT NULL CHECK(length(trim(text)) BETWEEN 1 AND 500),
  author TEXT NOT NULL DEFAULT '主人',
  author_type TEXT NOT NULL DEFAULT 'owner' CHECK(author_type IN ('owner')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(image_id, seq)
);
CREATE INDEX idx_annotations_image ON annotations(image_id, seq);

-- ========== E. 服务商与模型扩展 ==========
CREATE TABLE provider_configs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  template TEXT NOT NULL CHECK(template IN ('volcengine','minimax','openai_compat')),
  name TEXT NOT NULL CHECK(name = trim(name) AND length(name) BETWEEN 1 AND 50),
  base_url TEXT NOT NULL,
  secret_name TEXT NOT NULL UNIQUE,
  secret_source TEXT NOT NULL DEFAULT 'file' CHECK(secret_source IN ('file','keychain')),
  fetch_mode TEXT NOT NULL CHECK(fetch_mode IN ('builtin_catalog','auto')),
  enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
  last_test_at TEXT,
  last_test_json TEXT,
  last_pull_at TEXT,
  last_pull_json TEXT,
  created_by TEXT NOT NULL DEFAULT '主人',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(template, name)
);

ALTER TABLE model_configs ADD COLUMN provider_config_id INTEGER REFERENCES provider_configs(id) ON DELETE SET NULL;
ALTER TABLE model_configs ADD COLUMN remote_model_id TEXT;
ALTER TABLE model_configs ADD COLUMN model_source TEXT NOT NULL DEFAULT 'manual' CHECK(model_source IN ('manual','pulled','builtin','placeholder'));
ALTER TABLE model_configs ADD COLUMN unit_price_cents INTEGER CHECK(unit_price_cents IS NULL OR unit_price_cents >= 0);
ALTER TABLE model_configs ADD COLUMN price_source TEXT CHECK(price_source IS NULL OR price_source IN ('provider_metadata','builtin_table'));
ALTER TABLE model_configs ADD COLUMN price_updated_at TEXT;
CREATE INDEX idx_models_provider ON model_configs(provider_config_id);
UPDATE model_configs SET model_source = 'placeholder' WHERE key IN ('auto-route','seedream-readonly');

-- ========== F. 生成组 + generations 重建（prompt_id/prompt_version_id 可空 + 新列） ==========
CREATE TABLE generation_groups (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  folder_id INTEGER NOT NULL REFERENCES folders(id) ON DELETE RESTRICT,
  seq_in_folder INTEGER NOT NULL CHECK(seq_in_folder >= 1),
  prompt_source TEXT NOT NULL CHECK(prompt_source IN ('finalized','bot_draft')),
  finalized_version_id INTEGER REFERENCES folder_finalized_versions(id) ON DELETE RESTRICT,
  finalized_version_no INTEGER,
  draft_id INTEGER REFERENCES folder_drafts(id) ON DELETE RESTRICT,
  prompt_positive_snapshot TEXT NOT NULL,
  prompt_negative_snapshot TEXT NOT NULL DEFAULT '',
  prompt_owner_finalized INTEGER NOT NULL DEFAULT 1 CHECK(prompt_owner_finalized IN (0,1)),
  origin_type TEXT NOT NULL DEFAULT 'first' CHECK(origin_type IN ('first','regenerate','based_on_image')),
  source_image_id INTEGER REFERENCES generation_items(id) ON DELETE SET NULL,
  source_generation_id INTEGER REFERENCES generations(id) ON DELETE SET NULL,
  reuse_recorded_params INTEGER NOT NULL DEFAULT 0 CHECK(reuse_recorded_params IN (0,1)),
  use_ref_image INTEGER NOT NULL DEFAULT 0 CHECK(use_ref_image IN (0,1)),
  initiator_type TEXT NOT NULL DEFAULT 'owner' CHECK(initiator_type IN ('owner','bot')),
  initiator_name TEXT NOT NULL DEFAULT '主人',
  client_token TEXT NOT NULL UNIQUE,
  request_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(request_json)),
  created_at TEXT NOT NULL,
  UNIQUE(folder_id, seq_in_folder)
);
CREATE INDEX idx_gen_groups_folder ON generation_groups(folder_id, seq_in_folder DESC);

CREATE TABLE generations_new (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  prompt_id INTEGER REFERENCES prompts(id) ON DELETE RESTRICT,
  prompt_version_id INTEGER REFERENCES prompt_versions(id) ON DELETE RESTRICT,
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
  retry_of_generation_id INTEGER REFERENCES generations_new(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
  -- 004 新增
  group_id INTEGER REFERENCES generation_groups(id) ON DELETE RESTRICT,
  folder_id INTEGER REFERENCES folders(id) ON DELETE RESTRICT,
  prompt_source TEXT NOT NULL DEFAULT 'library' CHECK(prompt_source IN ('library','finalized','bot_draft')),
  finalized_version_id INTEGER REFERENCES folder_finalized_versions(id) ON DELETE RESTRICT,
  finalized_version_no INTEGER,
  draft_id INTEGER REFERENCES folder_drafts(id) ON DELETE RESTRICT,
  origin_type TEXT NOT NULL DEFAULT 'first' CHECK(origin_type IN ('first','regenerate','based_on_image')),
  source_image_id INTEGER REFERENCES generation_items(id) ON DELETE SET NULL,
  source_generation_id INTEGER REFERENCES generations_new(id) ON DELETE SET NULL,
  reuse_recorded_params INTEGER NOT NULL DEFAULT 0 CHECK(reuse_recorded_params IN (0,1)),
  use_ref_image INTEGER NOT NULL DEFAULT 0 CHECK(use_ref_image IN (0,1)),
  initiator_type TEXT NOT NULL DEFAULT 'owner' CHECK(initiator_type IN ('owner','bot')),
  initiator_name TEXT NOT NULL DEFAULT '主人',
  api_params_json TEXT,
  unit_price_cents INTEGER CHECK(unit_price_cents IS NULL OR unit_price_cents >= 0),
  price_source TEXT,
  est_amount_cents INTEGER,
  amount_cents INTEGER
);

INSERT INTO generations_new
  (id, prompt_id, prompt_version_id, model_config_id, model_key, model_snapshot_json,
   prompt_positive_snapshot, prompt_negative_snapshot, params_json, ref_upload_ids_json,
   mode, requested_n, task_key, status, est_cost_cny, total_cost_cny, error_code, error_message,
   client_token, retry_of_generation_id, created_at, started_at, finished_at)
SELECT id, prompt_id, prompt_version_id, model_config_id, model_key, model_snapshot_json,
       prompt_positive_snapshot, prompt_negative_snapshot, params_json, ref_upload_ids_json,
       mode, requested_n, task_key, status, est_cost_cny, total_cost_cny, error_code, error_message,
       client_token, retry_of_generation_id, created_at, started_at, finished_at
FROM generations;

DROP TABLE generations;
ALTER TABLE generations_new RENAME TO generations;
CREATE INDEX idx_gen_prompt ON generations(prompt_id, created_at DESC);
CREATE INDEX idx_gen_version ON generations(prompt_version_id);
CREATE INDEX idx_gen_status ON generations(status);
CREATE INDEX idx_gen_group ON generations(group_id, id);
CREATE INDEX idx_gen_folder ON generations(folder_id, created_at DESC);

ALTER TABLE generation_items ADD COLUMN is_good INTEGER NOT NULL DEFAULT 0 CHECK(is_good IN (0,1));
ALTER TABLE generation_items ADD COLUMN good_note TEXT NOT NULL DEFAULT '' CHECK(length(good_note) <= 200);
ALTER TABLE generation_items ADD COLUMN good_marked_by TEXT;
ALTER TABLE generation_items ADD COLUMN good_marked_at TEXT;
ALTER TABLE generation_items ADD COLUMN review_state TEXT NOT NULL DEFAULT 'none' CHECK(review_state IN ('none','pending_owner','seen','returned'));
ALTER TABLE generation_items ADD COLUMN review_note TEXT NOT NULL DEFAULT '' CHECK(length(review_note) <= 200);
ALTER TABLE generation_items ADD COLUMN review_return_note TEXT NOT NULL DEFAULT '' CHECK(length(review_return_note) <= 200);
ALTER TABLE generation_items ADD COLUMN review_requested_by TEXT;
ALTER TABLE generation_items ADD COLUMN review_requested_at TEXT;
ALTER TABLE generation_items ADD COLUMN review_decided_by TEXT;
ALTER TABLE generation_items ADD COLUMN review_decided_at TEXT;
ALTER TABLE generation_items ADD COLUMN finalized_at TEXT;
ALTER TABLE generation_items ADD COLUMN finalized_by TEXT;
ALTER TABLE generation_items ADD COLUMN finalized_by_type TEXT CHECK(finalized_by_type IS NULL OR finalized_by_type IN ('owner','bot'));
ALTER TABLE generation_items ADD COLUMN annotation_seq_counter INTEGER NOT NULL DEFAULT 0;
CREATE INDEX idx_genitem_review ON generation_items(review_state) WHERE review_state <> 'none';
CREATE INDEX idx_genitem_finalized ON generation_items(finalized_at) WHERE finalized_at IS NOT NULL;
CREATE INDEX idx_genitem_good ON generation_items(is_good) WHERE is_good = 1;

CREATE TABLE folder_generation_defaults (
  folder_id INTEGER PRIMARY KEY REFERENCES folders(id) ON DELETE CASCADE,
  items_json TEXT NOT NULL CHECK(json_valid(items_json)),
  updated_at TEXT NOT NULL
);

-- ========== G. 使用流水（追加写 + 仅状态列可变） ==========
CREATE TABLE usage_ledger (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  generation_id INTEGER NOT NULL UNIQUE REFERENCES generations(id) ON DELETE RESTRICT,
  group_id INTEGER REFERENCES generation_groups(id) ON DELETE RESTRICT,
  folder_id INTEGER REFERENCES folders(id) ON DELETE RESTRICT,
  project_id INTEGER REFERENCES projects(id) ON DELETE RESTRICT,
  project_name_snapshot TEXT NOT NULL DEFAULT '',
  folder_name_snapshot TEXT NOT NULL DEFAULT '',
  ledger_date TEXT NOT NULL CHECK(length(ledger_date) = 10),
  prompt_source TEXT NOT NULL DEFAULT 'library' CHECK(prompt_source IN ('library','finalized','bot_draft')),
  prompt_version_key TEXT NOT NULL DEFAULT '',
  prompt_version_label TEXT NOT NULL DEFAULT '',
  prompt_version_no INTEGER,
  model_key TEXT NOT NULL,
  model_display_snapshot TEXT NOT NULL,
  provider_snapshot TEXT,
  initiator_type TEXT NOT NULL DEFAULT 'owner' CHECK(initiator_type IN ('owner','bot')),
  initiator_name TEXT NOT NULL DEFAULT '主人',
  origin_type TEXT NOT NULL DEFAULT 'first' CHECK(origin_type IN ('first','regenerate','based_on_image')),
  source_image_id INTEGER,
  requested_n INTEGER NOT NULL CHECK(requested_n >= 1),
  succeeded_n INTEGER NOT NULL DEFAULT 0 CHECK(succeeded_n >= 0),
  uncertain_n INTEGER NOT NULL DEFAULT 0 CHECK(uncertain_n >= 0),
  unit_price_cents INTEGER CHECK(unit_price_cents IS NULL OR unit_price_cents >= 0),
  amount_cents INTEGER CHECK(amount_cents IS NULL OR amount_cents >= 0),
  uncertain_mark INTEGER NOT NULL DEFAULT 0 CHECK(uncertain_mark IN (0,1)),
  status TEXT NOT NULL CHECK(status IN ('queued','running','succeeded','partial','failed','uncertain','canceled')),
  finished_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  reconcile_error TEXT
);
CREATE INDEX idx_ledger_date ON usage_ledger(ledger_date);
CREATE INDEX idx_ledger_folder ON usage_ledger(folder_id, id DESC);
CREATE INDEX idx_ledger_model ON usage_ledger(model_key);
CREATE INDEX idx_ledger_initiator ON usage_ledger(initiator_name);
CREATE INDEX idx_ledger_created ON usage_ledger(created_at DESC, id DESC);

CREATE TRIGGER trg_ledger_no_delete BEFORE DELETE ON usage_ledger
BEGIN SELECT RAISE(ABORT, 'usage_ledger is append-only'); END;

CREATE TRIGGER trg_ledger_immutable_cols BEFORE UPDATE ON usage_ledger
WHEN NEW.id IS NOT OLD.id
  OR NEW.generation_id IS NOT OLD.generation_id
  OR NEW.group_id IS NOT OLD.group_id
  OR NEW.folder_id IS NOT OLD.folder_id
  OR NEW.project_id IS NOT OLD.project_id
  OR NEW.project_name_snapshot IS NOT OLD.project_name_snapshot
  OR NEW.folder_name_snapshot IS NOT OLD.folder_name_snapshot
  OR NEW.ledger_date IS NOT OLD.ledger_date
  OR NEW.prompt_source IS NOT OLD.prompt_source
  OR NEW.prompt_version_key IS NOT OLD.prompt_version_key
  OR NEW.prompt_version_label IS NOT OLD.prompt_version_label
  OR NEW.prompt_version_no IS NOT OLD.prompt_version_no
  OR NEW.model_key IS NOT OLD.model_key
  OR NEW.model_display_snapshot IS NOT OLD.model_display_snapshot
  OR NEW.provider_snapshot IS NOT OLD.provider_snapshot
  OR NEW.initiator_type IS NOT OLD.initiator_type
  OR NEW.initiator_name IS NOT OLD.initiator_name
  OR NEW.origin_type IS NOT OLD.origin_type
  OR NEW.source_image_id IS NOT OLD.source_image_id
  OR NEW.requested_n IS NOT OLD.requested_n
  OR NEW.unit_price_cents IS NOT OLD.unit_price_cents
  OR NEW.created_at IS NOT OLD.created_at
BEGIN SELECT RAISE(ABORT, 'usage_ledger immutable columns'); END;

-- 旧批次回填（旧库已有 generations 行时）：folder/group 为空 → 使用历史里显示「未归类」；金额由旧 total_cost_cny 换算为分
INSERT INTO usage_ledger
  (generation_id, group_id, folder_id, project_id, project_name_snapshot, folder_name_snapshot,
   ledger_date, prompt_source, prompt_version_key, prompt_version_label, prompt_version_no,
   model_key, model_display_snapshot, provider_snapshot, initiator_type, initiator_name,
   origin_type, source_image_id, requested_n, succeeded_n, uncertain_n,
   unit_price_cents, amount_cents, uncertain_mark, status, finished_at, created_at, updated_at)
SELECT g.id, NULL, NULL, NULL, '', '', substr(g.created_at, 1, 10),
       'library', CASE WHEN pv.version_no IS NOT NULL THEN 'v' || CAST(pv.version_no AS TEXT) ELSE '' END,
       CASE WHEN pv.version_no IS NOT NULL THEN 'v' || CAST(pv.version_no AS TEXT) ELSE '提示词库' END,
       pv.version_no, g.model_key,
       COALESCE(json_extract(g.model_snapshot_json, '$.display_name'), g.model_key),
       json_extract(g.model_snapshot_json, '$.provider'),
       'owner', '主人', 'first', NULL, g.requested_n,
       (SELECT COUNT(*) FROM generation_items i WHERE i.generation_id = g.id AND i.status = 'succeeded'),
       (SELECT COUNT(*) FROM generation_items i WHERE i.generation_id = g.id AND i.status = 'uncertain'),
       NULL,
       CAST(ROUND(COALESCE(g.total_cost_cny, 0) * 100) AS INTEGER),
       0,
       CASE WHEN g.status IN ('queued','running','succeeded','partial','canceled') THEN g.status
            WHEN (SELECT COUNT(*) FROM generation_items i WHERE i.generation_id = g.id AND i.status = 'uncertain') > 0 THEN 'uncertain'
            ELSE 'failed' END,
       g.finished_at, g.created_at, g.created_at
FROM generations g LEFT JOIN prompt_versions pv ON pv.id = g.prompt_version_id;

-- ========== H. 旧额度配置清理（AC-89：不再有任何额度设置） ==========
DELETE FROM app_settings WHERE key = 'quota';
