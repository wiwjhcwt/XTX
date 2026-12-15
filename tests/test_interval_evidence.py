"""Regression checks for source-backed interval descriptions."""

import unittest

from code_zip import CodeReview, read_code_archive
from interval_evidence import cited_predicates
from test_code_zip import make_zip


STRICT = """def collides(start, end, prior_start, prior_end):
    return start < prior_end and end > prior_start
"""
INCLUSIVE = """def touches_or_overlaps(a_start, a_end, b_start, b_end):
    return b_end >= a_start and b_start <= a_end
"""
GROUPED = """def reject_slot(resource, start, end, entries):
    if start >= end:
        raise ValueError("invalid")
    return any(resource == row["resource"]
               and start < row["end"] and end > row["start"]
               for row in entries)
"""


class IntervalEvidenceTests(unittest.TestCase):
    def predicate(self, text):
        lines = text.splitlines()
        result, = cited_predicates(lines, 1, len(lines))
        return result

    def test_strict_intervals_distinguish_overlap_contact_and_separation(self):
        rule = self.predicate(STRICT)
        for a, b, expected in [
            ((9, 11), (10, 12), True),
            ((9, 10), (10, 12), False),
            ((12, 14), (10, 12), False),
            ((7, 9), (10, 12), False),
            ((13, 15), (10, 12), False),
            ((1, 10), (3, 6), True),
        ]:
            with self.subTest(a=a, b=b):
                self.assertEqual(rule.matches(*a, *b), expected)
        self.assertIn("有正长度交集时为真", rule.describe())
        self.assertIn("仅端点相等时为假", rule.describe())

    def test_inclusive_operators_produce_different_boundary_conclusions(self):
        rule = self.predicate(INCLUSIVE)
        self.assertTrue(rule.matches(9, 10, 10, 12))
        self.assertTrue(rule.matches(12, 14, 10, 12))
        self.assertFalse(rule.matches(13, 15, 10, 12))
        self.assertIn("a_start <= b_end", rule.describe())
        self.assertIn("右侧相邻，仅端点相等时为真", rule.describe())

    def test_asymmetric_boundary_conditions_keep_left_and_right_separate(self):
        rule = self.predicate(STRICT.replace("start <", "start <="))
        self.assertFalse(rule.matches(9, 10, 10, 12))
        self.assertTrue(rule.matches(12, 14, 10, 12))

    def test_collection_group_and_invalid_guard_are_kept(self):
        rule = self.predicate(GROUPED)
        self.assertEqual(rule.group_condition, "resource == row['resource']")
        self.assertTrue(rule.rejects_invalid)
        self.assertIn("起点大于或等于终点时先抛出异常", rule.describe())

    def test_higher_order_logic_and_partial_source_are_unconfirmed(self):
        dynamic = STRICT.replace("    return start < prior_end and end > prior_start", "    return policy(start, end)")
        self.assertEqual(cited_predicates(dynamic.splitlines(), 1, 2), [])
        self.assertEqual(cited_predicates(STRICT.splitlines(), 2, 2), [])
        self.assertEqual(cited_predicates(("@external\n" + STRICT).splitlines(), 1, 3), [])
        self.assertEqual(cited_predicates(STRICT.replace("and", "or").splitlines(), 1, 2), [])
        self.assertEqual(cited_predicates(STRICT.replace("    return", "    start += 1\n    return").splitlines(), 1, 3), [])

    def test_record_uses_operators_instead_of_contradictory_model_wording(self):
        archive = read_code_archive(make_zip(("service.py", STRICT),
                                             ("tests/test_slot.py", "assert collides(9, 11, 10, 12)\n")), "test.zip")
        review = CodeReview({"code-001": archive})
        review.list_files("code-001")
        self.assertIn("static_interval_semantics", review.read("code-001", "service.py"))
        self.assertIn("static_interval_semantics", review.review_excerpts()[0])
        review.read("code-001", "tests/test_slot.py")
        review.record("code-001", "紧邻发生冲突", "implemented", "紧邻时段 9–11 与 10–12 发生冲突。", [
            {"path": "service.py", "start_line": 2, "end_line": 2},
            {"path": "tests/test_slot.py", "start_line": 1, "end_line": 1},
        ])
        finding = review.findings[0]
        self.assertEqual(finding["artifact_verification"], "not_verified")
        self.assertIn("有正长度交集时为真", finding["analysis"])
        self.assertIn("左侧相邻，仅端点相等时为假", finding["analysis"])
        self.assertIn("具体断言见原文", finding["analysis"])
        self.assertNotIn("紧邻时段 9–11", finding["analysis"])
        self.assertEqual(finding["evidence"][0]["start_line"], 1)
        self.assertEqual(finding["evidence"][1]["quote"], "assert collides(9, 11, 10, 12)")

    def test_opaque_interval_claim_is_downgraded_to_pending(self):
        archive = read_code_archive(make_zip(("service.py", "def collides(start, end):\n    return policy(start, end)\n")),
                                    "test.zip")
        review = CodeReview({"code-001": archive})
        review.list_files("code-001")
        review.read("code-001", "service.py")
        review.record("code-001", "相邻冲突", "implemented", "相邻为真。", [
            {"path": "service.py", "start_line": 1, "end_line": 2},
        ])
        finding = review.findings[0]
        self.assertIn("待核验", finding["title"])
        self.assertNotIn("相邻为真", finding["analysis"])


if __name__ == "__main__":
    unittest.main()
