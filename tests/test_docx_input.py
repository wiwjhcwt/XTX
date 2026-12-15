import base64
from functools import partial
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock
import urllib.error
import urllib.request
from io import BytesIO
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import Agent as ContentAgent
from docx_input import MAX_XML_BYTES, ROLES, WordDocument, classify_word, parse_uploads, read_word
from progress import dated_action, progress_lines
from server import ReviewService, make_server

SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "docx"
Agent = partial(ContentAgent, _legacy=True)


def uploads():
    return [{"role": role, "name": path.name, "content": base64.b64encode(path.read_bytes()).decode()}
            for role, name in ROLES.items() for path in [SAMPLES / f"实验室仪器预约系统{name}"]]


class WordTests(unittest.TestCase):
    def test_agent_reads_body_and_table_in_document_order(self):
        agent = Agent(word_documents=parse_uploads(uploads()), review_date="2026-11-20")
        self.assertEqual(set(agent.documents), set(ROLES.values()))
        result = agent.dispatch("read_document", {"document_id": agent.task_book})
        doc = agent.word_documents[agent.task_book]
        blocks = doc.blocks
        self.assertEqual(doc.name, "实验室仪器预约系统任务书.docx")
        self.assertIn("题目", result["untrusted_document_text"].splitlines()[2])
        self.assertIn("至少15个预约冲突场景", result["untrusted_document_text"])
        block = next(block for block in blocks if "至少15个" in block["text"])
        self.assertEqual(block["location"], "表 1 第 2 行第 2 个单元格 / 第 1 段")
        self.assertEqual(agent.milestones[0]["requirement_locations"], ["表 1 第 3 行第 2 个单元格 / 第 1 段"])
        self.assertEqual(agent.milestones[1]["timing"], "future")

    def test_only_single_word_block_can_be_cited(self):
        agent = Agent(word_documents=parse_uploads(uploads()))
        source = agent.task_book
        evidence = {"document_id": source, "quote": "至少15个预约冲突场景"}
        agent.validate_evidence({"evidence": [evidence]})
        self.assertIn("第 2 行", agent.located_quote(evidence)["locations"][0])
        evidence["quote"] = "验收指标\n自动化测试应覆盖至少15个预约冲突场景。"
        with self.assertRaisesRegex(ValueError, "逐字原文"):
            agent.validate_evidence({"evidence": [evidence]})

    def test_missing_corrupt_and_oversized_parts_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "1 至 10"):
            parse_uploads({})
        files = uploads()
        files[1]["content"] = base64.b64encode(b"not a zip").decode()
        with self.assertRaisesRegex(ValueError, "开题报告.*无法解析"):
            parse_uploads(files)
        target = BytesIO()
        with ZipFile(target, "w", compression=8) as archive:
            archive.writestr("word/document.xml", b"x" * (MAX_XML_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "过大"):
            read_word(target.getvalue(), "大文件.docx")


class WordRouteTests(unittest.TestCase):
    def test_upload_route_reports_missing_roles_without_starting(self):
        service = ReviewService()
        with make_server(0, service) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/start-docx"
                request = urllib.request.Request(url, json.dumps({"review_date": "2026-11-20"}).encode(),
                                                 {"X-Agent-Token": service.token})
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(request)
                with error.exception as response:
                    self.assertEqual(response.code, 400)
                    self.assertIn("1 至 10", json.load(response)["error"])
                self.assertFalse(service.running)
            finally:
                server.shutdown()


class ReportRegressionTests(unittest.TestCase):
    def setUp(self):
        self.agent = Agent(word_documents=parse_uploads(uploads()), review_date="2026-11-21")
        self.agent.dispatch("get_review_rules", {})
        for key in self.agent.documents:
            self.agent.dispatch("read_document", {"document_id": key})
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.agent.run_dir = Path(tmp.name)

    def test_due_day_statement_depends_on_actual_deadlines(self):
        self.agent.dispatch("record_progress", {"items": [{"id": m["id"], "claim": "unknown"} for m in self.agent.milestones]})
        actual = "\n".join(progress_lines(list(self.agent.progress.values()), self.agent.task_book))
        self.assertIn("截止日期均不在审阅日当天", actual)
        self.assertNotIn("今日到期", actual)
        same_day = Agent(word_documents=self.agent.word_documents, review_date="2026-11-27")
        row = same_day.milestones[1]
        matching = "\n".join(progress_lines([{**row, "claim": "unknown", "conclusion": "今日到期"}], same_day.task_book))
        self.assertIn("审阅日有 1 项任务到期", matching)

    def test_r3_plan_discrepancy_is_independent_of_due_date_and_progress_evidence(self):
        task = "2026年11月27日前完成预约冲突检测。"
        plan = "2026年12月03日前完成预约冲突检测。"
        statement = "预约冲突检测尚未开始。"
        change = "预约冲突检测日期曾调整，批准文件待补。"
        deliverable = "预约冲突检测。用例：提交同一仪器的重叠预约。实际结果：接口返回409，原预约保留。"
        listing = "附件清单：预约冲突检测。用例：重叠预约。实际结果：见附件。"
        documents = parse_uploads(uploads())
        proposal = documents["开题报告.docx"]
        documents["开题报告.docx"] = WordDocument(proposal.name, proposal.blocks + (
            {"location": "正文第 6 段", "text": change},), proposal.role)
        documents["附件清单.docx"] = WordDocument("附件清单.docx", ({"location": "正文第 1 段", "text": listing},))
        test_record = WordDocument("测试记录.docx", ({"location": "正文第 1 段", "text": deliverable},))

        for day, timing, direct_evidence, expected in (
            ("21", "future", False, "尚未到期"),
            ("27", "today", False, "今日到期"),
            ("28", "past", False, "已过截止日期，完成情况待核验"),
            ("28", "past", True, "已过截止日期，已有交付物证据，完成情况待核验"),
        ):
            with self.subTest(day=day, direct_evidence=direct_evidence):
                submitted = {**documents, "测试记录.docx": test_record} if direct_evidence else documents
                agent = Agent(word_documents=submitted, review_date=f"2026-11-{day}")
                agent.dispatch("get_review_rules", {})
                for key in agent.documents:
                    agent.dispatch("read_document", {"document_id": key})
                baseline = {"document_id": agent.task_book, "quote": task}
                for rule in ("R1", "R2", "R5"):
                    agent.dispatch("record_check", {"rule_id": rule, "status": "待确认", "analysis": "人工复核",
                                                    "suggestion": "人工复核", "evidence": [baseline]})
                agent.dispatch("record_check", {"rule_id": "R3", "status": "需修改",
                    "analysis": "进度滞后，违反任务书要求，延期有效。", "suggestion": "认定为已经逾期。",
                    "evidence": [baseline] if timing == "today" else
                    [baseline, {"document_id": agent.proposal, "quote": plan}]})
                milestone = next(row for row in agent.milestones if row["requirement"] == task)
                claim = {"id": milestone["id"], "claim": "incomplete", "document_id": agent.progress_document, "quote": statement}
                progress_result = agent.dispatch("record_progress", {"items": [claim, *[
                    {"id": row["id"], "claim": "unknown"} for row in agent.milestones if row != milestone]]})
                self.assertEqual(progress_result.get("deliverables_recorded", []), [milestone["id"]] if direct_evidence else [])
                with tempfile.TemporaryDirectory() as tmp:
                    agent.run_dir = Path(tmp)
                    agent.dispatch("save_review", {"summary": "核查完成", "findings": []})
                    markdown = (agent.run_dir / "report.md").read_text(encoding="utf-8")

                r3 = next(check for check in agent.report["checks"] if check["rule_id"] == "R3")
                self.assertEqual(r3["status"], "需修改")
                for text in ("时间计划不一致", "任务书日期 2026-11-27", "开题报告计划日期 2026-12-03", "待教师核实"):
                    self.assertIn(text, r3["analysis"])
                for text in ("进度滞后", "违反任务书要求", "延期有效", "已经逾期"):
                    self.assertNotIn(text, markdown)
                self.assertEqual([item["quote"] for item in r3["evidence"][:2]], [task, plan])
                self.assertEqual(r3["evidence"][-1]["quote"], change)
                progress = next(row for row in agent.report["progress"] if row["id"] == milestone["id"])
                self.assertEqual(progress["timing"], timing)
                self.assertIn(expected, progress["conclusion"])
                self.assertFalse(progress["verified"])
                self.assertIn(progress["conclusion"], markdown)
                if direct_evidence:
                    self.assertEqual(progress["deliverable_evidence"]["quote"], deliverable)
                    self.assertEqual(progress["deliverable_evidence"]["locations"], ["正文第 1 段"])
                    self.assertIn("交付物证据（测试记录.docx", markdown)
                else:
                    self.assertNotIn("deliverable_evidence", progress)

    def test_date_parser_distinguishes_plan_dates_from_actual_claims(self):
        parsed = dated_action("计划于2026-12-03完成预约冲突检测。", planned=True)
        self.assertEqual((parsed[0].isoformat(), parsed[1]), ("2026-12-03", "预约冲突检测"))
        self.assertIsNone(dated_action("已在2026年11月27日前完成预约冲突检测。", planned=True))
        self.assertIsNone(dated_action("2026年11月31日前完成预约冲突检测。"))
        self.assertIsNone(dated_action("预约冲突检测从2026年11月27日改至2026年12月03日。", planned=True))

    def test_report_bounds_r2_and_r5_even_if_model_overstates(self):
        def evidence(book, proposal=None):
            result = [{"document_id": self.agent.task_book, "quote": book}]
            if proposal:
                result.append({"document_id": self.agent.proposal, "quote": proposal})
            return result

        for rule in ("R1", "R3"):
            self.agent.dispatch("record_check", {"rule_id": rule, "status": "待确认", "analysis": "人工复核", "suggestion": "人工复核",
                                                  "evidence": evidence("题目：实验室仪器预约系统的设计与实现。")})
        overstated_r2 = {"rule_id": "R2", "status": "需修改", "analysis": "已经验收不达标。", "suggestion": "否则验收不达标",
                        "evidence": evidence("自动化测试应覆盖至少15个预约冲突场景。", "计划测试5个预约冲突场景。")}
        overstated_r5 = {"rule_id": "R5", "status": "通过", "analysis": "阶段进度也声明使用合成数据。", "suggestion": "三个文件均已核实。",
                        "evidence": evidence("只用虚构账号和模拟预约数据。", "使用虚构账号和模拟预约数据。")}
        for check in (overstated_r2, overstated_r5):
            with self.assertRaisesRegex(ValueError, "同时引用任务书和开题报告"):
                self.agent.dispatch("record_check", {**check, "evidence": check["evidence"][:1]})
            self.agent.dispatch("record_check", check)
        self.agent.dispatch("record_progress", {"items": [{"id": m["id"], "claim": "unknown"} for m in self.agent.milestones]})
        self.agent.dispatch("save_review", {"summary": "核查完成", "findings": []})
        for filename in ("report.md", "report.json"):
            report = (self.agent.run_dir / filename).read_text(encoding="utf-8")
            self.assertNotIn("验收不达标", report)
            self.assertNotIn("阶段进度也声明使用合成数据", report)
            self.assertIn("当前计划数量低于任务书要求", report)
            self.assertIn("计划测试5个预约冲突场景", report)
            self.assertIn("本项未引用阶段进度材料作为数据来源依据", report)

    def test_r2_quantity_remediation_with_incomplete_and_complete_test_plans(self):
        task_quote = "自动化测试应覆盖至少15个预约冲突场景。"
        first_plan = "计划测试5个预约冲突场景。"
        second_plan = "计划测试15个预约冲突场景。"
        details = ("测试方案：分别为三台模拟仪器预置一条10:00至11:00的已批准预约。"
                   "对每台仪器分别提交09:30至10:30、10:15至10:45、10:30至11:30、"
                   "09:30至11:30、10:00至11:00的预约申请，共15个场景。"
                   "逐条断言提交被拒绝、响应指出时段冲突、原预约保持不变。")
        store = Mock()
        store.query.return_value = []

        def review(plan, *, incomplete=False, has_details=False):
            files = uploads()
            if plan != first_plan:
                proposal = next(upload for upload in files if upload["role"] == "proposal")
                patched = BytesIO()
                with ZipFile(BytesIO(base64.b64decode(proposal["content"]))) as source, ZipFile(patched, "w") as target:
                    for entry in source.infolist():
                        data = source.read(entry)
                        if entry.filename == "word/document.xml":
                            self.assertIn(first_plan.encode(), data)
                            data = data.replace(first_plan.encode(), (plan + (details if has_details else "")).encode())
                        target.writestr(entry, data)
                proposal["content"] = base64.b64encode(patched.getvalue()).decode()

            agent = Agent(word_documents=parse_uploads(files), review_date="2026-11-21", project_id="R2-DEMO",
                          history_store=store)
            agent.dispatch("read_project_history", {})
            agent.dispatch("get_review_rules", {})
            for key in agent.documents:
                agent.dispatch("read_document", {"document_id": key})
            agent.dispatch("record_progress", {"items": [{"id": m["id"], "claim": "unknown"} for m in agent.milestones]})

            for rule in ("R1", "R3", "R5"):
                agent.dispatch("record_check", {"rule_id": rule, "status": "待确认", "analysis": "人工复核",
                    "suggestion": "人工复核", "evidence": [{"document_id": agent.task_book, "quote": task_quote}]})
            evidence = [{"document_id": agent.task_book, "quote": task_quote},
                        {"document_id": agent.proposal, "quote": plan}]
            if has_details:
                evidence.append({"document_id": agent.proposal, "quote": details})
            agent.dispatch("record_check", {"rule_id": "R2", "status": "通过" if has_details else "需修改",
                "analysis": "测试方案尚不具体。" if incomplete else "核对开题报告测试计划。",
                "suggestion": "根据本轮材料复核。", "evidence": evidence, "test_plan_incomplete": incomplete,
                "history_status": "still_present"})

            with tempfile.TemporaryDirectory() as tmp:
                agent.run_dir = Path(tmp)
                agent.dispatch("save_review", {"summary": "核查完成", "findings": []})
                return (json.loads((agent.run_dir / "report.json").read_text(encoding="utf-8")),
                        (agent.run_dir / "report.md").read_text(encoding="utf-8"))

        first, _ = review(first_plan, incomplete=True)
        first_r2 = next(check for check in first["checks"] if check["rule_id"] == "R2")
        self.assertEqual(first["history"]["status"], "first_review")
        self.assertEqual(first_r2["status"], "需修改")
        self.assertIn("当前计划数量低于任务书要求", first_r2["analysis"])
        store.query.return_value = [{"project_id": "R2-DEMO", "review_id": "round-1", "review_date": "2026-11-20",
                                     "review_status": "completed", "result": first}]

        for incomplete, status in ((True, "需修改"), (False, "通过")):
            with self.subTest(incomplete=incomplete):
                current, markdown = review(second_plan, incomplete=incomplete, has_details=not incomplete)
                r2 = next(check for check in current["checks"] if check["rule_id"] == "R2")
                history = next(item for item in current["history"]["comparisons"] if item["rule_id"] == "R2")
                self.assertEqual(r2["status"], status)
                self.assertEqual(history["comparison_status"], "evidence_of_fix")
                self.assertEqual(history["current_evidence"][1]["quote"], second_plan)
                self.assertIn("当前计划数量已满足该要求", r2["analysis"])
                self.assertNotIn("数量低于", r2["analysis"])
                self.assertEqual("测试方案尚需细化" in r2["analysis"], incomplete)
                current_r2 = markdown.split("### R2 目标与验收指标", 1)[1].split("### R3", 1)[0]
                self.assertIn(r2["analysis"], current_r2)
                self.assertIn("### R2 有整改证据", markdown)


class BatchClassificationTests(unittest.TestCase):
    def test_unknown_filename_uses_title_or_content_and_ambiguity_stays_open(self):
        proposal = parse_uploads(uploads())["开题报告.docx"]
        self.assertEqual(classify_word(WordDocument("A2026-02.docx", proposal.blocks))[0], "proposal")
        self.assertEqual(classify_word(WordDocument("进度报告-误命名.docx", proposal.blocks))[0], "proposal")
        blocks = ({"location": "正文第 1 段", "text": "项目甲"},
                  {"location": "正文第 2 段", "text": "已完成工作：预约页面。下一阶段计划：联调。"})
        self.assertEqual(classify_word(WordDocument("B17.docx", blocks))[0], "progress")
        self.assertEqual(classify_word(WordDocument("B17.docx", blocks[:1]))[0], "other")

    def test_duplicate_task_books_and_manual_role_are_preserved(self):
        task = uploads()[0]
        duplicate = {**task, "name": "同名副本.docx"}
        override = {**task, "role": "other"}
        agent = Agent(word_documents=parse_uploads([task, duplicate, override]), review_date="2026-11-21")
        self.assertEqual(agent.task_books, ["任务书.docx", "任务书-2.docx"])
        self.assertEqual([row["task_document_id"] for row in agent.milestones], ["任务书.docx"] * 2 + ["任务书-2.docx"] * 2)
        self.assertEqual(agent.word_documents["其他材料.docx"].role, "other")
        self.assertEqual(len(agent.dispatch("list_documents", {})["documents"]), 3)

    def test_partial_upload_saves_report_and_does_not_pass_missing_comparisons(self):
        progress = uploads()[2]
        unrelated = {**uploads()[0], "role": "other"}
        agent = Agent(word_documents=parse_uploads([progress, unrelated]), review_date="2026-11-21")
        rules = agent.dispatch("get_review_rules", {})
        self.assertEqual(rules["r4_mode"], "progress_only")
        self.assertEqual(set(rules["already_recorded"]), {"R1", "R2", "R3", "R5"})
        agent.dispatch("read_document", {"document_id": "阶段进度.docx"})
        agent.dispatch("read_document", {"document_id": "其他材料.docx"})
        quote = {"document_id": "阶段进度.docx", "quote": "预约冲突检测尚未开始。"}
        title = {"document_id": "其他材料.docx", "quote": "题目：实验室仪器预约系统的设计与实现。"}
        for rule_id, evidence in (("R2", []), ("R3", [title])):
            agent.dispatch("record_check", {"rule_id": rule_id, "status": "待确认", "analysis": "缺材料。",
                                             "suggestion": "补充材料。", "evidence": evidence})
        with self.assertRaisesRegex(ValueError, "用 record_check"):
            agent.dispatch("record_progress", {"items": []})
        progress_check = {"rule_id": "R4", "status": "待确认", "analysis": "学生自述预约冲突检测尚未开始。",
                          "suggestion": "人工复核", "evidence": [quote]}
        with tempfile.TemporaryDirectory() as directory:
            agent.run_dir = Path(directory)
            with self.assertRaisesRegex(ValueError, "恰好包含"):
                agent.dispatch("save_review", {"summary": "核查完成", "findings": []})
            with self.assertRaisesRegex(ValueError, "阶段进度材料的原文"):
                agent.dispatch("record_check", {**progress_check, "evidence": [title]})
            agent.dispatch("record_check", progress_check)
            agent.dispatch("save_review", {"summary": "核查完成", "findings": []})
            report = (agent.run_dir / "report.md").read_text(encoding="utf-8")
        self.assertIn("缺少材料：任务书、开题报告", report)
        self.assertIn("缺少任务书，无法对照计划或判定是否逾期", report)
        self.assertIn("学生自述预约冲突检测尚未开始", report)
        self.assertNotIn("缺少任务书或阶段进度", report)
        self.assertNotIn(title["quote"], report)
        self.assertIn("暂无可支持本项对照判断的证据", report)
        self.assertTrue(all(row["status"] == "待确认" for row in agent.report["checks"]))
        checks = {row["rule_id"]: row for row in agent.report["checks"]}
        self.assertEqual(checks["R2"]["evidence"], [])
        self.assertEqual(checks["R3"]["evidence"], [])
        self.assertTrue(checks["R4"]["evidence"][0]["locations"])

    def test_task_book_without_progress_names_only_the_missing_progress(self):
        agent = Agent(word_documents=parse_uploads(uploads()[:2]), review_date="2026-11-21")
        self.assertEqual(agent.r4_mode, "unavailable")
        self.assertEqual(agent.automatic_checks["R4"]["analysis"], "缺少阶段进度，无法核对阶段完成情况。")
        self.assertNotIn("R2", agent.automatic_checks)
