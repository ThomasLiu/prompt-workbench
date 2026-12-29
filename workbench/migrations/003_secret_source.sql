-- 003_secret_source.sql — 模型配置表只存密钥引用名与来源（不存任何密钥值）
-- 既有库平滑升级：新增 secret_name / secret_source 两列并按既有 backend_kind/backend_config 回填。

ALTER TABLE model_configs ADD COLUMN secret_name TEXT;
ALTER TABLE model_configs ADD COLUMN secret_source TEXT NOT NULL DEFAULT 'file'
  CHECK(secret_source IN ('file','keychain','external'));

-- 可选付费后端凭据由外部脚本自行管理（不属工作台密钥）
UPDATE model_configs SET secret_source = 'external' WHERE backend_kind = 'paid_imagegen';

-- 文本模型：显式 secret_name 优先，否则派生 MODEL_<KEY>_API_KEY
UPDATE model_configs
SET secret_name = COALESCE(
  NULLIF(CASE WHEN json_valid(backend_config_json) THEN json_extract(backend_config_json, '$.secret_name') END, ''),
  'MODEL_' || replace(upper(key), '-', '_') || '_API_KEY'
)
WHERE backend_kind IN ('openai_compat', 'anthropic_proxy');

-- http_json / comfyui：显式 secret_name（模板占位符名由 db.migrate 的 Python 回填补齐）
UPDATE model_configs
SET secret_name = NULLIF(CASE WHEN json_valid(backend_config_json) THEN json_extract(backend_config_json, '$.secret_name') END, '')
WHERE backend_kind IN ('http_json', 'comfyui');

UPDATE model_configs SET secret_name = NULL WHERE backend_kind = 'paid_imagegen';
