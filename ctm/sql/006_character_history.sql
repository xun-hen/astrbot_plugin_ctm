-- CTM v0.9.0 迁移 006：角色状态历史（用于 24h 曲线）。
--
-- 每个 persona 每分钟最多采样一次；只保留最近 7 天，避免库无限增长。
-- 只增表；旧库自动升级。

CREATE TABLE IF NOT EXISTS character_history (
  persona_key TEXT NOT NULL,
  at REAL NOT NULL,
  energy REAL NOT NULL,
  mood REAL NOT NULL,
  PRIMARY KEY (persona_key, at)
);
CREATE INDEX IF NOT EXISTS idx_character_history_persona
  ON character_history(persona_key, at DESC);
