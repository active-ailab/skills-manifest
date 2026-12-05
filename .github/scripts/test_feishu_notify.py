import importlib.util
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).with_name("feishu_notify.py")
SPEC = importlib.util.spec_from_file_location("feishu_notify", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class FeishuNotifyTests(unittest.TestCase):
    def test_push_uses_sender_only_when_it_matches_pusher(self):
        event = {
            "sender": {"login": "cs-guoqifa"},
            "pusher": {"name": "cs-guoqifa"},
        }
        self.assertEqual(
            MODULE.select_actor("push", event, "fallback"),
            ("cs-guoqifa", "cs-guoqifa", []),
        )

    def test_push_sender_mismatch_is_not_guessed(self):
        event = {
            "sender": {"login": "account-a"},
            "pusher": {"name": "account-b"},
        }
        login, display, gaps = MODULE.select_actor("push", event, "fallback")
        self.assertEqual(login, "")
        self.assertEqual(display, "account-b")
        self.assertIn("push_sender_pusher_mismatch", gaps)

    def test_same_open_id_deduplicates_admin_and_pusher(self):
        recipients = {}
        MODULE.add_recipient(recipients, "ou_same", "Samuel 管理员")
        MODULE.add_recipient(recipients, "ou_same", "实际推送/评审人")
        self.assertEqual(
            recipients,
            {"ou_same": ["Samuel 管理员", "实际推送/评审人"]},
        )

    def test_distinct_people_receive_two_messages(self):
        recipients = {}
        MODULE.add_recipient(recipients, "ou_admin", "Samuel 管理员")
        MODULE.add_recipient(recipients, "ou_pusher", "实际推送/评审人")
        self.assertEqual(len(recipients), 2)

    def test_mapping_is_case_insensitive_but_exact(self):
        mapping = MODULE.normalize_mapping({"Mox-Samuel": "admin@example.com"})
        self.assertEqual(mapping["mox-samuel"][1], "admin@example.com")
        self.assertNotIn("samuel", mapping)

    def test_review_uses_event_sender(self):
        event = {"sender": {"login": "reviewer"}, "review": {"state": "approved"}}
        self.assertEqual(
            MODULE.select_actor("pull_request_review", event, "fallback"),
            ("reviewer", "reviewer", []),
        )


if __name__ == "__main__":
    unittest.main()
