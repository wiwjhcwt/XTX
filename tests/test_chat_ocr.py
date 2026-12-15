from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import Agent
from chat_analysis import guard_identity_prose
from api_example import multipart
from chat_ocr import ChatScreenshot, OcrUnavailable, chat_findings, extract_chat, read_screenshot
from review_api import read_submission


def region(text, x0, y0, x1, confidence=0.99, height=24):
    return {"text": text, "confidence": confidence, "box": [x0, y0, x1, y0 + height]}


class ChatStructureTests(unittest.TestCase):
    def setUp(self):
        self.image = ChatScreenshot("样张.png", b"fixture", "PNG", 860, 800)

    def extract(self, *items):
        return extract_chat("chat-001", self.image, 860, 800, items)

    def test_explicit_identity_time_and_sender_resolve_without_inventing_dates(self):
        result = self.extract(region("学生姓名：周宁", 360, 29, 500),
                              region("11月21日", 375, 122, 495),
                              region("09:42 导师：请说明如何检测冲突？", 98, 221, 455),
                              region("学生：我已补充测试用例。", 470, 322, 760))
        header = result["header_regions"][0]
        self.assertEqual((header["kind"], header["display_name"]), ("name_as_shown", "周宁"))
        self.assertEqual(result["identity_status"], "unconfirmed")
        self.assertEqual(result["identity_clues"], [])
        self.assertEqual([item["time_text"] for item in result["time_markers"]], ["11月21日"])
        mentor, student = result["messages"]
        self.assertEqual((mentor["text"], mentor["time_text"], mentor["direction"]),
                         ("请说明如何检测冲突？", "09:42", "left"))
        self.assertIn("mentor_question", mentor["categories"])
        self.assertIsNone(student["time_text"])
        self.assertIn("claimed_work", student["categories"])
        findings = list(chat_findings(result))
        self.assertEqual([item["finding_type"] for item in findings], ["mentor_guidance", "student_feedback"])
        self.assertEqual(findings[0]["evidence"][0]["locations"][0]["box"], mentor["box"])

    def test_nickname_and_low_confidence_are_separate_uncertainties(self):
        result = self.extract(region("昵称：纸飞机", 355, 31, 506),
                              region("可能遇到报错。", 552, 242, 760, 0.63))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["header_regions"][0]["kind"], "nickname")
        self.assertEqual(result["identity_clues"], [])
        message = result["messages"][0]
        self.assertEqual((message["speaker_role"], message["ocr_status"], message["categories"]), ("unknown", "uncertain", []))
        self.assertEqual(list(chat_findings(result))[0]["finding_type"], "needs_verification")
        self.assertEqual(self.extract()["status"], "unreadable")
        self.assertEqual(self.extract()["identity_status"], "unrecognized")

    def test_title_only_is_context_and_directions_do_not_assign_roles(self):
        result = self.extract(region("云桥", 400, 20, 460), region("收到。", 70, 220, 180),
                              region("我会查看。", 590, 330, 790))
        self.assertEqual(result["header_regions"][0]["display_name"], "云桥")
        self.assertEqual(result["identity_clues"], [])
        self.assertEqual(result["identity_status"], "unconfirmed")
        self.assertEqual([item["speaker_role"] for item in result["messages"]], ["unknown", "unknown"])
        with self.assertRaisesRegex(ValueError, "角色"):
            guard_identity_prose("学生名叫云桥。", result, result["messages"][0])

    def test_group_sender_labels_keep_separate_boxes_and_unknown_roles(self):
        result = self.extract(region("群名：设计讨论组", 325, 18, 550),
                              region("青禾", 80, 145, 135), region("建议补测试。", 80, 178, 255),
                              region("白鹭", 80, 246, 135), region("已整理记录。", 80, 278, 255),
                              region("云桥", 729, 348, 789), region("准备复测。", 610, 381, 789))
        self.assertEqual(result["header_regions"][0]["kind"], "group_title")
        self.assertEqual(result["identity_clues"], [])
        first, second, third = result["messages"]
        self.assertEqual([item["sender_display"]["display_name"] for item in (first, second, third)], ["青禾", "白鹭", "云桥"])
        self.assertTrue(all(item["speaker_role"] == "unknown" for item in result["messages"]))
        self.assertEqual(first["sender_display"]["box"], [80, 145, 135, 169])
        self.assertEqual(first["box"], [80, 178, 255, 202])

    def test_third_person_is_a_body_mention_and_self_report_is_unconfirmed(self):
        result = self.extract(region("导师：请让周宁同学补交记录。", 80, 160, 440),
                              region("学生：我叫林可。", 560, 290, 790))
        first, second = result["messages"]
        self.assertEqual(first["name_mentions"][0]["value"], "周宁")
        self.assertEqual(first["ocr_text"], "导师：请让周宁同学补交记录。")
        self.assertNotIn("sender_display", first)
        self.assertEqual([(c["value"], c["message_id"], c["status"]) for c in result["identity_clues"]],
                         [("林可", second["message_id"], "unconfirmed")])
        with self.assertRaisesRegex(ValueError, "随原文"):
            guard_identity_prose("发言人周宁要求补交记录。", result, first)
        guard_identity_prose("导师要求让周宁同学补交记录。", result, first)
        guard_identity_prose("导师要求被提及人员补交记录。", result, first)

    def test_role_dependent_model_categories_require_visible_role(self):
        agent = Agent(word_documents={"chat-001": self.image}, emit=lambda _: None)
        agent.chat_results = [self.extract(region("小组（8）", 360, 18, 470),
                                          region("建议先补测试。", 80, 230, 290))]
        agent.dispatch("get_review_rules", {})
        agent.dispatch("read_chat_messages", {"document_id": "chat-001"})
        _, tools = agent.content_review_setup()
        schema = next(tool["function"]["parameters"] for tool in agent.content_step_tools(tools)
                      if tool["function"]["name"] == "record_chat_finding")
        self.assertEqual(agent.chat_results[0]["header_regions"][0]["kind"], "group_title")
        self.assertIn("needs_verification", schema["properties"]["category"]["enum"])
        self.assertNotIn("progress_clue", schema["properties"]["category"]["enum"])

    def test_wrapped_lines_keep_their_source_regions(self):
        result = self.extract(region("导师：请提交测试记录。", 90, 220, 330),
                              region("包括失败的请求。", 93, 248, 285),
                              region("学生：我已补充记录。", 530, 360, 760))
        self.assertEqual(len(result["messages"]), 2)
        first = result["messages"][0]
        self.assertEqual(first["text"], "请提交测试记录。\n包括失败的请求。")
        self.assertEqual(len(first["regions"]), 2)

    def test_image_only_run_saves_original_and_marks_unavailable_ocr(self):
        with tempfile.TemporaryDirectory() as temp:
            client = Mock()
            agent = Agent(client=client, word_documents={"chat-001": self.image},
                          output_dir=temp, emit=lambda _: None)
            with patch("agent.recognize", side_effect=OcrUnavailable("本机 OCR 未安装。")):
                run = agent.run()
            client.complete.assert_not_called()
            self.assertEqual((run / "materials" / "chat-001.png").read_bytes(), self.image.original)
            report = json.loads((run / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["chat_screenshots"][0]["status"], "unavailable")
            self.assertEqual(report["artifact_verification"], "not_verified")
            self.assertEqual(agent.material_manifest[0]["material_type"], "chat_screenshot")


class ImageUploadTests(unittest.TestCase):
    def setUp(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Optional OCR dependencies not installed")
        self.image = Image.new("RGB", (32, 32), "white")
        self.addCleanup(self.image.close)

    def picture(self, kind):
        buffer = BytesIO()
        self.image.save(buffer, format=kind)
        return buffer.getvalue()

    def test_actual_format_and_complete_image_are_checked(self):
        for kind, name in (("PNG", "样张.png"), ("JPEG", "样张.jpg"), ("JPEG", "样张.jpeg")):
            with self.subTest(name=name):
                data = self.picture(kind)
                self.assertEqual(read_screenshot(data, name).format, kind)
                with self.assertRaises(ValueError):
                    read_screenshot(data[:len(data) // 2], name)
        with self.assertRaises(ValueError):
            read_screenshot(self.picture("JPEG"), "假图.png")

    def test_mixed_upload_keeps_doc_roles_and_independent_image_ids(self):
        from email.message import Message
        sample = next((Path(__file__).resolve().parents[1] / "samples/docx").glob("*开题报告.docx"))
        png = self.picture("PNG")
        media, data = multipart({"roles": '[null,"proposal",null]'},
                                [("重复.png", png), (sample.name, sample.read_bytes()), ("重复.png", png)])
        headers = Message()
        headers["Content-Type"] = media
        headers["Content-Length"] = str(len(data))
        handler = Mock(headers=headers, rfile=BytesIO(data))
        _, _, materials = read_submission(handler)
        self.assertEqual(list(materials), ["开题报告.docx", "chat-001", "chat-002"])
        self.assertEqual(materials["开题报告.docx"].role, "proposal")
        self.assertEqual(materials["chat-002"].name, "重复.png")
