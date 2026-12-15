"""Authenticated multipart API over the existing local review service."""

import argparse
from datetime import date, datetime, timezone
from email.message import Message
from email.parser import BytesParser
from email.policy import default
import json
import os
from pathlib import Path
from queue import Queue
import re
import secrets
import tempfile
import threading
import uuid

from docx_input import MAX_FILES, MAX_FILE_BYTES, ROLE_LABELS, assign_roles, classify_word, read_word
from chat_ocr import IMAGE_FORMATS, ChatScreenshot, OcrUnavailable, read_screenshot
from code_zip import CodeArchive, read_code_archive
from mysql_store import normalize_project_id, protect_options
from agent import ModelToolValidationError


ROOT = Path(__file__).resolve().parent
COLLECTION = "/api/v1/reviews"
ROUTE = re.compile(r"/api/v1/reviews/([0-9]{8}-[0-9]{6}-[0-9a-f]{32})(/result)?")
MAX_BODY = MAX_FILES * MAX_FILE_BYTES + 65536
MAX_PARTS = MAX_FILES + 3


class RequestError(ValueError):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code = status, code


def token_path():
    local = Path(os.environ.get("LOCALAPPDATA", Path.home()))
    return Path(os.environ.get("THESIS_API_TOKEN_FILE") or local / "ThesisAgent" / "api-token.txt")


def load_token(path):
    try:
        with path.open("rb") as handle:
            token = handle.read(256).strip()
    except OSError:
        return None
    return token if re.fullmatch(rb"[A-Za-z0-9_-]{32,128}", token) else None


def init_token(path):
    if path.exists():
        if not load_token(path):
            raise ValueError("现有令牌文件无效。请选择新的 THESIS_API_TOKEN_FILE 路径。")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    candidate = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            protect_options(candidate)
            handle.write(secrets.token_urlsafe(36) + "\n")
        os.link(candidate, path)
    finally:
        candidate.unlink(missing_ok=True)


def read_submission(handler):
    header = handler.headers.get("Content-Type", "")
    info = Message()
    info["Content-Type"] = header
    boundary = info.get_boundary()
    if info.get_content_type() != "multipart/form-data":
        raise RequestError(415, "unsupported_media_type", "需要 multipart/form-data。")
    if not boundary or not re.fullmatch(r"[A-Za-z0-9'()+_,./:=?-]{1,70}", boundary):
        raise ValueError("multipart boundary 无效。")
    lengths = handler.headers.get_all("Content-Length", [])
    if handler.headers.get("Transfer-Encoding") or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,12}", lengths[0]):
        raise ValueError("需要有效且唯一的 Content-Length，不支持分块上传。")
    size = int(lengths[0])
    if size > MAX_BODY:
        raise RequestError(413, "upload_too_large", "请求体超过大小限制。")
    if not size:
        raise ValueError("请求体不能为空。")
    handler.connection.settimeout(15)
    body = handler.rfile.read(size)
    if len(body) != size:
        raise ValueError("上传请求体不完整。")
    delimiter = re.compile(rb"(?:^|\r?\n)--" + re.escape(boundary.encode("ascii")) + rb"(?:--)?[ \t]*(?=\r?\n|$)")
    if sum(1 for _ in delimiter.finditer(body)) > MAX_PARTS + 1:
        raise RequestError(413, "too_many_parts", "最多提交 10 个文件和 3 个表单字段。")
    mime_header = f'Content-Type: multipart/form-data; boundary="{boundary}"\r\n\r\n'.encode("ascii")
    message = BytesParser(policy=default).parsebytes(mime_header + body)
    if message.defects or not message.is_multipart():
        raise ValueError("multipart 请求不完整。")
    files, fields = [], {}
    for part in message.iter_parts():
        if part.defects or part.is_multipart() or part.get_content_disposition() != "form-data" or part.get("Content-Transfer-Encoding"):
            raise ValueError("表单分段格式不受支持。")
        name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        payload = part.get_payload(decode=True)
        if name == "files":
            if not filename or len(filename) > 255 or not filename.isprintable() or any(c in filename for c in '/\\:<>|?*"'):
                raise ValueError("文件名不能包含路径或非法字符。")
            if len(payload) > MAX_FILE_BYTES or len(files) >= MAX_FILES:
                raise RequestError(413, "upload_too_large", "最多 10 份文件，每份最多 2 MB。")
            suffix = Path(filename).suffix.lower()
            if suffix == ".docx":
                files.append(read_word(payload, filename))
            elif suffix == ".zip":
                files.append(read_code_archive(payload, filename))
            elif suffix in IMAGE_FORMATS:
                files.append(read_screenshot(payload, filename))
            else:
                raise ValueError("只接受 DOCX、PNG、JPG、JPEG 或代码 ZIP 文件。")
        elif name in {"project_id", "review_date", "roles"} and name not in fields and filename is None and len(payload) <= 1024:
            fields[name] = payload.decode("utf-8")
        else:
            raise ValueError("未知、重复或无效的表单字段。")
    if not files:
        raise ValueError("请通过 files 提交 1～10 份材料。")
    if sum(len(doc.text) for doc in files if not isinstance(doc, (ChatScreenshot, CodeArchive))) > 30000:
        raise RequestError(413, "document_text_too_large", "DOCX 提取后的文字合计不能超过 30000 字。")
    roles = json.loads(fields["roles"]) if "roles" in fields else [None] * len(files)
    if not isinstance(roles, list) or len(roles) != len(files) or any(
        role is not None and (not isinstance(role, str) or role not in ROLE_LABELS) for role in roles
    ):
        raise ValueError("roles 必须是与 files 顺序对应的 JSON 数组，值为有效类型或 null。")
    words, word_roles, images, code = [], [], {}, {}
    for item, role in zip(files, roles):
        if isinstance(item, ChatScreenshot):
            if role is not None:
                raise ValueError("截图的 roles 必须为 null。")
            images[f"chat-{len(images) + 1:03}"] = item
        elif isinstance(item, CodeArchive):
            if role is not None:
                raise ValueError("代码 ZIP 的 roles 必须为 null。")
            code[f"code-{len(code) + 1:03}"] = item
        else:
            words.append(item)
            word_roles.append(role if role is not None else classify_word(item)[0])
    documents = {**assign_roles(words, word_roles), **images, **code}
    submitted_date = fields.get("review_date", date.today().isoformat())
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", submitted_date):
        raise ValueError("review_date 必须采用 YYYY-MM-DD 格式。")
    review_date = date.fromisoformat(submitted_date).isoformat()
    return review_date, normalize_project_id(fields.get("project_id")), documents


