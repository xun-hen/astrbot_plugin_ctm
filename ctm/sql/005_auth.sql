-- CTM v0.9.0 迁移 005：本地账户与会话（登录页服务端实现）。
--
-- 单实例单账户：id 固定为 1，避免同一个记忆库被多个所有者共用。
-- 密码只存 PBKDF2-HMAC-SHA256（带随机盐）；会话只存 token 的 SHA-256。
-- 数据只增表、不改旧表；旧库启动自动升级。

CREATE TABLE IF NOT EXISTS local_accounts (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  username TEXT NOT NULL,
  password_hash TEXT NOT NULL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS auth_sessions (
  token_hash TEXT PRIMARY KEY,
  username TEXT NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_expires
  ON auth_sessions(expires_at);
