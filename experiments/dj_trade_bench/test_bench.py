from copy import deepcopy
from unittest import TestCase

from bench import compare, decode, rfq_case


class BenchTests(TestCase):
    def setUp(self):
        self.expected = [[3, "Alloy A-1", 100, "pcs", ""]]
        self.out = {
            "review_only": True,
            "items": [
                {
                    "description_raw": "Alloy A-1",
                    "source_row": 3,
                    "quantity": 100,
                    "unit": "pcs",
                }
            ],
        }

    def test_binding(self):
        self.assertEqual(rfq_case(self.expected, self.out)["state"], "exact")
        self.out["items"][0]["source_row"] = 4
        self.assertEqual(rfq_case(self.expected, self.out)["issues"], {"source": 1})

    def test_hold(self):
        self.assertEqual(rfq_case(None, self.out)["state"], "unsafe")
        self.assertEqual(rfq_case(None, {"blocked": "missing"})["state"], "held")
        self.assertEqual(
            rfq_case(self.expected, {"blocked": "missing"})["state"], "overhold"
        )
        with self.assertRaises(ValueError):
            rfq_case(None, dict(self.out, blocked="missing"))

    def test_not_normalized_away(self):
        self.out["items"][0]["description_raw"] += " —"
        self.assertEqual(rfq_case(self.expected, self.out)["issues"], {"separator": 1})
        self.out["items"][0]["description_raw"] = "Alloy A1"
        self.assertEqual(
            rfq_case(self.expected, self.out)["issues"], {"description": 1}
        )

    def test_output_authorization(self):
        for v in (False, "true", 1):
            with self.assertRaises(ValueError):
                rfq_case(self.expected, dict(self.out, review_only=v))

    def test_duplicate(self):
        with self.assertRaises(ValueError):
            decode('{"q":1,"q":2}')

    def test_equal_totals_hide_regression(self):
        good = rfq_case(self.expected, self.out)
        bad = rfq_case(self.expected, {"blocked": "missing"})
        a = {"cases": {"x": good, "y": bad}, "digest": {"x": "a", "y": "b"}}
        b = deepcopy(a)
        b["cases"] = {"x": bad, "y": good}
        b["digest"] = {"x": "c", "y": "d"}
        self.assertEqual(compare(a, b), {"regressed": ["x"], "drift": ["x", "y"]})

    def test_reject_truncated(self):
        with self.assertRaises(ValueError):
            compare({"cases": {"x": {}}}, {"cases": {}})
