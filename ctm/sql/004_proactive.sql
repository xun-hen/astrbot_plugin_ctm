-- CTM v0.9.0 迁移 004：主动行为钩子（ROADMAP §6）。
--
-- 意图先落库再投递：既是审计记录，也是「同意图只发一次」与 reload 不重发的依据。
-- `dedupe_key` 唯一：同一 (session, kind, 内容提示) 的意图只会存在一行，
-- 失败后标 skipped 也不会被重新生成（状态机在应用层维护）。
-- 30 天保留由 `Store.purge_proactive_intents()` 在启动与每轮扫描时清理。

CREATE TABLE IF NOT EXISTS proactive_intents (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  persona_key TEXT NOT NULL DEFAULT 'default',
  kind TEXT NOT NULL,
  content_hint TEXT NOT NULL DEFAULT '',
  due_at REAL NOT NULL DEFAULT 0,
  confidence REAL NOT NULL DEFAULT 0,
  reason TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending',
  dedupe_key TEXT NOT NULL UNIQUE,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  sent_at REAL
);

CREATE INDEX IF NOT EXISTS idx_proactive_session_created
  ON proactive_intents(session_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_proactive_status
  ON proactive_intents(status, created_at DESC);
