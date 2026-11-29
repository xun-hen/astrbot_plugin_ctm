-- CTM v0.6.1 迁移：插件级元数据表。
--
-- 用途：跨重载持久化少量全局状态（如 turn_logs 最近一次清理时间）。
-- 之前这类状态放在进程内存里，插件 reload 后归零（归档清理计数器就是踩了这个坑）。

CREATE TABLE IF NOT EXISTS plugin_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at REAL NOT NULL
);
