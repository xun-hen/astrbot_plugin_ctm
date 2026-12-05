-- CTM v0.9.0 迁移 003：角色状态层（ROADMAP §5）。
--
-- 只增表、不改旧表；主键是 persona_key（= persona_id or 'default'），
-- 一个角色一套状态，换会话语气一致（D2）。
-- `reasons_json` 只保留最近 3 条演进原因（可解释），`extra_json` 预留扩展维度，
-- 以后加维度不用改 schema（D3）。

CREATE TABLE IF NOT EXISTS character_state (
  persona_key TEXT PRIMARY KEY,
  energy REAL NOT NULL,
  mood REAL NOT NULL,
  updated_at REAL NOT NULL,
  reasons_json TEXT NOT NULL DEFAULT '[]',
  extra_json TEXT NOT NULL DEFAULT '{}'
);
