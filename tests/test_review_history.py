from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import Agent
from mysql_store import DatabaseError, ReviewStore, normalize_project_id
from review_history import compare_previous


TASK, PLAN, PROGRESS = "任务书.docx", "开题报告.docx", "阶段进度.docx"
BASELINE = "自动化测试应覆盖至少15个预约冲突场景。"
BEFORE = "计划测试5个预约冲突场景。"
AFTER = "计划测试15个预约冲突场景。"


def evidence(doc, quote):
    return {"document_id": doc, "quote": quote}


class ReviewHistoryTests(unittest.TestCase):
    def previous(self):
        store = Mock()
        store.query.return_value = [{"project_id": "A-1", "review_id": "old", "review_date": "2026-11-18",
                                     "review_status": "completed", "result": {"task_book": TASK, "checks": [
            {"rule_id": "R2", "status": "需修改", "analysis": "覆盖数量不足", "suggestion": "补充测试方案",
             "evidence": [evidence(TASK, BASELINE), evidence(PLAN, BEFORE)]}]}}]
        agent = Agent(project_id="A-1", history_store=store, _legacy=True)
        return agent.dispatch("read_project_history", {})

    def test_first_review_and_failed_connection_are_distinct_and_tool_is_project_bound(self):
        store = Mock()
        store.query.side_effect = [[], DatabaseError("不可用")]
        agent = Agent(project_id="A-1", history_store=store)
        with self.assertRaisesRegex(ValueError, "未允许"):
            agent.dispatch("read_project_history", {"project_id": "B-1"})
        self.assertEqual(agent.dispatch("read_project_history", {})["status"], "first_review")
        store.query.assert_called_once_with(project_id="A-1", limit=3, include_result=True)
        unrelated = Agent(project_id="B-1", history_store=store)
        self.assertEqual(unrelated.dispatch("read_project_history", {})["status"], "unavailable")

    def test_recent_analysis_history_preserves_latest_fields_and_rejects_wrong_project(self):
        store = Mock()
        store.query.return_value = [
            {"project_id": "A-1", "review_id": "new", "review_date": "2026-11-21", "saved_at": "t2",
             "review_status": "completed", "materials": [{"document_id": "p"}],
             "result": {"review_mode": "dynamic_v1", "checks": [{"rule_id": "C01"}]}},
            {"project_id": "A-1", "review_id": "old", "review_date": "2026-11-20", "saved_at": "t1",
             "review_status": "completed", "result": {"checks": [{"rule_id": "R2"}]}},
        ]
        agent = Agent(project_id="A-1", history_store=store)
        for bad in (True, 0, 11, "2"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                agent.dispatch("read_project_history", {"limit": bad})
        result = agent.dispatch("read_project_history", {"limit": 2})
        self.assertEqual(result["review_id"], "new")
        self.assertEqual(result["comparisons"], [])
        self.assertEqual([row["review_id"] for row in result["records"]], ["new", "old"])
        self.assertEqual(result["records"][1]["review_mode"], "fixed_v1")
        self.assertEqual(result["records"][0]["finding_count"], 1)
        store.query.assert_called_once_with(project_id="A-1", limit=2, include_result=True)
        store.query.return_value[1]["project_id"] = "a-1"
        self.assertEqual(agent.dispatch("read_project_history", {"limit": 3})["status"], "unavailable")

    def test_compare_requires_current_task_and_plan_and_distinguishes_outcomes(self):
        history = self.previous()
        for state, review_status, expected, current_evidence in (
            ("evidence_of_fix", "通过", "evidence_of_fix", [evidence(TASK,BASELINE), evidence(PLAN,AFTER)]),
            ("still_present", "需修改", "still_present", [evidence(TASK,BASELINE), evidence(PLAN,BEFORE)]),
            ("evidence_of_fix", "通过", "unconfirmed", [evidence(TASK,BASELINE), evidence(PROGRESS,"我已经整改。")]),
            ("evidence_of_fix", "通过", "still_present", [evidence(TASK,BASELINE), evidence(PLAN,BEFORE)]),
            ("still_present", "需修改", "evidence_of_fix", [evidence(TASK,BASELINE), evidence(PLAN,AFTER)]),
            ("evidence_of_fix", "通过", "unconfirmed", [evidence(TASK,BASELINE), evidence(PLAN,"我已整改，见附件。")]),
        ):
            with self.subTest(state=state,expected=expected):
                result = compare_previous(history, [{"rule_id":"R2", "status":review_status, "history_status":state,
                                                      "evidence":current_evidence}], [TASK], [PLAN])
                self.assertEqual(result["comparisons"][0]["comparison_status"], expected)
        self.assertEqual(history["issues"][0]["suggestion"], "补充测试方案")

    def test_project_filter_is_exact_and_rejects_invalid_identity(self):
        self.assertEqual(normalize_project_id(" Ab-01 "), "Ab-01")
        self.assertIsNone(normalize_project_id(""))
        with self.assertRaises(ValueError):
            normalize_project_id("项目一")
        store = ReviewStore()
        store.execute = Mock(return_value="")
        self.assertEqual(store.query(project_id="Ab-01"), [])
        statement = store.execute.call_args.args[0]
        self.assertIn("project_id=", statement)
        self.assertIn("COLLATE ascii_bin", statement)
        self.assertNotIn("LIKE", statement)
