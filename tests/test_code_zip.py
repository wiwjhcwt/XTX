from email.message import Message
from io import BytesIO
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import Mock
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import Agent
from api_example import multipart
from chat_ocr import ChatScreenshot
from code_zip import CodeReview, read_code_archive
from docx_input import WordDocument
from review_api import read_submission


ROOT = Path(__file__).resolve().parents[1]


def make_zip(*entries, compression=0):
    output = BytesIO()
    with ZipFile(output, "w", compression=compression) as archive:
        for path, source in entries:
            archive.writestr(path, source)
    return output.getvalue()


class CodeArchiveTests(unittest.TestCase):
    def test_index_supported_project_types_without_executing_source(self):
        data = make_zip(
            ("app/main.py", "raise RuntimeError('never import this file')\n"),
            ("src/Main.java", "class Main {}"),
            ("src/routes.ts", "export const routes = {};"),
            ("tests/index.test.js", "expect(1).toBe(1);"),
            ("pom.xml", "<project />"),
            ("pyproject.toml", "[project]"),
            ("package.json", "{}"),
            ("app/settings.yaml", "name: demo"),
            ("node_modules/ignored.js", "process.exit(1)"),
            ("dist/ignored.js", "process.exit(1)"),
            ("scripts/install.ps1", "throw 'never run this'"),
            (".env", "PASSWORD=demo"),
            ("bad.py", b"\x00\xff"),
        )
        archive = read_code_archive(data, "sample.zip")
        self.assertEqual({item["path"]: item["kind"] for item in archive.inventory()}, {
            "app/main.py": "source", "src/Main.java": "source", "src/routes.ts": "source",
            "tests/index.test.js": "test", "pom.xml": "project_metadata",
            "pyproject.toml": "project_metadata", "package.json": "project_metadata", "app/settings.yaml": "config",
        })
        self.assertEqual(archive.excluded["generated_or_dependency"], 2)
        self.assertEqual(archive.excluded["unsupported_or_binary"], 3)

    def test_rejects_unsafe_archives_even_for_ignored_file_types(self):
        link = ZipInfo("files/link.bin")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for data in (
            b"not a ZIP", make_zip(("../escape.py", "x")),
            make_zip(("/absolute.py", "x")), make_zip(("C:\\abs.py", "x")),
            make_zip(("ok/CON.py", "x")), make_zip(("ok/NUL.bin", "x")),
            make_zip(("src/main.py", "x"), ("SRC/MAIN.PY", "x")),
            make_zip(("a", "x"), ("a/member.py", "x")),
            make_zip((link, "app.py")),
            make_zip(("node_modules/bomb.js", "x" * 500000), compression=ZIP_DEFLATED),
        ):
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                read_code_archive(data, "bad.zip")

    def test_line_evidence_requires_actual_reads_and_preserves_exact_source(self):
        data = make_zip(("src/demo.py", "def compute(x):\r\n    return x + 1\r\n"),
                        ("tests/test_demo.py", "def test_compute():\n    assert compute(1) == 2\n"))
        archive = read_code_archive(data, "sample.zip")
        review = CodeReview({"code-001": archive})
        ref = {"path": "src/demo.py", "start_line": 1, "end_line": 2}
        params = ("code-001", "加法", "implemented", "具体函数返回加一的值。", [ref])
        with self.assertRaises(ValueError):
            review.read("code-001", ref["path"])
        self.assertEqual(review.list_files("code-001", kind="source")["matched"], 1)
        with self.assertRaises(ValueError):
            review.record(*params)
        review.read("code-001", ref["path"])
        with self.assertRaises(ValueError):
            review.record("code-001", "缺失检查", "not_found", "没有发现实现。", [ref])
        review.record(*params)
        self.assertEqual(review.remaining(), ["code-001"])
        ev = review.findings[0]["evidence"][0]
        self.assertEqual(ev["quote"], "def compute(x):\n    return x + 1")
        self.assertEqual((ev["path"], ev["start_line"], ev["end_line"], ev["sha256"]),
                         ("src/demo.py", 1, 2, archive.digest))
        review.list_files("code-001", kind="test")
        review.read("code-001", "tests/test_demo.py")
        self.assertEqual(review.remaining(), [])

    def test_placeholders_cannot_be_recorded_as_implementation(self):
        data = make_zip(("Main.java", "public class Main {\n    public void run() {\n"
                        '        throw new UnsupportedOperationException("pending");\n    }\n}\n'),
                        ("empty.py", "def load():\n    return None\n"))
        review = CodeReview({"code-001": read_code_archive(data, "sample.zip")})
        review.list_files("code-001")
        for path, end_line in (("Main.java", 5), ("empty.py", 2)):
            review.read("code-001", path)
            ref = [{"path": path, "start_line": 1, "end_line": end_line}]
            with self.assertRaises(ValueError):
                review.record("code-001", "关键方法", "implemented", "此处有具体实现。", ref)
        java_ref = [{"path": "Main.java", "start_line": 2, "end_line": 4}]
        with self.assertRaises(ValueError):
            review.record("code-001", "关键方法", "placeholder", "测试均通过。", java_ref)
        review.record("code-001", "关键方法", "placeholder", "调用时抛出未实现异常。", java_ref)
        self.assertEqual(review.findings[0]["code_status"], "placeholder")

    def test_mixed_api_upload_preserves_roles_and_requires_null_for_zip(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Optional OCR dependencies not installed")
        png = BytesIO()
        with Image.new("RGB", (32, 32), "white") as image:
            image.save(png, format="PNG")
        doc = next((ROOT / "samples/docx").glob("*开题报告.docx"))
        files = [(doc.name, doc.read_bytes()), ("截图.png", png.getvalue()),
                 ("sample.zip", make_zip(("main.ts", "export const ok = true;")))]
        for roles in ('["proposal",null,null]', '["proposal",null,"other"]'):
            media, data = multipart({"project_id": "DEMO-ZIP-X", "roles": roles}, files)
            headers = Message()
            headers["Content-Type"] = media
            headers["Content-Length"] = str(len(data))
            handler = Mock(headers=headers, rfile=BytesIO(data))
            if "other" in roles:
                with self.assertRaisesRegex(ValueError, "ZIP"):
                    read_submission(handler)
            else:
                _, project_id, uploads = read_submission(handler)
                self.assertEqual(project_id, "DEMO-ZIP-X")
                self.assertIsInstance(uploads["chat-001"], ChatScreenshot)
                self.assertEqual(uploads["code-001"].name, "sample.zip")
                self.assertEqual([item.role for item in uploads.values() if isinstance(item, WordDocument)],
                                 ["proposal"])

    def test_unsupported_code_zip_reports_insufficient_and_preserves_original(self):
        data = make_zip(("bin/installer.exe", b"MZ"))
        agent = Agent(word_documents={"code-001": read_code_archive(data, "sample.zip")}, emit=lambda _: None)
        with tempfile.TemporaryDirectory() as directory:
            agent.output_dir = Path(directory)
            run = agent.run()
            self.assertEqual(agent.report["code_analysis"]["archives"][0]["status"], "insufficient_evidence")
            self.assertEqual(agent.report["findings"], [])
            self.assertEqual((run / "materials/code-001.zip").read_bytes(), data)
            self.assertIn("未发现可供静态分析", (run / "report.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
