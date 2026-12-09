"""登录页服务端账户单测：哈希、注册/登录、会话、过期、防爆破、单账户约束。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.ctm.auth import (  # noqa: E402
    MAX_FAILURES,
    SESSION_TTL_SECONDS,
    AuthError,
    AuthService,
    hash_password,
    verify_password,
)
from astrbot_plugin_ctm.ctm.store import Store  # noqa: E402

NOW = 1_800_000_000.0


class Clock:
    def __init__(self, value: float = NOW) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


class HashTest(unittest.TestCase):
    def test_hash_verify_roundtrip(self) -> None:
        stored = hash_password("memory123")
        self.assertTrue(stored.startswith("pbkdf2_sha256$"))
        self.assertTrue(verify_password("memory123", stored))
        self.assertFalse(verify_password("memory124", stored))

    def test_malformed_hash_rejected(self) -> None:
        for bad in ("", "plain", "pbkdf2_sha256$0$x$y", "sha1$1$a$b", "pbkdf2_sha256$1$!!!$???"):
            self.assertFalse(verify_password("anything", bad))

    def test_salt_is_random(self) -> None:
        self.assertNotEqual(hash_password("same"), hash_password("same"))


class AuthServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.store = Store(Path(self._tmp.name) / "ctm.db")
        self.store.init()
        self.clock = Clock()
        self.auth = AuthService(self.store, clock=self.clock)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_register_login_logout(self) -> None:
        token, account = self.auth.register("小满", "memory123")
        self.assertEqual(account["username"], "小满")
        self.assertTrue(self.auth.status(token)["authenticated"])
        self.assertTrue(self.auth.status(token)["registered"])

        # 用户名大小写不敏感（中文无影响，这里用英文验证）
        self.store.delete_local_account()
        token, _ = self.auth.register("Xunhen", "memory123")
        token2, _ = self.auth.login("xunhen", "memory123")
        self.assertEqual(self.auth.status(token2)["username"], "Xunhen")

        self.auth.logout(token2)
        self.assertFalse(self.auth.status(token2)["authenticated"])

    def test_duplicate_registration_rejected(self) -> None:
        self.auth.register("owner", "memory123")
        with self.assertRaises(AuthError) as ctx:
            self.auth.register("other", "memory456")
        self.assertEqual(ctx.exception.code, "already_registered")

    def test_wrong_password_and_too_many_attempts(self) -> None:
        self.auth.register("owner", "memory123")
        with self.assertRaises(AuthError) as ctx:
            self.auth.login("owner", "wrong")
        self.assertEqual(ctx.exception.code, "invalid_credentials")

        for _ in range(MAX_FAILURES):
            try:
                self.auth.login("owner", "wrong")
            except AuthError:
                pass
        with self.assertRaises(AuthError) as ctx:
            self.auth.login("owner", "memory123")
        self.assertEqual(ctx.exception.code, "too_many_attempts")

    def test_session_expiry(self) -> None:
        token, _ = self.auth.register("owner", "memory123")
        self.clock.value = NOW + SESSION_TTL_SECONDS + 1
        status = self.auth.status(token)
        self.assertFalse(status["authenticated"])
        self.assertTrue(status["registered"])

    def test_validation(self) -> None:
        with self.assertRaises(AuthError) as ctx:
            self.auth.register("a b", "memory123")
        self.assertEqual(ctx.exception.code, "invalid_username")
        with self.assertRaises(AuthError) as ctx:
            self.auth.register("owner", "123")
        self.assertEqual(ctx.exception.code, "invalid_password")

    def test_delete_account_allows_reregister(self) -> None:
        self.auth.register("owner", "memory123")
        self.assertTrue(self.store.delete_local_account())
        token, _ = self.auth.register("owner", "newpass123")
        self.assertTrue(self.auth.status(token)["authenticated"])

    def test_unregistered_status(self) -> None:
        status = self.auth.status(None)
        self.assertFalse(status["registered"])
        self.assertFalse(status["authenticated"])


if __name__ == "__main__":
    unittest.main()
