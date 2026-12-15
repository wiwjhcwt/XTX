import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import Agent, RULES, render_report
from knowledge_store import KnowledgeStore
from mysql_store import DatabaseError


CANDIDATE = {"chunk_id": "source-a:1", "source_id": "source-a", "title": "【模拟】验收规范", "scope": "模拟软件工程",
             "version": "v1", "source_file": "模拟规范.txt", "location": "第 2 行", "excerpt": "验收指标应在开题计划中明确。"}


class KnowledgeTests(unittest.TestCase):
    def test_local_import_preserves_version_and_exact_line(self):
        database = Mock()
        store = KnowledgeStore(database)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "模拟规范.txt"
            path.write_text("模拟规范\n\n" + CANDIDATE["excerpt"], encoding="utf-8")
            first = store.import_file(path, title="模拟规范", scope="模拟软件工程", version="v1")
            second = store.import_file(path, title="模拟规范", scope="模拟软件工程", version="v2")
        self.assertNotEqual(first["source_id"], second["source_id"])
        self.assertEqual(first["chunks"], 2)
        sql = database.execute.call_args.args[0]
        self.assertIn("START TRANSACTION", sql)
        self.assertIn("COMMIT", sql)
        self.assertIn("第 3 行".encode().hex(), sql)
        self.assertIn(CANDIDATE["excerpt"].encode().hex(), sql)

    def test_search_returns_no_match_without_pretending_database_failed(self):
        database = Mock()
        database.execute.side_effect = ["", "0\n"]
        self.assertEqual(KnowledgeStore(database).search("焊接工艺评定"), ([], 0))
        self.assertIn("焊接工艺评定".encode().hex(), database.execute.call_args.args[0])

    def test_agent_only_accepts_retrieved_ids_and_uses_verbatim_sources(self):
        knowledge = Mock()
        knowledge.search.side_effect = [([CANDIDATE], 2), ([], 0), DatabaseError("连接失败")]
        agent = Agent(knowledge=knowledge, _legacy=True)
        agent.dispatch("get_review_rules", {})
        for key in agent.documents:
            agent.dispatch("read_document", {"document_id": key})
        with self.assertRaisesRegex(ValueError, "本次 search_knowledge"):
            agent.check_knowledge_ids({"knowledge_ids": ["K1"]})
        self.assertEqual(agent.dispatch("search_knowledge", {"query": "验收指标"})["results"][0]["reference"], "K1")
        self.assertEqual(agent.dispatch("search_knowledge", {"query": "焊接工艺评定"})["status"], "no_match")
        self.assertEqual(agent.dispatch("search_knowledge", {"query": "其他"})["status"], "unavailable")
        with self.assertRaisesRegex(ValueError, "本次 search_knowledge"):
            agent.check_knowledge_ids({"knowledge_ids": ["K9"]})
        agent.check_knowledge_ids({"knowledge_ids": ["K1"]})
        self.assertEqual(agent.relevant_knowledge_ids("R2", ["K1"]), ["K1"])
        self.assertEqual(agent.relevant_knowledge_ids("R5", ["K1"]), [])
        agent.dispatch("record_progress", {"items": [{"id": row["id"], "claim": "unknown"} for row in agent.milestones]})
        first_line = agent.documents[agent.task_book].splitlines()[1]
        for rule_id in ("R1", "R2", "R3", "R5"):
            agent.dispatch("record_check", {"rule_id": rule_id, "status": "待确认", "analysis": "人工复核", "suggestion": "人工复核",
                                              "evidence": [{"document_id": agent.task_book, "quote": first_line}],
                                              "knowledge_ids": ["K1"] if rule_id in ("R2", "R5") else []})
        with tempfile.TemporaryDirectory() as temp:
            agent.run_dir = Path(temp)
            agent.dispatch("save_review", {"summary": "核查完成", "findings": []})
        published = render_report(agent.report)
        self.assertEqual(agent.report["knowledge"]["references"][0]["excerpt"], CANDIDATE["excerpt"])
        self.assertIn("通用核查参考：K1", published)
        self.assertEqual(next(check for check in agent.report["checks"] if check["rule_id"] == "R5")["knowledge_ids"], [])
        self.assertIn("匹配多份来源，未选定有效版本", published)
        self.assertIn("「焊接工艺评定」未检索到相关规范", published)
        self.assertIn("「其他」知识库查询未完成", published)
        self.assertIn(CANDIDATE["excerpt"], published)
        self.assertEqual({item["rule_id"] for item in agent.report["checks"]}, {r["id"] for r in RULES})
