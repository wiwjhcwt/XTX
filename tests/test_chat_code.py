from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import Agent, ModelToolValidationError, validate
from chat_ocr import ChatScreenshot, extract_chat
from code_zip import read_code_archive
from test_code_zip import make_zip


PATH = "src/booking.py"
IMPL = "def overlaps(start, end, old_start, old_end):\n    return start < old_end and end > old_start\n"
STUB = "def overlaps(start, end, old_start, old_end):\n    raise NotImplementedError('pending')\n"
SHOT = ChatScreenshot("模拟对话.png", b"test screenshot", "PNG", 640, 480)


class ChatCodeTests(unittest.TestCase):
    def setup_agent(self, source=IMPL, statement="学生：我已实现预约冲突检测。", *, zip_only=False, chat_only=False):
        uploads = {} if zip_only else {"chat-001": SHOT}
        if not chat_only:
            files = make_zip((PATH, source), ("tests/test_booking.py", "assert overlaps(9, 11, 10, 12)\n"))
            uploads["code-001"] = read_code_archive(files, "模拟预约.zip")
        agent = Agent(word_documents=uploads, emit=lambda _: None)
        if not zip_only:
            agent.chat_results = [extract_chat("chat-001", SHOT, 640, 480, [
                {"text": statement, "confidence": 0.99, "box": [300, 180, 590, 209]},
            ])]
        agent.dispatch("get_review_rules", {})
        if not zip_only:
            agent.dispatch("read_chat_messages", {"document_id": "chat-001"})
            agent.dispatch("record_chat_finding", {
                "title": "截图中的功能线索", "analysis": "这条消息提及预约冲突检测。",
                "category": "progress_clue" if statement.startswith("学生") else "needs_verification",
                "chat_refs": [{"document_id": "chat-001", "message_id": "M01"}],
            })
        if not chat_only:
            agent.dispatch("list_code_files", {"document_id": "code-001"})
            for path in (PATH, "tests/test_booking.py"):
                agent.dispatch("read_code_lines", {"document_id": "code-001", "path": path})
            agent.dispatch("record_code_finding", {
                "document_id": "code-001", "title": "预约冲突模块", "analysis": "静态检查对应方法。",
                "status": "placeholder" if source == STUB else "implemented",
                "references": [{"path": PATH, "start_line": 1, "end_line": 2}],
            })
        return agent

    def make_item(self, outcome="implementation", **overrides):
        item = {"title": "预约冲突检测", "analysis": "对应方法 overlaps 比较预约区间。",
                "chat_ref": {"document_id": "chat-001", "message_id": "M01"}, "outcome": outcome, "symbol": ""}
        if outcome in {"implementation", "partial", "placeholder"}:
            item.update(symbol="overlaps", code_refs=[
                {"document_id": "code-001", "path": PATH, "start_line": 1, "end_line": 2}])
        return {**item, **overrides}

    def test_consistency_requires_both_materials_with_canonical_evidence(self):
        agent = self.setup_agent()
        self.assertEqual(agent.pending_chat_code(), [("chat-001", "M01")])
        with self.assertRaisesRegex(ValueError, "交叉|核对"):
            agent.save_content_review()
        response = agent.dispatch("record_chat_code_crosscheck", self.make_item())
        row = agent.chat_code_findings[0]
        self.assertEqual(response["relation"], "consistent")
        self.assertEqual(response["pending"], [])
        self.assertEqual(row["artifact_verification"], "not_verified")
        chat, code = row["evidence"]
        self.assertEqual(chat["quote"], "学生：我已实现预约冲突检测。")
        self.assertEqual(chat["locations"][0]["box"], [300, 180, 590, 209])
        self.assertEqual(code["quote"], IMPL.rstrip())
        self.assertEqual(code["locations"], ["src/booking.py:1-2"])

    def test_scoped_tool_rejects_external_quotes_and_reuses_exact_code(self):
        agent = self.setup_agent()
        item = self.make_item(analysis="符合‘重叠时拒绝预约，紧邻时段允许预约’的设计要求。")
        with self.assertRaisesRegex(ValueError, "引号"):
            agent.dispatch("record_chat_code_crosscheck", item)
        _, tools = agent.content_review_setup()
        messages, focused = agent.scoped_evidence_request("record_chat_code_crosscheck", tools,
                                                          chat_ref=item["chat_ref"])
        self.assertNotIn("list_code_files", {tool["function"]["name"] for tool in focused})
        self.assertIn("tests/test_booking.py", messages[-1]["content"])
        schema = next(tool["function"]["parameters"] for tool in focused
                      if tool["function"]["name"] == "record_chat_code_crosscheck")
        self.assertNotIn("重叠时拒绝预约", messages[-1]["content"])
        with self.assertRaises(ValueError):
            validate(item, schema)
        item.pop("analysis")
        validate(item, schema)
        agent.dispatch("record_chat_code_crosscheck", item)
        finding = agent.chat_code_findings[-1]
        self.assertEqual(finding["evidence"][1]["quote"], IMPL.rstrip())
        self.assertEqual(finding["artifact_verification"], "not_verified")

    def test_invalid_scoped_calls_stop_before_saving(self):
        import json

        agent = self.setup_agent()
        arguments = json.dumps(self.make_item())
        reply = {"role": "assistant", "tool_calls": [{"id": "bad", "function": {
            "name": "record_chat_code_crosscheck", "arguments": arguments}}]}
        with TemporaryDirectory() as directory:
            agent.output_dir = Path(directory)
            with patch.object(agent, "extract_chat_materials"), patch.object(agent.client, "complete",
                    return_value=(reply, {})) as complete:
                with self.assertRaisesRegex(ModelToolValidationError, "record_chat_code_crosscheck"):
                    agent.run()
            self.assertEqual(complete.call_count, 3)
            self.assertIsNone(agent.report)

    def test_stub_contradicts_completion_and_cannot_support_implementation(self):
        agent = self.setup_agent(STUB)
        with self.assertRaisesRegex(ValueError, "业务语句"):
            agent.dispatch("record_chat_code_crosscheck", self.make_item())
        reference = self.make_item("placeholder")
        response = agent.dispatch("record_chat_code_crosscheck", {**reference, "outcome": "insufficient",
            "title": "预约冲突检测已完成", "analysis": "overlaps 直接抛出未实现异常。"})
        self.assertEqual(response["relation"], "inconsistent")
        self.assertEqual(agent.chat_code_findings[0]["outcome"], "placeholder")
        self.assertTrue(agent.chat_code_findings[0]["title"].startswith("消息自述："))
        self.assertIn("本次代码证据不一致", agent.chat_code_findings[0]["conclusion"])

    def test_unmatched_and_insufficient_never_require_unrelated_evidence(self):
        unmatched = self.setup_agent(statement="学生：录音转写功能已完成。")
        with self.assertRaisesRegex(ValueError, "无法对应"):
            unmatched.dispatch("record_chat_code_crosscheck", self.make_item(
                "unmatched", code_refs=self.make_item()["code_refs"]))
        for outcome in ("unmatched", "insufficient"):
            with self.subTest(outcome=outcome):
                agent = self.setup_agent(statement="学生：录音转写功能已完成。")
                agent.dispatch("record_chat_code_crosscheck", self.make_item(
                    outcome, title="录音转写", analysis="已读代码只涉及预约，缺少与录音转写对应的依据。"))
                row = agent.chat_code_findings[0]
                self.assertEqual(row["relation"], outcome)
                self.assertEqual([ev["kind"] for ev in row["evidence"]], ["chat_ocr"])

    def test_rejects_unread_bad_symbol_test_only_and_runtime_claims(self):
        agent = self.setup_agent()
        for overrides in (
            {"symbol": "verifyPickupCode"},
            {"analysis": "经实测已解决。"},
            {"analysis": "“从未出现的原文”"},
            {"chat_ref": {"document_id": "chat-001", "message_id": "M99"}},
            {"code_refs": [{"document_id": "code-001", "path": PATH, "start_line": 1, "end_line": 10}]},
            {"code_refs": [{"document_id": "code-001", "path": "tests/test_booking.py", "start_line": 1, "end_line": 1}]},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                agent.dispatch("record_chat_code_crosscheck", self.make_item(**overrides))

    def test_mentor_technical_question_and_partial_claim_have_distinct_relations(self):
        mentor = self.setup_agent(statement="导师：请说明如何检测预约冲突？")
        self.assertEqual(mentor.dispatch("record_chat_code_crosscheck", self.make_item())["relation"], "related_only")
        student = self.setup_agent()
        result = student.dispatch("record_chat_code_crosscheck", self.make_item(
            "partial", analysis="overlaps 有区间比较，未见从存储查询既有预约的处理。"))
        self.assertEqual(result["relation"], "partial")
        unknown = self.setup_agent(statement="我已实现预约冲突检测。")
        with self.assertRaisesRegex(ValueError, "角色不明"):
            unknown.dispatch("record_chat_code_crosscheck", self.make_item(
                analysis="学生声称实现预约冲突检测。"))
        unknown.dispatch("record_chat_code_crosscheck", self.make_item())
        self.assertEqual(unknown.chat_code_findings[0]["evidence"][0]["speaker_role"], "unknown")

    def test_absent_material_disables_crosscheck(self):
        for inputs in ({"chat_only": True}, {"zip_only": True}):
            agent = self.setup_agent(**inputs)
            self.assertEqual(agent.pending_chat_code(), [])
            with self.assertRaisesRegex(ValueError, "未允许"):
                agent.dispatch("record_chat_code_crosscheck", self.make_item())

    def test_model_error_at_save_only_finalizes_already_validated_findings(self):
        for recorded in (False, True):
            agent = self.setup_agent()
            if recorded:
                agent.dispatch("record_chat_code_crosscheck", self.make_item())
            with TemporaryDirectory() as directory, patch.object(agent, "extract_chat_materials"), \
                    patch.object(agent.client, "complete", side_effect=RuntimeError("model unavailable")):
                agent.output_dir = Path(directory)
                if recorded:
                    run = agent.run()
                    self.assertTrue((run / "report.json").exists())
                    self.assertIn("review_finalized_locally", (run / "trace.jsonl").read_text(encoding="utf-8"))
                else:
                    with self.assertRaisesRegex(RuntimeError, "model unavailable"):
                        agent.run()
                    self.assertFalse((agent.run_dir / "report.json").exists())


if __name__ == "__main__":
    unittest.main()
