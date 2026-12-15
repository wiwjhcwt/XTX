import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api_example import multipart
from agent import ModelToolValidationError
from review_api import COLLECTION, MAX_FILE_BYTES, ReviewAPI
from server import make_server


class FakeWorkflow:
    def __init__(self, runs):
        self.runs = runs
        self.release = threading.Event()
        self.calls = []

    def execute_review(self, date, case_id, docs, project_id, *, run_id, on_start, on_report):
        self.calls.append(run_id)
        on_start()
        if not self.release.wait(5):
            raise RuntimeError("test workflow timed out")
        if project_id == "model-failure":
            raise RuntimeError("test model failure")
        if project_id == "validation-failure":
            raise ModelToolValidationError("record_project_progress")
        path = self.runs / run_id
        path.mkdir()
        report = {"project_id": project_id, "checks": [], "source_names": {key: doc.name for key, doc in docs.items()},
                  "source_roles": {key: doc.role for key, doc in docs.items()}}
        (path / "report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        on_report(path)
        return path, "test failure" if project_id == "db-failure" else None


class ReviewAPITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.runs = Path(temporary.name)
        self.workflow = FakeWorkflow(self.runs)
        self.api = ReviewAPI(self.workflow, runs=self.runs, token=b"x" * 32)
        server = make_server(0, api=self.api)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.workflow.release.set)
        self.base = f"http://127.0.0.1:{server.server_port}"
        self.client = build_opener(ProxyHandler({}))
        sample = next((Path(__file__).resolve().parents[1] / "samples/docx").glob("*开题报告.docx"))
        self.sample = (sample.name, sample.read_bytes())

    def call(self, path, *, data=None, content=None, token="x" * 32):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if content:
            headers["Content-Type"] = content
        try:
            response = self.client.open(Request(self.base + path, data, headers), timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.code, json.load(response), response.headers

    def submit(self, files, **fields):
        content, data = multipart(fields, files)
        return self.call(COLLECTION, data=data, content=content)

    def wait_status(self, path, target):
        for _ in range(100):
            code, status, _ = self.call(path)
            self.assertEqual(code, 200)
            if status["status"] == target:
                return status
            time.sleep(0.02)
        self.fail(f"expected {target}, received {status}")

    def test_authentication_health_and_unknown_id(self):
        self.assertEqual(self.call("/api/v1/health", token=None)[0], 200)
        path = COLLECTION + "/20261123-100000-" + "a" * 32
        self.assertEqual(self.call(path, token="incorrect")[0], 401)
        self.assertEqual(self.call(path, token=None)[0], 401)
        self.assertEqual(self.call(path)[0], 404)

    def test_existing_fixed_result_is_returned_without_rewriting(self):
        review_id = "20261123-100000-" + "b" * 32
        run = self.runs / review_id
        run.mkdir()
        prior = {"project_id": "old-demo", "checks": [{"rule_id": "R2", "status": "需修改",
                  "analysis": "原报告的检查结论。", "evidence": []}]}
        (run / "report.json").write_text(json.dumps(prior, ensure_ascii=False), encoding="utf-8")
        self.api.write_state({"review_id": review_id, "status": "completed", "database_status": "saved"})
        code, payload, _ = self.call(COLLECTION + "/" + review_id + "/result")
        self.assertEqual(code, 200)
        self.assertEqual(payload["result"]["checks"], prior["checks"])
        self.assertNotIn("review_mode", payload["result"])

    def test_rejects_bad_multipart_files_and_role_overrides(self):
        self.assertEqual(self.call(COLLECTION, data=b"{}", content="application/json")[0], 415)
        for bad in ([], [("test.txt", b"invalid")], [("fake.docx", b"invalid")], [("..\\escape.docx", self.sample[1])]):
            with self.subTest(name=[name for name, _ in bad]):
                self.assertEqual(self.submit(bad)[0], 400)
        self.assertEqual(self.submit([("big.docx", b"x" * (MAX_FILE_BYTES + 1))])[0], 413)
        self.assertEqual(self.submit([self.sample] * 11)[0], 413)
        self.assertEqual(self.submit([self.sample], roles='["invalid"]')[0], 400)
        self.assertEqual(self.submit([self.sample], project_id="../bad")[0], 400)
        self.assertEqual(self.submit([self.sample], review_date="20261123")[0], 400)
        self.assertEqual(self.workflow.calls, [])

    def test_queue_running_result_and_repeat_use_one_workflow(self):
        code, accepted, headers = self.submit([self.sample], project_id="demo-a")
        self.assertEqual((code, accepted["status"]), (202, "queued"))
        first = headers["Location"]
        self.wait_status(first, "running")
        _, second, second_headers = self.submit([self.sample], project_id="demo-b", roles='["other"]')
        path = second_headers["Location"]
        self.assertNotEqual(accepted["review_id"], second["review_id"])
        self.assertEqual(self.call(path)[1]["status"], "queued")
        code, pending, _ = self.call(first + "/result")
        self.assertEqual(code, 202)
        self.assertNotIn("result", pending)
        self.assertEqual(self.workflow.calls, [accepted["review_id"]])
        self.workflow.release.set()
        self.wait_status(first, "completed")
        self.wait_status(path, "completed")
        _, result, _ = self.call(first + "/result")
        self.assertEqual(result, self.call(first + "/result")[1])
        self.assertEqual(result["result"]["materials"][0]["name"], self.sample[0])
        self.assertEqual(result["result"]["materials"][0]["role"], "proposal")
        self.assertEqual(self.call(path + "/result")[1]["result"]["materials"][0]["role"], "other")
        after_restart = ReviewAPI(self.workflow, runs=self.runs, token=b"x" * 32)
        self.assertEqual(after_restart.status(accepted["review_id"])["status"], "completed")

    def test_model_failure_and_database_failure_have_distinct_states(self):
        self.workflow.release.set()
        _, _, headers = self.submit([self.sample], project_id="model-failure")
        path = headers["Location"]
        self.wait_status(path, "failed")
        code, body, _ = self.call(path + "/result")
        self.assertEqual(code, 409)
        self.assertNotIn("result", body)
        _, _, headers = self.submit([self.sample], project_id="db-failure")
        path = headers["Location"]
        self.wait_status(path, "completed")
        code, body, _ = self.call(path + "/result")
        self.assertEqual(code, 200)
        self.assertEqual(body["database_status"], "failed")
        self.assertIn("result", body)

    def test_model_validation_failure_is_visible_without_a_result(self):
        self.workflow.release.set()
        _, _, headers = self.submit([self.sample], project_id="validation-failure")
        path = headers["Location"]
        status = self.wait_status(path, "failed")
        self.assertEqual(status["error"]["code"], "model_tool_validation_failed")
        self.assertIn("record_project_progress", status["error"]["message"])
        self.assertEqual(status["database_status"], "not_started")
        self.assertEqual(self.call(path + "/result")[0], 409)

    def test_waiting_queue_is_bounded(self):
        _, _, headers = self.submit([self.sample])
        self.wait_status(headers["Location"], "running")
        for _ in range(8):
            self.assertEqual(self.submit([self.sample])[0], 202)
        code, body, headers = self.submit([self.sample])
        self.assertEqual((code, body["error"]["code"], headers["Retry-After"]), (429, "queue_full", "5"))
        self.assertEqual(len(self.workflow.calls), 1)
        self.workflow.release.set()
        self.api.pending.join()
