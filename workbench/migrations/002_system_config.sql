-- 002_system_config.sql — 系统配置：模型种类扩展、能力指派表、连通测试记录
-- 说明：不在此新增任何密钥值列（密钥存取由可替换的 SecretBackend 负责，元数据与模型配置分离）。

CREATE TABLE model_configs_new (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT NOT NULL UNIQUE CHECK(key GLOB '[a-z0-9][a-z0-9_-]*'),
  display_name TEXT NOT NULL,
  backend_kind TEXT NOT NULL CHECK(backend_kind IN ('paid_imagegen','http_json','comfyui','openai_compat','anthropic_proxy')),
  enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
  is_default INTEGER NOT NULL DEFAULT 0 CHECK(is_default IN (0,1)),
  provider TEXT,
  model_name TEXT,
  capabilities_json TEXT NOT NULL,
  params_schema_json TEXT NOT NULL,
  default_params_json TEXT NOT NULL,
  backend_config_json TEXT NOT NULL,
  last_test_at TEXT,
  last_test_json TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

INSERT INTO model_configs_new
  (id, key, display_name, backend_kind, enabled, is_default, provider, model_name,
   capabilities_json, params_schema_json, default_params_json, backend_config_json,
   created_at, updated_at)
SELECT id, key, display_name, backend_kind, enabled, is_default, provider, model_name,
       capabilities_json, params_schema_json, default_params_json, backend_config_json,
       created_at, updated_at
FROM model_configs;

DROP TABLE model_configs;
ALTER TABLE model_configs_new RENAME TO model_configs;
CREATE UNIQUE INDEX ux_models_default ON model_configs(is_default) WHERE is_default = 1;

-- 能力指派：每种能力选一个已启用且具备该能力的模型（未指派时回退到默认模型）
CREATE TABLE capability_models (
  capability TEXT PRIMARY KEY CHECK(capability IN ('t2i','edit','chat_rewrite','img2prompt')),
  model_key TEXT NOT NULL REFERENCES model_configs(key) ON DELETE CASCADE,
  updated_at TEXT NOT NULL
);
