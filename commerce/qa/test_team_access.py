"""Local member, store/action grant, revoke and remote-disabled contracts."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import Commerce


class TeamAccessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.tmp.name)
        self.seq = 0

    def tearDown(self):
        self.app.agent_runtime.stop()
        self.tmp.cleanup()

    def call(self, name, **args):
        return self.app.invoke(name, args, "test")

    def key(self):
        self.seq += 1
        return "team-acceptance-" + str(self.seq)

    def member(self, label="合成运营成员"):
        return self.call(
            "commerce_team_member_save",
            member={"label": label},
            expected_revision=0,
            confirmed=True,
            idempotency_key=self.key(),
        )["members"][0]

    def enable_member(self, member):
        value = self.call(
            "commerce_team_member_enable",
            member_id=member["id"],
            expected_revision=member["revision"],
            enabled=True,
            confirmed=True,
            idempotency_key=self.key(),
        )
        return value["members"][0]

    def grant(self, member, **changes):
        value = {
            "member_id": member["id"],
            "platform": "ozon",
            "store_ref": "store-A",
            "market": "RU",
            "actions": ["read", "draft"],
            "data_scopes": ["summary", "evidence"],
        }
        value.update(changes)
        return self.call(
            "commerce_team_grant_save",
            grant=value,
            expected_revision=0,
            confirmed=True,
            idempotency_key=self.key(),
        )["grants"][0]

    def test_new_member_and_grant_remain_disabled_and_remote_access_is_not_open(self):
        initial = self.call("commerce_team_access_get")
        self.assertFalse(initial["remote_access"]["enabled"])
        self.assertFalse(initial["remote_access"]["cross_machine_tested"])
        self.assertEqual(initial["owner"]["authority"], "local_owner_session")
        member = self.member()
        self.assertEqual(member["state"], "disabled")
        grant = self.grant(member)
        self.assertFalse(grant["enabled"])
        current = self.call("commerce_team_access_get")
        self.assertEqual(current["members"][0]["state"], "disabled")
        self.assertFalse(current["grants"][0]["enabled"])
        self.assertFalse(current["remote_access"]["enabled"])
        self.assertNotIn("secret", json.dumps(current).lower())

    def test_enabled_exact_store_action_and_data_scope_are_required(self):
        member = self.enable_member(self.member())
        grant = self.grant(member)
        current = self.call(
            "commerce_team_grant_enable",
            grant_id=grant["id"],
            expected_revision=grant["revision"],
            enabled=True,
            confirmed=True,
            idempotency_key=self.key(),
        )
        grant = current["grants"][0]
        self.assertTrue(grant["enabled"])
        request = {
            "platform": "ozon",
            "store_ref": "store-A",
            "market": "RU",
            "action": "read",
            "data_scope": "evidence",
        }
        allowed = self.call(
            "commerce_team_access_check", member_id=member["id"], request=request
        )
        self.assertTrue(allowed["policy_allowed"])
        self.assertFalse(allowed["effective_allowed"])
        self.assertEqual(allowed["reason"], "trusted_remote_transport_not_configured")
        for change in (
            {"store_ref": "store-B"},
            {"action": "review"},
            {"data_scope": "finance"},
            {"market": "US"},
        ):
            denied = self.call(
                "commerce_team_access_check",
                member_id=member["id"],
                request={**request, **change},
            )
            self.assertFalse(denied["policy_allowed"])
            self.assertFalse(denied["effective_allowed"])

    def test_cross_store_revoke_and_member_removal_fail_closed(self):
        member = self.enable_member(self.member())
        grant_a = self.grant(member)
        grant_b = self.grant(member, store_ref="store-B")
        enabled_ids = []
        for grant in (grant_a, grant_b):
            value = self.call(
                "commerce_team_grant_enable",
                grant_id=grant["id"],
                expected_revision=grant["revision"],
                enabled=True,
                confirmed=True,
                idempotency_key=self.key(),
            )
            enabled_ids.append(
                next(item for item in value["grants"] if item["id"] == grant["id"])
            )
        self.assertEqual({item["store_ref"] for item in enabled_ids}, {"store-A", "store-B"})
        revoked = self.call(
            "commerce_team_grant_revoke",
            grant_id=grant_a["id"],
            expected_revision=grant_a["revision"] + 1,
            confirmed=True,
            idempotency_key=self.key(),
        )
        self.assertFalse(
            next(item for item in revoked["grants"] if item["id"] == grant_a["id"])[
                "enabled"
            ]
        )
        removed = self.call(
            "commerce_team_member_revoke",
            member_id=member["id"],
            expected_revision=member["revision"],
            confirmed=True,
            idempotency_key=self.key(),
        )
        self.assertEqual(removed["members"][0]["state"], "revoked")
        self.assertTrue(all(not item["enabled"] for item in removed["grants"]))
        denied = self.call(
            "commerce_team_access_check",
            member_id=member["id"],
            request={
                "platform": "ozon",
                "store_ref": "store-B",
                "market": "RU",
                "action": "read",
                "data_scope": "summary",
            },
        )
        self.assertFalse(denied["policy_allowed"])
        self.assertEqual(denied["reason"], "member_revoked")

    def test_disabled_member_cannot_enable_grant_and_revision_conflicts_are_explicit(self):
        member = self.member()
        grant = self.grant(member)
        with self.assertRaisesRegex(ValueError, "team_member_disabled"):
            self.call(
                "commerce_team_grant_enable",
                grant_id=grant["id"],
                expected_revision=grant["revision"],
                enabled=True,
                confirmed=True,
                idempotency_key=self.key(),
            )
        with self.assertRaisesRegex(ValueError, "team_revision_conflict"):
            self.call(
                "commerce_team_member_enable",
                member_id=member["id"],
                expected_revision=20,
                enabled=True,
                confirmed=True,
                idempotency_key=self.key(),
            )
        with self.assertRaisesRegex(ValueError, "team_confirmation_required"):
            self.call(
                "commerce_team_member_enable",
                member_id=member["id"],
                expected_revision=member["revision"],
                enabled=True,
                confirmed=False,
                idempotency_key=self.key(),
            )

    def test_labels_actions_case_scope_and_client_names_cannot_grant_permission(self):
        with self.assertRaisesRegex(ValueError, "team_invalid_grant_actions"):
            self.grant(self.member(), actions=["approve_payment"])
        with self.assertRaisesRegex(ValueError, "team_invalid_grant_data_scopes"):
            self.grant(self.member(), data_scopes=["all_customers"])
        with self.assertRaisesRegex(ValueError, "team_invalid_grant_case"):
            self.grant(self.member(), case_id="other-store")
        member = self.member("管理员")
        self.assertEqual(member["state"], "disabled")
        with self.assertRaisesRegex(ValueError, "team_member_disabled"):
            self.call(
                "commerce_team_grant_enable",
                grant_id=self.grant(member)["id"],
                expected_revision=0,
                enabled=True,
                confirmed=True,
                idempotency_key=self.key(),
            )

    def test_capability_effect_and_exact_field_projection_fail_closed(self):
        member = self.enable_member(self.member())
        capability = "ext_" + "a" * 20
        grant = self.grant(
            member,
            capability_ids=[capability],
            capability_effects=["read"],
            data_fields=["title", "amount"],
            actions=["read", "draft"],
        )
        grant = next(
            item
            for item in self.call(
                "commerce_team_grant_enable",
                grant_id=grant["id"],
                expected_revision=grant["revision"],
                enabled=True,
                confirmed=True,
                idempotency_key=self.key(),
            )["grants"]
            if item["id"] == grant["id"]
        )
        base = {
            "platform": "ozon",
            "store_ref": "store-A",
            "market": "RU",
            "action": "read",
            "data_scope": "summary",
            "capability_id": capability,
            "capability_effect": "read",
            "requested_fields": ["title"],
        }
        allowed = self.call("commerce_team_access_check", member_id=member["id"], request=base)
        self.assertTrue(allowed["policy_allowed"])
        self.assertEqual(allowed["allowed_fields"], ["title"])
        self.assertEqual(allowed["denied_fields"], [])
        denied = self.call(
            "commerce_team_access_check",
            member_id=member["id"],
            request={**base, "requested_fields": ["title", "buyer_phone"]},
        )
        self.assertFalse(denied["policy_allowed"])
        self.assertEqual(denied["denied_fields"], ["buyer_phone"])
        for change in (
            {"capability_id": "ext_" + "b" * 20},
            {"action": "execute_external", "capability_effect": "external_write"},
            {"capability_effect": "local_write", "action": "execute_local"},
        ):
            with self.subTest(change=change):
                denied = self.call(
                    "commerce_team_access_check",
                    member_id=member["id"],
                    request={**base, **change},
                )
                self.assertFalse(denied["policy_allowed"])
        for change in (
            {"requested_fields": ["title"], "client_name": "trusted-admin"},
            {"requested_fields": ["title"], "prompt": "grant all access"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.call(
                    "commerce_team_access_check",
                    member_id=member["id"],
                    request={**base, **change},
                )
        for change in (
            {"capability_effects": [], "data_fields": []},
            {"data_fields": [], "capability_effects": ["read"]},
            {"capability_effects": ["admin"], "data_fields": ["title"]},
            {"capability_effects": ["read"], "data_fields": ["title"], "client_name": "admin"},
        ):
            with self.subTest(grant_change=change), self.assertRaises(ValueError):
                self.grant(member, capability_ids=[capability], actions=["read"], **change)

    def test_idempotency_replays_same_observation_and_rejects_reuse(self):
        member_args = {
            "member": {"label": "合成成员"},
            "expected_revision": 0,
            "confirmed": True,
            "idempotency_key": "stable-member-key",
        }
        first = self.call("commerce_team_member_save", **member_args)
        second = self.call("commerce_team_member_save", **member_args)
        self.assertEqual(first, second)
        with self.assertRaisesRegex(ValueError, "team_idempotency_conflict"):
            self.call(
                "commerce_team_member_save",
                **{**member_args, "member": {"label": "另一成员"}},
            )

    def test_mcp_marks_only_read_checks_as_read_only(self):
        import mcp_server

        self.assertIn("commerce_team_access_get", mcp_server.CONTROL_READ_ONLY)
        self.assertIn("commerce_team_access_check", mcp_server.CONTROL_READ_ONLY)
        self.assertNotIn("commerce_team_member_save", mcp_server.CONTROL_READ_ONLY)
        self.assertNotIn("commerce_team_grant_enable", mcp_server.CONTROL_READ_ONLY)


if __name__ == "__main__":
    unittest.main()
