import unittest

from frank1q22.dispatcher.contracts import validate_explore_payload


class TestExploreTypedFacts(unittest.TestCase):
    def test_plain_payload_has_empty_meta(self):
        kind, description, meta = validate_explore_payload(
            {"accepted": True, "data": {"description": "发现登录接口"}}
        )
        self.assertEqual(kind, "fact")
        self.assertEqual(description, "发现登录接口")
        self.assertEqual(meta, {"fact_type": None, "artifacts": [], "verified": False})

    def test_typed_payload_is_extracted_and_normalized(self):
        kind, description, meta = validate_explore_payload(
            {
                "accepted": True,
                "data": {
                    "description": "拿到 flag",
                    "type": "  FLAG  ",
                    "artifacts": ["/tmp/poc.py", "", 123, "  /tmp/dump.bin  "],
                    "verified": 1,
                },
            }
        )
        self.assertEqual(kind, "fact")
        self.assertEqual(meta["fact_type"], "flag")
        self.assertEqual(meta["artifacts"], ["/tmp/poc.py", "/tmp/dump.bin"])
        self.assertIs(meta["verified"], True)

    def test_bare_object_with_optional_keys_accepted(self):
        kind, _description, meta = validate_explore_payload(
            {"description": "服务 banner", "type": "service"}
        )
        self.assertEqual(kind, "fact")
        self.assertEqual(meta["fact_type"], "service")

    def test_rejected_payload_returns_empty_meta(self):
        kind, description, meta = validate_explore_payload(
            {"accepted": False, "reason": "policy_refusal"}
        )
        self.assertEqual(kind, "rejected")
        self.assertIsNone(description)
        self.assertEqual(meta, {"fact_type": None, "artifacts": [], "verified": False})


if __name__ == "__main__":
    unittest.main()
