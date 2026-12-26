"""本地账户与会话（登录页的服务端实现）。

设计目标：

* **真正可用**：账户与会话落在插件 SQLite（`local_accounts` / `auth_sessions`），
  换浏览器、换手机都能用同一个用户名/密码登录。
* **不绑定邮箱**：只有用户名 + 密码；密码用 PBKDF2-HMAC-SHA256 + 随机盐存储，
  校验用 `hmac.compare_digest`，不落明文。
* **单实例单账户**：这是自托管插件，一个插件实例只允许一个所有者账户（`id=1`）；
  注册过一次后只能登录，避免多人抢同一个记忆库。
* **会话可撤销**：Cookie 里是随机 token，库里只存它的 SHA-256；登出即删，
  过期（30 天）自动清理。
* **防爆破**：同一用户名连续失败 8 次 → 锁 15 分钟（进程内计数，重启归零）。
"""

from __future__ import annotations

import base64
import binascii
import functools
import threading
import hashlib
import hmac
import re
import secrets
import time
from collections import defaultdict, deque
from typing import Any, Callable

PBKDF2_ITERATIONS = 200_000
SESSION_TTL_SECONDS = 30 * 86400
MAX_FAILURES = 8
FAILURE_WINDOW_SECONDS = 15 * 60
#: 与前端保持一致的用户名字符集：中英文、数字、下划线、点、短横线，2–20 位。
USERNAME_RE = re.compile(r"^[\w\u4e00-\u9fa5.-]{2,20}$")
PASSWORD_MIN = 6
PASSWORD_MAX = 64


