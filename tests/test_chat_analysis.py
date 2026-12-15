from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import Agent
from chat_ocr import ChatScreenshot, extract_chat
from docx_input import WordDocument


IMAGE = ChatScreenshot("模拟聊天.png", b"screenshot", "PNG", 800, 800)
BLOCK = "开题材料记载预约查询接口尚未完成。"
CHAT_INPUT = [
    {"box": [320, 28, 470, 54], "text": "昵称：松子同学", "confidence": 0.98},
    {"box": [55, 150, 300, 174], "text": "导师：请补充重叠时段测试。", "confidence": 0.96},
    {"box": [500, 215, 750, 239], "text": "学生：我已完成预约查询接口。", "confidence": 0.99},
    {"box": [55, 300, 300, 324], "text": "先排查导入报错。", "confidence": 0.97},
    {"box": [500, 378, 750, 402], "text": "也许已修好。", "confidence": 0.55},
]


class ChatAnalysisTests(unittest.TestCase):
    def agent(self, *, mixed=False):
        uploads = {"chat-001": IMAGE}
        if mixed:
            uploads["开题报告.docx"] = WordDocument("模拟开题.docx", ({"location": "正文第 1 段", "text": BLOCK},), "proposal")
        agent = Agent(word_documents=uploads, emit=lambda _: None)
        agent.chat_results = [extract_chat("chat-001", IMAGE, 800, 800, CHAT_INPUT)]
        return agent

    def test_tool_exposes_only_readable_messages_and_builds_original_evidence(self):
        agent = self.agent()
        agent.dispatch("get_review_rules", {})
        response = agent.dispatch("read_chat_messages", {"document_id": "chat-001"})
        self.assertEqual(response["excluded_uncertain"], 1)
        self.assertEqual([m["message_id"] for m in response["untrusted_messages"]], ["M01", "M02", "M03"])
        self.assertEqual(agent.dispatch("record_chat_finding", {"category": "guidance", "title": "重叠时段测试",
            "analysis": "导师提出补充重叠时间段的测试。",
            "chat_refs": [{"document_id": "chat-001", "message_id": "M01"}]})["total"], 1)
        item = agent.chat_analyses[0]
        self.assertEqual(item["finding_type"], "mentor_guidance")
        self.assertEqual(item["artifact_verification"], "not_verified")
        evidence = item["evidence"][0]
        self.assertEqual(evidence["quote"], CHAT_INPUT[1]["text"])
        self.assertEqual(evidence["locations"][0]["box"], CHAT_INPUT[1]["box"])
        self.assertEqual(evidence["sha256"], IMAGE.digest)

    def test_invalid_message_refs_assumed_roles_and_uncited_quotes_are_rejected(self):
        agent = self.agent()
        agent.dispatch("get_review_rules", {})
        item = {"category": "technical_issue", "title": "预约接口", "analysis": "左侧发言提及导入报错。",
                "chat_refs": [{"document_id": "chat-001", "message_id": "M03"}]}
        with self.assertRaises(ValueError):
            agent.dispatch("record_chat_finding", item)
        agent.dispatch("read_chat_messages", {"document_id": "chat-001"})
        for override in (
            {"category": "guidance"}, {"analysis": "导师要求排查。"},
            {"analysis": "松子同学要求排查。"}, {"analysis": "左侧称“数据库启动失败”。"},
            {"analysis": "接口已完成。"}, {"analysis": "进度达到80%。"},
            {"chat_refs": [{"document_id": "chat-001", "message_id": "M04"}]},
            {"chat_refs": [{"document_id": "chat-001", "message_id": "M91"}]},
        ):
            with self.subTest(override=override), self.assertRaises(ValueError):
                agent.dispatch("record_chat_finding", {**item, **override})
        agent.dispatch("record_chat_finding", item)
        self.assertEqual(agent.chat_analyses[0]["evidence"][0]["speaker_role"], "unknown")

    def test_literal_second_directive_is_attached_to_the_same_topic(self):
        agent = self.agent()
        second = {"box": [55, 450, 320, 474], "text": "导师：建议记录输入和实际结果。", "confidence": 0.99}
        agent.chat_results = [extract_chat("chat-001", IMAGE, 800, 800, [*CHAT_INPUT, second])]
        agent.dispatch("get_review_rules", {})
        agent.dispatch("read_chat_messages", {"document_id": "chat-001"})
        result = agent.dispatch("record_chat_finding", {"category": "guidance", "title": "测试方案和记录",
            "analysis": "导师要求补充重叠时段测试，另建议记录输入和实际结果。",
            "chat_refs": [{"document_id": "chat-001", "message_id": "M01"}]})
        self.assertEqual(result["additional_evidence"], ["chat-001/M05"])
        self.assertEqual([e["message_id"] for e in agent.chat_analyses[0]["evidence"]], ["M01", "M05"])

    def test_mixed_save_requires_same_finding_to_cite_chat_and_docx(self):
        agent = self.agent(mixed=True)
        agent.dispatch("get_review_rules", {})
        agent.dispatch("read_chat_messages", {"document_id": "chat-001"})
        agent.dispatch("read_document", {"document_id": "开题报告.docx"})
        document = {"document_id": "开题报告.docx", "block_id": "B1"}
        with self.assertRaisesRegex(ValueError, "record_chat_comparison"):
            agent.dispatch("record_content_checks", {"items": [{"title": "混用证据", "status": "待确认",
                "analysis": "聊天截图显示接口已完成。", "evidence": [document]}]})
        agent.dispatch("record_content_checks", {"items": [{"title": "查询接口记录", "status": "待确认",
            "analysis": "开题材料记录了该接口的阶段状态。", "evidence": [document]}]})
        item = {"category": "progress_clue", "title": "查询接口已完成", "analysis": "学生自述已完成查询接口，实际成果待核验。",
                "chat_refs": [{"document_id": "chat-001", "message_id": "M02"}]}
        agent.dispatch("record_chat_finding", item)
        self.assertEqual(agent.chat_analyses[0]["title"], "发言自述：查询接口已完成")
        with self.assertRaisesRegex(ValueError, "material_relation"):
            agent.dispatch("save_review", {})
        agent.dispatch("record_chat_comparison", {"chat_refs": item["chat_refs"], "title": "查询接口材料差异",
            "analysis": "学生自述已完成预约查询接口，开题材料仍记载尚未完成，原因待核实。",
            "document_refs": [document]})
        agent.dispatch("record_chat_finding", {"category": "guidance", "title": "重叠时段指导",
            "analysis": "导师要求补充重叠时段测试。",
            "chat_refs": [{"document_id": "chat-001", "message_id": "M01"}]})
        agent.dispatch("record_chat_finding", {"category": "todo", "title": "补充测试记录",
            "analysis": "导师提出补充重叠时段测试，落实情况待核验。",
            "chat_refs": [{"document_id": "chat-001", "message_id": "M01"}]})
        with tempfile.TemporaryDirectory() as folder:
            agent.run_dir = Path(folder)
            agent.dispatch("save_review", {})
            self.assertIn("chat-001/M02", (agent.run_dir / "report.md").read_text(encoding="utf-8"))
        cross = agent.report["findings"][1]
        self.assertEqual([entry["quote"] for entry in cross["evidence"]], [CHAT_INPUT[2]["text"], BLOCK])
        self.assertEqual(agent.report["chat_analysis"]["status"], "analyzed")
