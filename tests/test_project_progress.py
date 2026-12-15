import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import Agent
from project_progress import available_outcomes, catalog, evidence_rows, history_links, record_comparison
from test_code_zip import make_zip
from code_zip import read_code_archive


HISTORIC_CHAT = {"document_id": "chat-001", "message_id": "M01", "quote": "学生：取件码验证功能已完成。",
                 "kind": "chat_ocr", "speaker_role": "student", "locations": [{"box": [1, 3, 20, 30]}]}
CODE = "def verify(code, expected):\n    return code == expected"
STUB = "def verify(code, expected):\n    raise NotImplementedError()"


def evidence(quote, path="pickup.py"):
    return {"document_id": "code-001", "path": path, "kind": "code_lines", "quote": quote, "locations": [f"{path}:1-2"]}


def result(status, quote):
    return {"findings": [{"source_kind": "code_analysis", "code_status": status,
                         "title": "取件码校验", "evidence": [evidence(quote)]}]}


class ProjectProgressTests(unittest.TestCase):
    def item(self, outcome, past=("H1", "H2"), current=("C1",)):
        return {"outcome": outcome, "title": "取件码校验", "analysis": "本轮方法比较验证码和预期值。",
                "history_refs": list(past), "current_refs": list(current)}

    def previous(self):
        return catalog([("prior-2", evidence_rows(result("placeholder", STUB))),
                        ("prior-1", evidence_rows({"findings": [{"source_kind": "chat_analysis", "title": "取件码自述",
                                                                 "evidence": [HISTORIC_CHAT]}]}))], "H", per_record=6)

    def test_actual_stub_and_substantive_revision_use_original_evidence(self):
        prior = self.previous()
        current = catalog([(None, evidence_rows(result("implemented", CODE)))], "C", per_record=18)
        record = record_comparison(self.item("improved"), prior, current)
        self.assertEqual(record["history_review_ids"], ["prior-2", "prior-1"])
        self.assertEqual(record["status"], "有改善证据")
        self.assertEqual(record["evidence"][0]["quote"], CODE)
        self.assertEqual(record["historical_evidence"][0]["quote"], STUB)
        self.assertEqual(record["historical_evidence"][1]["message_id"], "M01")
        self.assertEqual(record["artifact_verification"], "not_verified")
        with self.assertRaisesRegex(ValueError, "运行验证"):
            record_comparison({**self.item("improved"), "analysis": "测试代码断言返回 True，验证了边界情况。"}, prior, current)
        typed = self.item("improved")
        typed.pop("analysis")
        self.assertIn("本次依据为实现代码", record_comparison(typed, prior, current)["analysis"])
        stub = catalog([(None, evidence_rows(result("placeholder", STUB)))], "C", per_record=18)
        self.assertEqual(record_comparison(self.item("still_present", past=("H2",)), prior, stub)["status"], "问题仍存在")
        item = {**self.item("unconfirmed", past=("H2",)), "analysis": "当前方法明确抛出未实现异常，与历史自述存在矛盾。"}
        self.assertEqual(record_comparison(item, prior, stub)["status"], "问题仍存在")
        item["analysis"] += "无法确认是否同一功能。"
        self.assertEqual(record_comparison(item, prior, stub)["status"], "待核验")

    def test_no_update_and_self_report_do_not_count_as_progress_or_regression(self):
        statements = catalog([(None, evidence_rows(
            {"findings": [{"title": "取件码", "evidence": [HISTORIC_CHAT]}]}))], "C", per_record=18)
        self.assertEqual(available_outcomes(self.previous(), statements), ["no_new_evidence", "unconfirmed"])
        for outcome in ("new_progress", "improved", "still_present"):
            with self.subTest(outcome=outcome), self.assertRaises(ValueError):
                record_comparison(self.item(outcome), self.previous(), statements)
        for outcome in ("no_new_evidence", "unconfirmed"):
            item = {**self.item(outcome, current=()), "analysis": "本轮没有提交源码，因此该功能状态未变。"}
            compare = record_comparison(item, self.previous(), {})
            self.assertEqual(compare["evidence"], [])
            self.assertEqual(compare["outcome"], outcome)
            self.assertNotIn("状态未变", compare["analysis"])
        with self.assertRaises(ValueError):
            record_comparison(self.item("unconfirmed", past=("outside-project",), current=()), self.previous(), {})

    def test_repeating_old_implementation_or_new_test_alone_does_not_prove_runtime(self):
        verified = result("implemented", CODE)
        old = catalog([("old", evidence_rows(verified))], "H", per_record=6)
        unchanged = catalog([(None, evidence_rows(verified))], "C", per_record=18)
        self.assertEqual(available_outcomes(old, unchanged), ["no_new_evidence", "unconfirmed"])
        with self.assertRaisesRegex(ValueError, "新增"):
            record_comparison(self.item("new_progress", past=("H1",)), old, unchanged)
        new = record_comparison(self.item("new_progress", past=()), self.previous(), unchanged)
        self.assertEqual(new["history_review_ids"], ["prior-2", "prior-1"])
        self.assertEqual(new["historical_evidence"], [])

    def test_history_progress_itself_does_not_become_evidence(self):
        old = result("implemented", CODE)
        old["findings"][0]["source_kind"] = "project_progress"
        self.assertEqual(evidence_rows(old), [])

    def test_traces_matched_issue_back_to_earlier_source_but_never_outside_history(self):
        prior = self.previous()
        old_result = result("placeholder", STUB)
        old_result["findings"].append({"source_kind": "project_progress", "outcome": "still_present",
            "evidence": [evidence(STUB)], "historical_evidence": [
                {"review_id": "prior-1", **HISTORIC_CHAT}, {"review_id": "foreign", **HISTORIC_CHAT}]})
        links = history_links([("prior-2", old_result)], prior)
        self.assertEqual(links, {"H1": ["H2"]})
        current = catalog([(None, evidence_rows(result("implemented", CODE)))], "C", per_record=18)
        item = self.item("improved", past=("H1",))
        record = record_comparison(item, prior, current, links)
        self.assertEqual(record["history_review_ids"], ["prior-2", "prior-1"])
        with self.assertRaisesRegex(ValueError, "运行"):
            record_comparison({**item, "analysis": "测试断言验证了功能。"}, prior, current, links)

    def test_doc_locations_and_tests_are_classified_independently(self):
        test = evidence("assert verify('42', '42')", "tests/test_pickup.py")
        doc = {"document_id": "doc", "kind": "deliverable_document", "quote": "输入 42，返回匹配。", "locations": ["正文第 3 段"]}
        rows = evidence_rows({"checks": [{"title": "结果记录", "evidence": [doc]}],
                              "findings": [{"title": "测试断言", "code_status": "implemented", "evidence": [test]}]})
        self.assertEqual([row["basis"] for row in rows], ["document_result", "test_code"])
        self.assertEqual(rows[0]["evidence"]["locations"], ["正文第 3 段"])
        with self.assertRaisesRegex(ValueError, "本轮实际实现"):
            record_comparison(self.item("improved"), self.previous(), catalog([(None, rows[1:])], "C", per_record=18))

    def test_agent_requires_comparison_and_renders_both_evidence_types(self):
        store = Mock()
        facts = {"findings": [{"source_kind": "chat_analysis", "title": "取件码自述", "evidence": [HISTORIC_CHAT]}]}
        store.query.return_value = [{"review_id": "prior-1", "review_date": "2026-11-20",
                                     "project_id": "Demo", "review_status": "completed", "result": facts}]
        archive = read_code_archive(make_zip(("pickup.py", STUB)), "代码.zip")
        agent = Agent(project_id="Demo", history_store=store, word_documents={"code-001": archive}, emit=lambda _: None)
        agent.dispatch("get_review_rules", {})
        agent.dispatch("list_code_files", {"document_id": "code-001"})
        agent.dispatch("read_code_lines", {"document_id": "code-001", "path": "pickup.py"})
        agent.dispatch("record_code_finding", {"document_id": "code-001", "title": "取件码确认",
            "status": "placeholder", "analysis": "方法体抛出异常。",
            "references": [{"path": "pickup.py", "start_line": 1, "end_line": 2}]})
        agent.dispatch("read_project_history", {})
        with self.assertRaisesRegex(ValueError, "进展对比"):
            agent.save_content_review()
        catalog = agent.dispatch("read_progress_evidence", {})
        self.assertEqual(catalog["untrusted_history"][0]["review_id"], "prior-1")
        agent.dispatch("record_project_progress", {**self.item("still_present", past=("H1",)), "analysis": "提交方法仍抛出未实现异常。"})
        with TemporaryDirectory() as tmp:
            agent.run_dir = Path(tmp)
            agent.save_content_review()
            data = json.loads((Path(tmp) / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(data["project_progress"]["status"], "analyzed")
            markdown = (Path(tmp) / "report.md").read_text(encoding="utf-8")
            for token in ("历次项目进展对比", "历史证据", "本次证据", "M01", "pickup.py:1-2"):
                self.assertIn(token, markdown)


if __name__ == "__main__":
    unittest.main()