class AuthError(Exception):
    """带稳定 code 的认证错误，供 API 映射 HTTP 状态码。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)


def hash_password(password: str, *, iterations: int = PBKDF2_ITERATIONS) -> str:
    """生成 `pbkdf2_sha256$<iter>$<salt_b64>$<hash_b64>`。"""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations
    )
    return f"pbkdf2_sha256${iterations}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    """常数时间校验密码；格式损坏一律返回 False。"""
    try:
        scheme, iterations_text, salt_text, hash_text = str(stored).split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iterations_text)
        salt = _unb64(salt_text)
        expected = _unb64(hash_text)
    except (ValueError, TypeError, binascii.Error):
        return False
    if iterations <= 0 or iterations > 2_000_000:
        return False
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations
    )
    return hmac.compare_digest(digest, expected)


def token_hash(token: str) -> str:
    """会话 token 只以哈希形式落库。"""
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def validate_username(username: str) -> str:
    """校验并返回去空白后的用户名；非法抛 AuthError。"""
    value = str(username or "").strip()
    if not value:
        raise AuthError("invalid_username", "请输入用户名。")
    if not USERNAME_RE.match(value):
        raise AuthError(
            "invalid_username",
            "用户名需为 2–20 位中英文、数字、下划线、点或短横线，且不能含空格。",
        )
    return value


def validate_password(password: str) -> str:
    """校验密码长度；非法抛 AuthError。"""
    value = str(password or "")
    if len(value) < PASSWORD_MIN:
        raise AuthError("invalid_password", f"密码至少 {PASSWORD_MIN} 位。")
    if len(value) > PASSWORD_MAX:
        raise AuthError("invalid_password", f"密码最多 {PASSWORD_MAX} 位。")
    return value


def _serialized(fn):
    """R5：把 AuthService 公开方法串行化，便于在 asyncio.to_thread 中调用。"""

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)

    return wrapper


class AuthService:
    """账户与会话的唯一入口。"""

    def __init__(
        self, store: Any, *, clock: Callable[[], float] = time.time
    ) -> None:
        """初始化。

        Args:
            store: `ctm.store.Store`（提供账户/会话表读写）。
            clock: 时钟；测试注入假时钟。
        """
        self._store = store
        self._clock = clock
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ 查询
    @_serialized
    def status(self, token: str | None) -> dict[str, Any]:
        """返回 `{registered, authenticated, username}`；顺带清理过期会话。"""
        now = float(self._clock())
        account = self._account()
        username = ""
        authenticated = False
        if token:
            row = self._session(token, now)
            if row is not None:
                authenticated = True
                username = str(row.get("username") or "")
        return {
            "registered": account is not None,
            "authenticated": authenticated,
            "username": username if authenticated else (
                str(account.get("username") or "") if account else ""
            ),
        }

    # ------------------------------------------------------------------ 注册
    @_serialized
    def register(
        self, username: str, password: str
    ) -> tuple[str, dict[str, Any]]:
        """创建唯一账户并直接建立会话；已存在账户时抛 `already_registered`。"""
        if self._account() is not None:
            raise AuthError("already_registered", "这台设备已经创建过账户，请直接登录。")
        name = validate_username(username)
        secret = validate_password(password)
        now = float(self._clock())
        inserted = self._store.create_local_account(
            username=name,
            password_hash=hash_password(secret),
            now=now,
        )
        if not inserted:
            raise AuthError("already_registered", "这台设备已经创建过账户，请直接登录。")
        token = self._new_session(name, now)
        return token, {"username": name, "created_at": now}

    # ------------------------------------------------------------------ 登录
    @_serialized
    def login(
        self, username: str, password: str, *, client_key: str = ""
    ) -> tuple[str, dict[str, Any]]:
        """校验用户名/密码并建立会话；失败抛 `invalid_credentials`。"""
        name = str(username or "").strip()
        now = float(self._clock())
        self._check_rate_limit(name, now)
        account = self._account()
        ok = False
        if account is not None:
            same_name = name.casefold() == str(account.get("username") or "").casefold()
            if same_name and verify_password(str(password or ""), str(account["password_hash"])):
                ok = True
        if not ok:
            self._record_failure(name, now)
            raise AuthError("invalid_credentials", "用户名或密码不正确。")
        self._failures.pop(name, None)
        token = self._new_session(str(account["username"]), now)
        return token, {"username": str(account["username"]), "created_at": now}

    # ------------------------------------------------------------------ 登出
    @_serialized
    def logout(self, token: str | None) -> None:
        """删除会话（幂等）。"""
        if not token:
            return
        try:
            self._store.delete_auth_session(token_hash(token))
        except Exception:  # noqa: BLE001 - 登出失败不阻塞页面
            pass

    # ------------------------------------------------------------------ 内部
    def _account(self) -> dict[str, Any] | None:
        try:
            return self._store.get_local_account()
        except Exception:  # noqa: BLE001 - 库故障按未注册处理
            return None

    def _session(self, token: str, now: float) -> dict[str, Any] | None:
        try:
            row = self._store.get_auth_session(token_hash(token))
        except Exception:  # noqa: BLE001
            return None
        if row is None:
            return None
        if float(row.get("expires_at") or 0.0) <= now:
            self._store.delete_auth_session(str(row.get("token_hash") or ""))
            return None
        return row

    def _new_session(self, username: str, now: float) -> str:
        token = secrets.token_urlsafe(32)
        expires_at = now + SESSION_TTL_SECONDS
        try:
            self._store.create_auth_session(
                token_hash=token_hash(token),
                username=username,
                now=now,
                expires_at=expires_at,
            )
            self._store.delete_expired_auth_sessions(now)
        except Exception as exc:  # noqa: BLE001
            raise AuthError("store_error", f"会话创建失败：{exc}") from exc
        return token

    def _check_rate_limit(self, name: str, now: float) -> None:
        failures = self._failures.get(name)
        if not failures:
            return
        while failures and now - failures[0] > FAILURE_WINDOW_SECONDS:
            failures.popleft()
        if len(failures) >= MAX_FAILURES:
            raise AuthError(
                "too_many_attempts",
                "尝试次数过多，请 15 分钟后再试。",
            )

    def _record_failure(self, name: str, now: float) -> None:
        failures = self._failures[name]
        while failures and now - failures[0] > FAILURE_WINDOW_SECONDS:
            failures.popleft()
        failures.append(now)
