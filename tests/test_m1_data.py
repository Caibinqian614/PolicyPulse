import unittest
from datetime import date
from decimal import Decimal

from src.data.m1_snapshot import validate_prices
from src.data.m1_sources import policy_evidence


class PriceValidationTests(unittest.TestCase):
    dates = [date(2024, 9, 23), date(2024, 9, 24), date(2024, 9, 25)]
    valid = [("2024-09-23", "3011.22"), ("2024-09-24", "3022.33"), ("2024-09-25", "3033.44")]

    def test_preserves_decimal_and_date_keys(self):
        closes = validate_prices(self.valid, self.dates, "000300")
        self.assertEqual(closes[self.dates[0]], Decimal("3011.22"))
        self.assertEqual(set(closes), set(self.dates))

    def test_missing_duplicate_and_invalid_values_fail(self):
        cases = [
            (self.valid[:-1], "缺失"),
            (self.valid + [self.valid[0]], "重复"),
            ([("2024-09-23", "NaN"), *self.valid[1:]], "收盘点位无效"),
            ([("2024-09-23", "0"), *self.valid[1:]], "收盘点位无效"),
            (self.valid + [("2024-09-22", "3000")], "非交易日"),
        ]
        for records, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                validate_prices(records, self.dates, "000300")


class PolicyEvidenceTests(unittest.TestCase):
    @staticmethod
    def html(paragraphs):
        text = '<meta charset="UTF-8"><div class="detail-news">'
        text += "".join(f"<p>{paragraph}</p>" for paragraph in paragraphs)
        return (text + "</div>").encode("utf-8")

    def test_timestamp_with_spaces_in_markup(self):
        files = {
            "transcript.html": self.html(["开场", "2024-09-24 09 : 10 : 58", "发言人", "我宣布相关政策"]),
            "schedule.html": self.html(["发布会于2024年9月24日上午9时举行。"]),
        }
        _, evidence = policy_evidence(files)
        self.assertEqual(evidence["conference_open_at"], "2024-09-24T09:00:00+08:00")
        self.assertEqual(evidence["announcement_marker_at"], "2024-09-24T09:10:58+08:00")
        self.assertEqual(evidence["announcement_marker_paragraph_id"], "P002")

    def test_unrelated_timestamp_cannot_be_used(self):
        files = {
            "transcript.html": self.html(["2024-09-24 09:10:58", "介绍会上来宾"]),
            "schedule.html": self.html(["发布会于2024年9月24日上午9时举行。"]),
        }
        with self.assertRaisesRegex(ValueError, "官方依据"):
            policy_evidence(files)
