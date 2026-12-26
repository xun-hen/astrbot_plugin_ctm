-- CTM v0.9.0 迁移 007：人格状态变更日志（L/M 可审查、可回滚）。
-- 状态本体存 plugin_meta（persona_state:{persona_key}），这里只追加变更记录。

CREATE TABLE IF NOT EXISTS persona_changes (
  change_id TEXT PRIMARY KEY,
  persona_key TEXT NOT NULL,
  timestamp REAL NOT NULL,
  layer TEXT NOT NULL,
  field TEXT NOT NULL,
  old_value TEXT,
  new_value TEXT,
  evidence_ids TEXT,
  source_diversity TEXT,
  turn_source TEXT,
  reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_persona_changes_key_time
  ON persona_changes(persona_key, timestamp DESC);
