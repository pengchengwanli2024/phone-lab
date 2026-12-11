"""One-time mobile pairing, hash-only device sessions and revocation."""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import Commerce


class DeviceAccessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.tmp.name)
        self.seq = 0

    def tearDown(self):
        self.app.agent_runtime.stop()
        self.tmp.cleanup()

    def key(self):
        self.seq += 1
        return "device-access-" + str(self.seq)

    def call(self, name, **args):
        return self.app.invoke(name, args, "test")

    def member(self, state="active"):
        member = self.call(
            "commerce_team_member_save",
            member={"label": "合成移动成员"},
            expected_revision=0,
            confirmed=True,
            idempotency_key=self.key(),
        )["members"][0]
        if state == "active":
            member = self.call(
                "commerce_team_member_enable",
                member_id=member["id"],
                expected_revision=member["revision"],
                enabled=True,
                confirmed=True,
                idempotency_key=self.key(),
            )["members"][0]
        return member

    def pairing(self, member, ttl=300):
        return self.call(
            "commerce_mobile_pairing_create",
            member_id=member["id"],
            label="合成 PWA",
            kind="pwa",
            ttl_seconds=ttl,
            confirmed=True,
            idempotency_key=self.key(),
        )

    def test_pairing_code_is_one_time_and_only_hashes_are_stored(self):
        member = self.member()
        created = self.pairing(member)
        self.assertEqual(created["delivery"], "local_owner_display_only")
        self.assertGreaterEqual(len(created["pairing_code"]), 16)
        with self.app.core.db() as db:
            pairing = db.execute(
                "SELECT code_sha256,document FROM mobile_pairing_challenges WHERE id=?",
                (created["pairing_id"],),
            ).fetchone()
            self.assertNotIn(created["pairing_code"], json.dumps(pairing))
        paired = self.app.device_access.pair(created["pairing_code"])
        device = paired["device"]
        self.assertEqual(device["state"], "active")
        self.assertEqual(device["member_id"], member["id"])
        with self.app.core.db() as db:
            stored = db.execute(
                "SELECT token_sha256,document FROM mobile_devices WHERE id=?",
                (device["id"],),
            ).fetchone()
            self.assertNotIn(paired["token"], json.dumps(stored))
        with self.assertRaisesRegex(ValueError, "mobile_device_pairing_unavailable"):
            self.app.device_access.pair(created["pairing_code"])
        self.assertFalse(paired["remote_access_enabled"])

    def test_device_session_and_data_expose_only_aggregate_runtime(self):
        created = self.pairing(self.member())
        paired = self.app.device_access.pair(created["pairing_code"])
        session = self.app.device_access.session(paired["token"])
        self.assertEqual(session["member"]["label"], "合成移动成员")
        self.assertEqual(
            session["allowed_scope"], "scoped_task_summary_and_runtime"
        )
        data = self.app.device_access.data(paired["token"])
        self.assertEqual(data["schema"], "commerce-mobile-runtime-summary-v1")
        self.assertFalse(data["business_data_exposed"])
        self.assertFalse(data["unrestricted_business_data_exposed"])
        self.assertFalse(data["object_payload_exposed"])
        self.assertFalse(data["actions_enabled"])
        self.assertNotIn("tasks_detail", data)
        self.assertNotIn("orders", json.dumps(data, ensure_ascii=False).lower())

    def test_only_exact_enabled_task_grants_expose_scoped_task_summaries(self):
        member = self.member()
        with self.app.core.db() as db:
            db.execute(
                "INSERT INTO org_cases VALUES(?,?,?,?,?,?)",
                (
                    "a" * 32,
                    "",
                    "case-a",
                    json.dumps(
                        {
                            "platform": "ozon",
                            "store_ref": "store-A",
                            "market": "RU",
                            "synthetic": True,
                        }
                    ),
                    "CNY",
                    "2026-01-01",
                ),
            )
            db.execute(
                "INSERT INTO org_cases VALUES(?,?,?,?,?,?)",
                (
                    "b" * 32,
                    "",
                    "case-b",
                    json.dumps(
                        {
                            "platform": "ozon",
                            "store_ref": "store-B",
                            "market": "RU",
                            "synthetic": True,
                        }
                    ),
                    "CNY",
                    "2026-01-01",
                ),
            )
        self.call(
            "commerce_task_create",
            kind="analysis",
            input={"title": "合成可见任务", "organization_case": "a" * 32},
            idempotency_key="visible-task",
        )
        self.call(
            "commerce_task_create",
            kind="analysis",
            input={"title": "合成跨店任务", "organization_case": "b" * 32},
            idempotency_key="filtered-task",
        )
        self.call(
            "commerce_task_create",
            kind="analysis",
            input={"title": "未绑定任务"},
            idempotency_key="unscoped-task",
        )
        grant = self.call(
            "commerce_team_grant_save",
            grant={
                "member_id": member["id"],
                "platform": "ozon",
                "store_ref": "store-A",
                "market": "RU",
                "actions": ["read"],
                "data_scopes": ["summary", "runtime"],
            },
            expected_revision=0,
            confirmed=True,
            idempotency_key=self.key(),
        )["grants"][0]
        self.call(
            "commerce_team_grant_enable",
            grant_id=grant["id"],
            expected_revision=grant["revision"],
            enabled=True,
            confirmed=True,
            idempotency_key=self.key(),
        )
        paired = self.app.device_access.pair(
            self.pairing(member)["pairing_code"]
        )
        data = self.app.device_access.data(paired["token"])
        projection = data["task_projection"]
        self.assertEqual(
            [item["title"] for item in projection["items"]],
            ["合成可见任务"],
        )
        self.assertEqual(projection["filtered_without_grant"], 1)
        self.assertEqual(projection["unscoped_aggregate_only"], 1)
        self.assertTrue(data["business_data_exposed"])
        self.assertFalse(data["unrestricted_business_data_exposed"])
        self.assertFalse(data["object_payload_exposed"])
        item = projection["items"][0]
        self.assertEqual(item["scope"]["case_id"], "a" * 32)
        self.assertEqual(item["scope"]["store_ref"], "store-A")
        self.assertFalse(item["actions_enabled"])
        self.assertNotIn("request_text", json.dumps(item))

    def test_device_and_member_revocation_invalidate_sessions(self):
        member = self.member()
        created = self.pairing(member)
        paired = self.app.device_access.pair(created["pairing_code"])
        device = paired["device"]
        listing = self.call(
            "commerce_mobile_device_revoke",
            device_id=device["id"],
            expected_revision=device["revision"],
            confirmed=True,
            idempotency_key=self.key(),
        )
        self.assertEqual(listing["devices"][0]["state"], "revoked")
        with self.assertRaisesRegex(ValueError, "mobile_device_revoked"):
            self.app.device_access.session(paired["token"])

        member2 = self.member()
        paired2 = self.app.device_access.pair(
            self.pairing(member2)["pairing_code"]
        )
        self.call(
            "commerce_team_member_revoke",
            member_id=member2["id"],
            expected_revision=member2["revision"],
            confirmed=True,
            idempotency_key=self.key(),
        )
        with self.assertRaisesRegex(ValueError, "team_member_disabled"):
            self.app.device_access.session(paired2["token"])

    def test_disabled_member_expired_and_cancelled_pairing_fail_closed(self):
        disabled = self.member("disabled")
        with self.assertRaisesRegex(ValueError, "team_member_disabled"):
            self.pairing(disabled)
        member = self.member()
        expired = self.pairing(member, ttl=60)
        with self.app.core.db() as db:
            db.execute(
                "UPDATE mobile_pairing_challenges SET expires_at=1 WHERE id=?",
                (expired["pairing_id"],),
            )
        with self.assertRaisesRegex(ValueError, "mobile_device_pairing_expired"):
            self.app.device_access.pair(expired["pairing_code"])
        pending = self.pairing(member)
        row = next(
            item
            for item in self.call("commerce_mobile_device_list")["pairings"]
            if item["id"] == pending["pairing_id"]
        )
        self.call(
            "commerce_mobile_pairing_cancel",
            pairing_id=pending["pairing_id"],
            expected_revision=row["revision"],
            confirmed=True,
            idempotency_key=self.key(),
        )
        with self.assertRaisesRegex(ValueError, "mobile_device_pairing_unavailable"):
            self.app.device_access.pair(pending["pairing_code"])

    def test_revision_and_idempotency_conflicts_are_explicit(self):
        member = self.member()
        args = {
            "member_id": member["id"],
            "label": "合成 PWA",
            "kind": "pwa",
            "ttl_seconds": 300,
            "confirmed": True,
            "idempotency_key": "stable-pairing",
        }
        first = self.call("commerce_mobile_pairing_create", **args)
        second = self.call("commerce_mobile_pairing_create", **args)
        self.assertEqual(first["pairings"], second["pairings"])
        with self.assertRaisesRegex(ValueError, "mobile_device_idempotency_conflict"):
            self.call(
                "commerce_mobile_pairing_create",
                **{**args, "label": "另一设备"},
            )
        pending = self.pairing(member)
        paired = self.app.device_access.pair(pending["pairing_code"])
        with self.assertRaisesRegex(ValueError, "mobile_device_revision_conflict"):
            self.call(
                "commerce_mobile_device_revoke",
                device_id=paired["device"]["id"],
                expected_revision=8,
                confirmed=True,
                idempotency_key=self.key(),
            )

    def test_mcp_marks_only_device_list_as_read_only(self):
        import mcp_server

        self.assertIn("commerce_mobile_device_list", mcp_server.CONTROL_READ_ONLY)
        self.assertNotIn(
            "commerce_mobile_pairing_create", mcp_server.CONTROL_READ_ONLY
        )
        self.assertNotIn(
            "commerce_mobile_device_revoke", mcp_server.CONTROL_READ_ONLY
        )


if __name__ == "__main__":
    unittest.main()
