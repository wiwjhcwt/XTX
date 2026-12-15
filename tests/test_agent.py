"""Offline tests use explicitly fake model responses; never used by the demo."""
import copy
from functools import partial
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import Agent as ContentAgent, DEFAULT_MODEL, DEFAULT_URL, RULES, TOOLS, local_endpoint, recover_text_call
from server import ReviewService, make_server

Agent = partial(ContentAgent, _legacy=True)


class FakeClient:
    model = "TEST-DOUBLE-NOT-A-REAL-MODEL"
    endpoint = DEFAULT_URL

    def __init__(self, calls):
        self.calls = iter(calls)

    def complete(self, messages, tools):
        name, args = next(self.calls)
        return {"role": "assistant", "content": None, "tool_calls": [{"id": "test-call", "type": "function", "function": {
            "name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}, {}


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        data = self.root / "data"
        data.mkdir()
        (data / "a.txt").write_text("模拟学生：数据库设计尚未完成。", encoding="utf-8")
        self.agent = Agent(client=FakeClient([]), data_dir=data, output_dir=self.root / "runs", emit=lambda e: None, review_date="2026-11-20")
        self.agent.run_dir = self.root / "manual"
        self.agent.run_dir.mkdir()
        evidence = [{"document_id": "a.txt", "quote": "数据库设计尚未完成"}]
        self.report = {"summary": "需人工复核", "checks": [{"rule_id": r["id"], "status": "待确认", "analysis": "仅测试保存流程，不作真实审阅。", "evidence": copy.deepcopy(evidence)} for r in RULES],
                       "findings": [{"severity": "中", "issue": "数据库未完成", "suggestion": "补充设计", "evidence": evidence}]}

    def read_all(self):
        self.agent.dispatch("get_review_rules", {})
        self.agent.dispatch("read_document", {"document_id": "a.txt"})

    def test_path_traversal_and_unknown_tool(self):
        for name, args in [("read_document", {"document_id": "../agent.py"}), ("shell", {"command": "whoami"})]:
            with self.assertRaises(ValueError):
                self.agent.dispatch(name, args)

    def test_cannot_save_before_reading(self):
        with self.assertRaisesRegex(ValueError, "全部材料"):
            self.agent.dispatch("save_review", self.report)

    def test_quote_must_exist(self):
        self.read_all()
        self.report["findings"][0]["evidence"][0]["quote"] = "编造的数据库已经完成"
        with self.assertRaisesRegex(ValueError, "逐字原文"):
            self.agent.dispatch("save_review", self.report)
        self.assertFalse((self.agent.run_dir / "report.md").exists())

    def test_all_five_rules_required(self):
        self.read_all()
        self.report["checks"].pop()
        with self.assertRaisesRegex(ValueError, "R1"):
            self.agent.dispatch("save_review", self.report)

    def test_bad_punctuation_is_rejected_with_exact_repair_hint(self):
        self.read_all()
        check = {**self.report["checks"][0], "suggestion": "人工复核", "evidence": [{"document_id": "a.txt", "quote": "数据库设计尚未完成！"}]}
        with self.assertRaisesRegex(ValueError, '精确quote.*数据库设计尚未完成'):
            self.agent.dispatch("record_check", check)
        self.assertEqual(self.agent.recorded_checks, {})

    def test_schema_rejects_unknown_fields_and_bad_severity(self):
        self.read_all()
        bad = copy.deepcopy(self.report)
        bad["path"] = "../escape.md"
        with self.assertRaises(ValueError):
            self.agent.dispatch("save_review", bad)
        self.report["findings"][0]["severity"] = "致命"
        with self.assertRaises(ValueError):
            self.agent.dispatch("save_review", self.report)

    def test_full_loop_writes_report_and_trace(self):
        self.agent.client = FakeClient([
            ("list_documents", {}), ("get_review_rules", {}),
            ("read_document", {"document_id": "a.txt"}), ("save_review", self.report)])
        directory = self.agent.run()
        self.assertIn("模拟演示", (directory / "report.md").read_text(encoding="utf-8"))
        events = [json.loads(line) for line in (directory / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(events[-1]["kind"], "completed")
        self.assertEqual(sum(e["kind"] == "tool_call" for e in events), 4)
        self.assertTrue((directory / "conversation.json").exists())

    def test_failed_loop_has_no_report(self):
        self.agent.client = FakeClient([("list_documents", {})])
        with self.assertRaises(RuntimeError):
            self.agent.run(max_steps=1)
        self.assertFalse((self.agent.run_dir / "report.md").exists())
        self.assertEqual(self.agent.events[-1]["kind"], "failed")

    def test_error_is_returned_to_model_for_repair(self):
        self.agent.client = FakeClient([
            ("read_document", {"document_id": "../forbidden"}),
            ("get_review_rules", {}), ("read_document", {"document_id": "a.txt"}),
            ("save_review", self.report)])
        self.agent.run()
        self.assertTrue(any("error" in e.get("result", {}) for e in self.agent.events))
        self.assertEqual(self.agent.events[-1]["kind"], "completed")

    def test_incremental_checks_then_summary(self):
        checks = [{**check, "suggestion": "补充材料后由教师复核。"} for check in self.report["checks"]]
        calls = [("list_documents", {}), ("get_review_rules", {}), ("read_document", {"document_id": "a.txt"})]
        calls.extend(("record_check", check) for check in checks)
        calls.append(("save_review", {"summary": "逐项审阅测试", "findings": []}))
        self.agent.client = FakeClient(calls)
        directory = self.agent.run()
        report = json.loads((directory / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(len(report["checks"]), 5)
        self.assertIn("补充材料", (directory / "report.md").read_text(encoding="utf-8"))

    def test_incomplete_incremental_checks_cannot_finalize(self):
        self.read_all()
        self.agent.dispatch("record_check", {**self.report["checks"][0], "suggestion": "人工复核"})
        with self.assertRaisesRegex(ValueError, "R1"):
            self.agent.dispatch("save_review", {"summary": "尚未完成", "findings": []})

    def test_nonlocal_endpoint_blocked(self):
        for url in ["https://example.com/v1/chat/completions", "http://192.168.1.2:1234/v1/chat/completions", "http://user:pw@127.0.0.1:1234/v1", "http://localhost.example:1234/v1"]:
            with self.assertRaises(ValueError):
                local_endpoint(url)
        self.assertEqual(local_endpoint(DEFAULT_URL), DEFAULT_URL)

    def test_explicit_text_call_compatibility(self):
        message = {"content": '{"name":"list_documents","arguments":{}}</tool_call>'}
        recovered = recover_text_call(message)
        self.assertEqual(recovered["tool_calls"][0]["function"]["name"], "list_documents")
        for text in ['hello {"name":"list_documents","arguments":{}}', '{"name":"shell","arguments":{}}', '{"summary":"fake report"}']:
            self.assertIsNone(recover_text_call({"content": text}))


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.service = ReviewService()
        self.server = make_server(0, self.service)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def test_page_and_status_and_no_report(self):
        with urllib.request.urlopen(self.base) as response:
            self.assertIn(self.service.token, response.read().decode())
        with urllib.request.urlopen(self.base + "/status") as response:
            self.assertFalse(json.load(response)["running"])
        with self.assertRaises(urllib.error.HTTPError) as context:
            urllib.request.urlopen(self.base + "/report")
        self.assertEqual(context.exception.code, 404)
        context.exception.close()

    def test_start_requires_token_and_rejects_other_origin(self):
        for headers in [{}, {"X-Agent-Token": self.service.token, "Origin": "https://example.com"}]:
            req = urllib.request.Request(self.base + "/start", b'{"review_date":"2026-11-20"}', headers)
            with self.assertRaises(urllib.error.HTTPError) as context:
                urllib.request.urlopen(req)
            self.assertEqual(context.exception.code, 403)
            context.exception.close()

    def test_invalid_date_and_rebinding_host(self):
        req = urllib.request.Request(self.base + "/start", b'{"review_date":"invalid"}', {"X-Agent-Token": self.service.token})
        with self.assertRaises(urllib.error.HTTPError) as context:
            urllib.request.urlopen(req)
        self.assertEqual(context.exception.code, 400)
        context.exception.close()
        req = urllib.request.Request(self.base, headers={"Host": "attacker.example"})
        with self.assertRaises(urllib.error.HTTPError) as context:
            urllib.request.urlopen(req)
        self.assertEqual(context.exception.code, 403)
        context.exception.close()

    def test_duplicate_job_rejected(self):
        self.service.running = True
        with self.assertRaises(RuntimeError):
            self.service.start("2026-11-20")


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.agent = Agent(client=FakeClient([]), case_id="water-quality", review_date="2026-11-20")
        self.rules = self.agent.dispatch("get_review_rules", {})
        for document_id in self.agent.documents:
            self.agent.dispatch("read_document", {"document_id": document_id})

    def test_future_claim_does_not_become_overdue_and_completed_is_unverified(self):
        document_id = self.rules["progress_document"]
        self.agent.dispatch("record_progress", {"items": [
            {"id": "M1", "claim": "completed", "document_id": document_id, "quote": "我已完成监测点位方案。"},
            {"id": "M2", "claim": "incomplete", "document_id": document_id, "quote": "仪器校准记录尚未提交。"},
            {"id": "M3", "claim": "incomplete", "document_id": document_id, "quote": "三点位数据采集尚未开始。"},
            {"id": "M4", "claim": "unknown"},
        ]})
        rows = self.agent.progress
        self.assertFalse(rows["M1"]["verified"])
        self.assertIn("完成情况待核验", rows["M1"]["conclusion"])
        self.assertIn("需跟进", rows["M2"]["conclusion"])
        self.assertEqual(rows["M3"]["conclusion"], "尚未到期，按计划后续核查")
        self.assertEqual(rows["M4"]["conclusion"], rows["M3"]["conclusion"])

    def test_task_book_baseline_and_due_today(self):
        self.assertIn("仪器校准", self.rules["milestones"][1]["requirement"])
        first = Agent(client=FakeClient([]), review_date="2026-11-20")
        self.assertIn("核心功能", first.milestones[2]["requirement"])
        self.assertEqual(first.milestones[-1]["timing"], "today")
        evidence = {"document_id": self.rules["progress_document"], "quote": "三点位数据采集尚未开始。"}
        with self.assertRaisesRegex(ValueError, "本案例实际要求"):
            self.agent.dispatch("record_check", {"rule_id": "R1", "status": "待确认", "analysis": "人工复核", "suggestion": "人工复核", "evidence": [evidence]})

    def test_claim_cannot_be_verified_or_sourced_from_task_book(self):
        with self.assertRaises(ValueError):
            self.agent.dispatch("record_progress", {"items": [{"id": "M1", "claim": "verified"}]})
        with self.assertRaisesRegex(ValueError, "阶段进度"):
            self.agent.dispatch("record_progress", {"items": [{"id": "M1", "claim": "completed", "document_id": self.rules["task_book"], "quote": "完成监测点位方案"}]})
        self.assertEqual(self.agent.progress, {})

    def test_report_summary_cannot_promote_a_stage_claim(self):
        book = self.rules["task_book"]
        check = {"status": "待确认", "analysis": "人工复核", "suggestion": "人工复核",
                 "evidence": [{"document_id": book, "quote": "题目：城市河道水质监测与分析。"}]}
        for rule_id in ("R1", "R2", "R3", "R5"):
            self.agent.dispatch("record_check", {**check, "rule_id": rule_id})
        items = [{"id": row["id"], "claim": "unknown"} for row in self.rules["milestones"]]
        items[0] = {"id": "M1", "claim": "completed", "document_id": self.rules["progress_document"],
                    "quote": "我已完成监测点位方案。"}
        self.agent.dispatch("record_progress", {"items": items})
        with tempfile.TemporaryDirectory() as directory:
            self.agent.run_dir = Path(directory)
            self.agent.dispatch("save_review", {"summary": "点位方案已核验完成。", "findings": []})
            report = (self.agent.run_dir / "report.md").read_text(encoding="utf-8")
        self.assertNotIn("点位方案已核验完成", report)
        self.assertIn("阶段声明：学生声明已完成", report)
        self.assertIn("交付物核验：未验证", report)


if __name__ == "__main__":
    unittest.main()
