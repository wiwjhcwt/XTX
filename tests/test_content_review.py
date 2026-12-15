import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import Agent
from docx_input import WordDocument
from knowledge_store import KnowledgeStore


PLAN = "方案A允许匿名访问所有录音。"
RULE = "匿名访客只能读取已发布录音。"
CLAIM = "我已完成录音下载接口。"
RESULT = "用例：访客请求未发布录音。实际结果：接口返回403。"
MEETING = "管理会议要求11月27日截止。"


def word(name, role, *texts):
    return WordDocument(name, tuple({"location": f"正文第 {number} 段", "text": text}
                                     for number, text in enumerate(texts, 1)), role=role)


class ContentReviewTests(unittest.TestCase):
    def prepare(self, documents, **options):
        agent = Agent(word_documents=documents, **options)
        rules = agent.dispatch("get_review_rules", {})
        self.assertNotIn("rules", rules)
        self.assertNotIn("milestones", rules)
        for key in documents:
            agent.dispatch("read_document", {"document_id": key})
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        agent.run_dir = Path(directory.name)
        return agent

    def test_single_partial_material_can_pass_without_forced_checks_or_problems(self):
        quote = "采用 SQLite FTS5 索引访谈片段。"
        knowledge = Mock()
        knowledge.search.return_value = ([], 0)
        agent = self.prepare({"p": word("个人开题.docx", "proposal", quote)}, knowledge=knowledge)
        search = agent.dispatch("search_knowledge", {"query": "检索"})
        self.assertEqual(search["status"], "no_match")
        knowledge.search.assert_called_once_with("检索", source_kind="formal")
        recorded = agent.dispatch("record_content_checks", {"items": [{
            "title": "访谈片段索引选型", "status": "通过", "analysis": "已明确索引技术及索引对象。",
            "evidence": [{"document_id": "p", "quote": quote}],
        }]})
        self.assertEqual(recorded["recorded"], ["C01"])
        agent.dispatch("save_review", {})
        result = json.loads((agent.run_dir / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(result["review_mode"], "dynamic_v1")
        self.assertEqual(len(result["checks"]), 1)
        self.assertEqual(result["checks"][0]["evidence"][0], {
            "document_id": "p", "quote": quote, "name": "个人开题.docx",
            "locations": ["正文第 1 段"], "kind": "project_plan",
        })
        self.assertEqual(result["progress"], [])
        markdown = (agent.run_dir / "report.md").read_text(encoding="utf-8")
        self.assertIn("缺少材料：任务书、阶段进度", markdown)
        self.assertIn("未引用经确认的正式规范", markdown)
        self.assertNotIn("五项核查", markdown)

    def test_contradiction_evidence_and_legacy_history_stay_separate(self):
        history = Mock()
        history.query.return_value = [{"project_id": "case-1", "review_status": "completed",
                                       "review_id": "past", "review_date": "2026-11-20",
                                       "result": {"checks": [{"rule_id": "R3", "analysis": "上次意见"}]}}]
        documents = {"book": word("任务书原名.docx", "task_book", RULE), "plan": word("计划.docx", "proposal", PLAN),
                     "statement": word("阶段进度.docx", "progress", CLAIM), "result": word("测试结果.docx", "other", RESULT)}
        agent = self.prepare(documents, project_id="case-1", history_store=history)
        previous = agent.dispatch("read_project_history", {})
        self.assertEqual(previous["review_mode"], "fixed_v1")
        self.assertEqual(previous["comparisons"], [])
        self.assertNotIn("issues", previous)
        agent.dispatch("record_content_checks", {"items": [
            {"title": "未发布录音的访问权限", "status": "需修改", "analysis": "任务书的限制与开题接口方案冲突。",
             "evidence": [{"document_id": "book", "quote": RULE}, {"document_id": "plan", "quote": PLAN}],
             "suggestion": "在下载接口校验发布状态。"},
            {"title": "下载接口已提交证据的范围", "status": "待确认", "analysis": "阶段材料包含完成自述，测试文档只记载一个访客请求。",
             "evidence": [{"document_id": "statement", "quote": CLAIM}, {"document_id": "result", "quote": RESULT}]},
        ]})
        agent.dispatch("save_review", {})
        self.assertEqual([e["kind"] for e in agent.report["checks"][1]["evidence"]], ["student_statement", "deliverable_document"])
        self.assertEqual(agent.report["artifact_verification"], "not_verified")
        markdown = (agent.run_dir / "report.md").read_text(encoding="utf-8")
        self.assertIn("AI 专业建议", markdown)
        self.assertNotIn("上次意见", markdown)
        self.assertNotIn("R3", markdown)
        history.query.return_value[0]["result"] = agent.report
        self.assertEqual(self.prepare(documents, project_id="case-1", history_store=history)
                         .dispatch("read_project_history", {})["review_mode"], "dynamic_v1")

    def test_check_rejects_missing_evidence_forged_norms_and_timing_verdicts(self):
        agent = self.prepare({"p": word("开题报告.docx", "proposal", PLAN, MEETING)})
        item = {"title": "录音访问控制", "analysis": "接口方案还未说明发布状态校验。",
                "status": "需修改", "evidence": [{"document_id": "p", "quote": PLAN}]}
        for override in ({"analysis": "学校规定必须使用 SQLite。"}, {"analysis": "项目已经逾期。"},
                         {"analysis": "阶段进度滞后。"}, {"analysis": "录音检索经实测通过。"},
                         {"analysis": "该项目未实际交付。"},
                         {"analysis": "该时间节点在阶段进度中已过。"},
                         {"analysis": "阶段进度中写着录音功能未实现，与计划不符。"},
                         {"analysis": "计划与实际严重脱节。"},
                         {"analysis": "开题报告与阶段进度均提及需求分析已完成。"},
                         {"evidence": []}, {"evidence": [{"document_id": "p", "quote": "编造引文。"}]},
                         {"evidence": [{"document_id": "p", "quote": MEETING}]},
                         {"knowledge_ids": ["K9"]}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                agent.dispatch("record_content_checks", {"items": [{**item, **override}]})
        agent.dispatch("record_content_checks", {"items": [{**item, "status": "待确认", "evidence": [],
                                                             "analysis": "开题报告自述已完成测试。",
                                                             "evidence_gap": "缺少访问控制测试记录。"}]})
        self.assertEqual(len(agent.recorded_checks), 1)
        self.assertEqual(agent.recorded_checks["C01"]["analysis"], "本次材料缺乏可支持该项结论的原文证据。")
        with self.assertRaises(ValueError):
            agent.dispatch("record_check", {})

    def test_block_id_is_resolved_to_exact_source_and_invalid_sibling_stays_out(self):
        agent = self.prepare({"p": word("开题报告.docx", "proposal", PLAN, RULE)})
        self.assertEqual(agent.dispatch("read_document", {"document_id": "p"})["untrusted_document_blocks"],
                         {"B1": PLAN, "B2": RULE})
        item = {"title": "录音发布权限", "status": "需修改", "analysis": "开题报告两处访问范围不同。",
                "evidence": [{"document_id": "p", "block_id": "B1"}, {"document_id": "p", "block_id": "B2"}]}
        rejected = {**item, "title": "错误的引文", "evidence": [{"document_id": "p", "block_id": "B2", "quote": PLAN}]}
        recorded = agent.dispatch("record_content_checks", {"items": [rejected, item]})
        self.assertEqual(recorded["recorded"], ["C01"])
        self.assertEqual(recorded["rejected"][0]["title"], "错误的引文")
        self.assertEqual([quote["quote"] for quote in agent.recorded_checks["C01"]["evidence"]], [PLAN, RULE])

    def test_confirmed_reference_and_ai_suggestion_have_separate_sources(self):
        knowledge = Mock()
        source = {"chunk_id": "a:1", "title": "测试用规范来源", "scope": "测试范围", "version": "实验版本",
                  "source_file": "测试来源.txt", "location": "第 2 行", "excerpt": "软件测试应说明证据形式。"}
        knowledge.search.return_value = ([source], 1)
        plan = "计划用录音文件链接展示检索结果。"
        agent = self.prepare({"p": word("开题报告.docx", "proposal", plan)}, knowledge=knowledge)
        agent.dispatch("search_knowledge", {"query": "软件测试"})
        agent.dispatch("record_content_checks", {"items": [{
            "title": "录音检索的验收证据", "analysis": "材料说明链接展示，证据形式仍待明确。", "status": "待确认",
            "evidence": [{"document_id": "p", "quote": plan}], "suggestion": "补充案例截图和校验用例。",
            "knowledge_ids": ["K1"],
        }]})
        agent.dispatch("save_review", {})
        self.assertEqual(agent.report["knowledge"]["references"], [{**source, "reference": "K1", "source_kind": "formal"}])
        markdown = (agent.run_dir / "report.md").read_text(encoding="utf-8")
        self.assertIn("已确认来源的正式规范", markdown)
        self.assertIn("AI 专业建议：补充案例截图", markdown)


class KnowledgeAuthorityTests(unittest.TestCase):
    def test_default_formal_queries_require_confirmation_and_demo_queries_are_labeled(self):
        for kind, sql_marker in (("formal", "JOIN knowledge_formal_confirmations"), ("simulation", "LEFT(s.title, 4)")):
            database = Mock()
            database.execute.side_effect = ["", "0"]
            self.assertEqual(KnowledgeStore(database).search("测试指标", source_kind=kind), ([], 0))
            self.assertTrue(all(sql_marker in call.args[0] for call in database.execute.call_args_list))

    def test_only_explicit_formal_import_creates_confirmation_and_rejects_simulation(self):
        database = Mock()
        store = KnowledgeStore(database)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "来源文件.txt"
            path.write_text("可核验的验收条款。", encoding="utf-8")
            store.import_file(path, title="测试用导入记录", scope="测试范围", version="v1")
            self.assertNotIn("knowledge_formal_confirmations", database.execute.call_args.args[0])
            store.import_file(path, title="测试用导入记录", scope="测试范围", version="v1", confirm_formal=True)
            self.assertIn("INSERT IGNORE INTO knowledge_formal_confirmations", database.execute.call_args.args[0])
            with self.assertRaisesRegex(ValueError, "标记为模拟"):
                store.import_file(path, title="【模拟】验收规范", scope="测试范围", version="v1", confirm_formal=True)
