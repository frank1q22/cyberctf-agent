from __future__ import annotations

import unittest

from frank1q22.dispatcher.output_parser import extract_json_object


class OutputParserTests(unittest.TestCase):
    def test_extracts_fenced_json(self) -> None:
        payload = extract_json_object(
            '```json\n{"accepted": true, "data": {"fact": {"description": "ok"}}}\n```'
        )

        self.assertTrue(payload["accepted"])
        self.assertEqual(payload["data"]["fact"]["description"], "ok")

    def test_repairs_unescaped_prose_quotes_inside_json_strings(self) -> None:
        payload = extract_json_object(
            '```json\n'
            '{"accepted": true, "data": {"fact": {"description": '
            '"提示"我把include.php删了"，继续分析。"}}}'
            '\n```'
        )

        self.assertEqual(
            payload["data"]["fact"]["description"],
            '提示"我把include.php删了"，继续分析。',
        )

    def test_repairs_nested_payload_before_returning_inner_objects(self) -> None:
        payload = extract_json_object(
            '```json\n'
            '{"accepted": true, "data": {"attack_path": ['
            '{"title": "入口", "description": "提示"我把include.php删了"。"}'
            '], "fact": {"description": "WAF 返回"别看了"。"}}}'
            '\n```'
        )

        self.assertTrue(payload["accepted"])
        self.assertEqual(payload["data"]["attack_path"][0]["title"], "入口")
        self.assertEqual(payload["data"]["fact"]["description"], 'WAF 返回"别看了"。')

    def test_extracts_json_after_log_prefix(self) -> None:
        payload = extract_json_object(
            'model said:\n{"accepted": true, "data": {"fact": {"description": "ok"}}}\n'
        )

        self.assertEqual(payload["data"]["fact"]["description"], "ok")


if __name__ == "__main__":
    unittest.main()