class ReviewAPI:
    def __init__(self, service, *, runs=None, token=None):
        self.service = service
        self.runs = Path(runs) if runs is not None else ROOT / "runs"
        self.state_dir = self.runs / ".api"
        self.token = token if token is not None else load_token(token_path())
        self.pending = Queue(maxsize=8)
        self.lock = threading.Lock()
        self.active = set()
        self.worker = None

    def write_state(self, state):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        target = self.state_dir / f"{state['review_id']}.json"
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        temporary.replace(target)

    def submit(self, review_date, project_id, documents):
        review_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex
        state = {"review_id": review_id, "project_id": project_id, "review_date": review_date, "status": "queued",
                 "database_status": "not_started", "submitted_at": datetime.now(timezone.utc).isoformat(), "error": None}
        with self.lock:
            if self.pending.full():
                raise RequestError(429, "queue_full", "审阅队列已满，请稍后重试。")
            self.write_state(state)
            self.active.add(review_id)
            self.pending.put_nowait((state.copy(), documents))
            if self.worker is None:
                self.worker = threading.Thread(target=self.work, name="review-api-worker", daemon=True)
                self.worker.start()
        return state

    def work(self):
        while True:
            state, documents = self.pending.get()
            review_id = state["review_id"]

            def update(**changes):
                with self.lock:
                    state.update(changes)
                    self.write_state(state)

            try:
                _, save_error = self.service.execute_review(state["review_date"], "lost-found", documents, state["project_id"],
                    run_id=review_id, on_start=lambda: update(status="running"),
                    on_report=lambda _: update(database_status="saving"))
                error = {"code": "database_save_failed", "message": "结果已生成，MySQL 保存未确认。"} if save_error else None
                update(status="completed", database_status="failed" if save_error else "saved", error=error)
            except Exception as exc:
                database = "failed" if state["database_status"] == "saving" else state["database_status"]
                error = ({"code": "model_tool_validation_failed", "message": str(exc)}
                         if isinstance(exc, ModelToolValidationError)
                         else {"code": "review_failed", "message": "审阅未完成，请查看本机执行轨迹。"})
                try:
                    update(status="failed", database_status=database,
                           error=error)
                except OSError:
                    # Keep the worker available. GET treats inactive jobs as interrupted.
                    pass
            finally:
                with self.lock:
                    self.active.discard(review_id)
                self.pending.task_done()

    def status(self, review_id):
        with self.lock:
            try:
                state = json.loads((self.state_dir / f"{review_id}.json").read_text(encoding="utf-8"))
            except FileNotFoundError:
                raise RequestError(404, "review_not_found", "找不到该审阅任务。") from None
            except (UnicodeError, json.JSONDecodeError):
                raise RequestError(500, "storage_error", "本机审阅状态文件无法解析。") from None
            if state["status"] in {"queued", "running"} and review_id not in self.active:
                state.update(status="failed", error={"code": "interrupted", "message": "服务停止前任务未完成，请重新提交。"})
                if state["database_status"] == "saving":
                    state["database_status"] = "failed"
            return state

    def result(self, review_id):
        try:
            report = json.loads((self.runs / review_id / "report.json").read_text(encoding="utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            raise RequestError(500, "storage_error", "本机审阅结果文件无法解析。") from None
        names = report.get("source_names", {})
        materials = [{"document_id": key, "name": value, "role": report["source_roles"][key],
                      **({"material_type": report["material_types"][key]} if key in report.get("material_types", {}) else {})}
                     for key, value in names.items()]
        checks = report["checks"]
        problems = [{"rule_id": item["rule_id"], "status": item["status"], "description": item["analysis"]}
                    for item in checks if item.get("status") in {"需修改", "待确认"}]
        suggestions = [{"rule_id": item["rule_id"], "text": item["suggestion"]} for item in checks if item.get("suggestion")]
        return {**report, "review_id": review_id, "project_id": report.get("project_id"), "materials": materials,
                "problems": problems, "suggestions": suggestions, "knowledge_references": report.get("knowledge", {}).get("references", [])}

    def handle(self, handler, method):
        path = handler.path.split("?", 1)[0]
        try:
            if not handler.trusted_host():
                raise RequestError(403, "invalid_host", "仅接受本机 Host。")
            if method == "GET" and path == "/api/v1/health":
                return handler.send(200, {"status": "ok"})
            if not self.token:
                raise RequestError(503, "api_not_configured", "API 令牌未配置。")
            supplied = handler.headers.get("Authorization", "").encode("utf-8")
            if not secrets.compare_digest(supplied, b"Bearer " + self.token):
                raise RequestError(401, "unauthorized", "需要有效的 Bearer 令牌。")
            if method == "POST" and path == COLLECTION:
                status = self.submit(*read_submission(handler))
                return handler.send(202, status, headers={"Location": f"{COLLECTION}/{status['review_id']}"})
            route = ROUTE.fullmatch(path) if method == "GET" else None
            if not route:
                raise RequestError(404, "not_found", "找不到该接口。")
            review_id, result_suffix = route.groups()
            state = self.status(review_id)
            if not result_suffix:
                return handler.send(200, state)
            if state["status"] != "completed":
                return handler.send(409 if state["status"] == "failed" else 202, state)
            return handler.send(200, {**state, "result": self.result(review_id)})
        except RequestError as exc:
            headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else {}
            if exc.status == 429:
                headers["Retry-After"] = "5"
            return handler.send(exc.status, {"error": {"code": exc.code, "message": str(exc)}}, headers=headers)
        except OcrUnavailable as exc:
            return handler.send(503, {"error": {"code": "ocr_unavailable", "message": str(exc)}})
        except TimeoutError:
            return handler.send(408, {"error": {"code": "upload_timeout", "message": "读取上传超时。"}})
        except (ValueError, TypeError) as exc:
            return handler.send(400, {"error": {"code": "invalid_request", "message": str(exc)}})
        except OSError:
            return handler.send(500, {"error": {"code": "storage_error", "message": "无法读取或保存本机任务文件。"}})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="配置本机审阅 API 令牌")
    parser.add_argument("--init-token", action="store_true", required=True)
    parser.parse_args()
    init_token(token_path())
    print("API 令牌文件已准备。启动或重启 Agent 后生效。")
