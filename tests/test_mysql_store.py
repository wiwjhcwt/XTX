import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import Agent
from mysql_store import DatabaseError, ReviewStore, analysis_details
from server import ReviewService


class MySQLStoreTests(unittest.TestCase):
    def test_connection_error_does_not_expose_raw_mysql_output(self):
        with tempfile.TemporaryDirectory() as directory:
            options = Path(directory) / "client.cnf"
            options.touch()
            store = ReviewStore("mysql.exe", options)
            bad = subprocess.CompletedProcess([], 1, b"", b"ERROR 1045 (28000): sensitive output")
            with patch("mysql_store.subprocess.run", return_value=bad) as client:
                with self.assertRaisesRegex(DatabaseError, "认证失败") as error:
                    store.query()
        self.assertNotIn("sensitive output", str(error.exception))
        arguments = client.call_args.args[0]
        self.assertIn("--database=thesis_agent", arguments)
        self.assertFalse(any(arg.startswith("--password") for arg in arguments))

    def test_report_and_material_names_are_saved_as_safe_sql_values(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            result = json.dumps({"review_date": "2026-11-21", "summary": "含引号'与换行\n的报告"}, ensure_ascii=False)
            (run / "report.json").write_text(result, encoding="utf-8")
            title = "材料'一.docx"
            materials = [{"document_id": "task", "source_name": title, "role": "task_book"}]
            store = ReviewStore("mysql.exe", "unused.cnf")
            with patch.object(store, "execute") as execute:
                store.save(run, materials)
            sql = execute.call_args.args[0]
            self.assertIn("INSERT INTO review_runs", sql)
            self.assertIn("INSERT INTO review_materials", sql)
            self.assertTrue(sql.startswith("START TRANSACTION;"))
            self.assertTrue(sql.endswith("COMMIT;"))
            self.assertNotIn(title, sql)
            self.assertIn(title.encode("utf-8").hex(), sql)
            self.assertIn(result.encode("utf-8").hex(), sql)

    def test_detail_rows_support_typed_findings_and_linked_material_and_knowledge(self):
        report = {"checks": [{"rule_id": "C07", "title": "独立的专题", "analysis": "引用材料和条款。",
                   "evidence": [{"document_id": "notes", "quote": "指导内容", "locations": ["第 1 段"]}],
                   "knowledge_ids": ["K1"]}],
                  "findings": [{"finding_type": "student_feedback", "issue": "确认反馈"}],
                  "knowledge": {"references": [{"reference": "K1", "source_file": "规章.txt", "excerpt": "测试条款"}]}}
        materials = [{"document_id": "notes", "source_name": "指导截图.png", "role": "other",
                      "material_type": "chat_screenshot", "metadata": {"page": 1}},
                     {"document_id": "archive", "source_name": "示例.zip", "role": "other", "material_type": "code_zip"}]
        material_sql, findings_sql, evidence_sql = analysis_details("run-1", report, materials)
        for value in ("chat_screenshot", "code_zip", "指导截图.png"):
            self.assertIn(value.encode().hex(), material_sql)
        for value in ("content_check", "student_feedback", "C07"):
            self.assertIn(value.encode().hex(), findings_sql)
        self.assertIn("knowledge".encode().hex(), evidence_sql)
        self.assertIn("notes".encode().hex(), evidence_sql)
        self.assertIn("NULL", evidence_sql)

    def test_store_failure_leaves_report_downloadable_and_is_not_saved(self):
        class UnavailableStore:
            def save(self, directory, materials):
                raise DatabaseError("测试连接失败")

        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "report.md").write_text("本地报告", encoding="utf-8")
            agent = Agent(emit=lambda event: None)
            agent.run_dir = run
            service = ReviewService(agent_factory=lambda **kwargs: agent, record_store=UnavailableStore())
            with patch.object(agent, "run", return_value=run):
                service.work("2026-11-21", "lost-found", None)
            outcome = service.snapshot()
            self.assertTrue(outcome["done"])
            self.assertEqual(outcome["report"], "本地报告")
            self.assertEqual(outcome["database_status"], "failed")
            self.assertIn("MySQL 保存未完成", outcome["error"])
            self.assertEqual(agent.events[-1]["kind"], "database_failed")
