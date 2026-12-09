"""The console has one account role model; channel operators act through it."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web

from ayana.access import AccessControl, authenticated_channel_operator
from ayana.auth import AuthService
from ayana.db import Database
from ayana.web import SESSION_COOKIE, WebApp


class WebAccountRoleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(Path(self.tmp.name) / "web.db")
        self.auth = AuthService(self.db, pepper="test", session_ttl=3600, max_failed=5, lockout=60)
        for username, admin in (("operator", True), ("viewer", False)):
            self.auth.create_user(username, "test-password", is_admin=admin)
        self.admin = self.auth.login("operator", "test-password")
        self.viewer = self.auth.login("viewer", "test-password")
        self.db.execute("INSERT INTO assets(id,display_name,read_alias,write_alias,enabled,created_at,updated_at) VALUES('host','Host','host','host-exec',1,1,1)")
        self.app = WebApp(self.db, self.auth, AccessControl(self.db), None, None,
                          static_dir=Path(self.tmp.name))

    async def asyncTearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def request(self, session, *, body=None, path="/api/promconfig/targets", method="POST"):
        async def read_json():
            return body
        return SimpleNamespace(
            cookies={SESSION_COOKIE: session["session_id"]},
            headers={"X-CSRF-Token": session["csrf_token"]}, remote="", method=method,
            rel_url=SimpleNamespace(query={}, path=path), json=read_json, match_info={},
        )

    async def test_reader_sees_inventory_without_per_asset_rules_but_cannot_write(self):
        session = self.auth.get_session(self.viewer["session_id"])
        self.assertEqual(self.app._visible_asset_ids(session), {"host"})
        self.assertTrue(self.app._account_capability(session, "promconfig.read")["allowed"])
        self.assertFalse(self.app._account_capability(session, "promconfig.write")["allowed"])
        with self.assertRaises(web.HTTPForbidden):
            self.app._check_prom_write(self.request(self.viewer))

    async def test_admin_role_allows_human_writes_without_legacy_rule_lookup(self):
        session = self.app._check_prom_write(self.request(self.admin))
        self.assertEqual(session["username"], "operator")
        self.assertTrue(self.app._account_capability(session, "promconfig.write")["allowed"])


class ChannelOperatorRoleTests(unittest.TestCase):
    """qq/wecom 渠道操作员经认证后按账号角色鉴权，能力取自只读/写目录。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(Path(self.tmp.name) / "access.db")
        self.addCleanup(self.db.close)
        self.policy = AccessControl(self.db, admin_qq="")

    def test_unauthenticated_channel_identity_is_denied(self):
        result = self.policy.check(subject_type="qq_user", subject_id="u1", capability="asset.summary")
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "authenticated_account_required")

    def test_validated_qq_operator_may_read_summary(self):
        with authenticated_channel_operator("qq_user", "u1"):
            result = self.policy.check(subject_type="qq_user", subject_id="u1", capability="asset.summary")
        self.assertTrue(result["allowed"])
        self.assertEqual(result["reason"], "account_role")
        self.assertEqual(result["role"], "admin")

    def test_validated_wecom_operator_may_read_summary(self):
        with authenticated_channel_operator("wecom_user", "wu1"):
            result = self.policy.check(subject_type="wecom_user", subject_id="wu1", capability="asset.summary")
        self.assertTrue(result["allowed"])
        self.assertEqual(result["role"], "admin")

    def test_operator_context_does_not_grant_other_identities(self):
        with authenticated_channel_operator("qq_user", "u1"):
            result = self.policy.check(subject_type="qq_user", subject_id="u2", capability="asset.summary")
        self.assertFalse(result["allowed"])

    def test_configured_admin_qq_is_operator_without_context(self):
        policy = AccessControl(self.db, admin_qq="9999")
        result = policy.check(subject_type="qq_user", subject_id="9999", capability="asset.summary")
        self.assertTrue(result["allowed"])


if __name__ == "__main__":
    unittest.main()
