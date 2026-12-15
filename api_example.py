"""Submit DOCX, chat screenshots or code ZIPs and wait for the local result."""

import argparse
import json
from pathlib import Path
import secrets
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from chat_ocr import IMAGE_FORMATS

from review_api import COLLECTION, MAX_FILES, MAX_FILE_BYTES, load_token, token_path


def multipart(fields, files):
    boundary = secrets.token_hex(24)
    buffer = bytearray()

    def part(header, content):
        buffer.extend(f"--{boundary}\r\n{header}\r\n\r\n".encode("utf-8"))
        buffer.extend(content)
        buffer.extend(b"\r\n")

    for key, value in fields.items():
        part(f'Content-Disposition: form-data; name="{key}"', value.encode("utf-8"))
    for filename, data in files:
        if any(char in filename for char in "\r\n"):
            raise ValueError("文件名不能包含换行。")
        quoted_name = filename.replace("\\", "\\\\").replace('"', '\\"')
        suffix = Path(filename).suffix.lower()
        mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".zip": "application/zip"}.get(
            suffix, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        part(f'Content-Disposition: form-data; name="files"; filename="{quoted_name}"\r\n'
             f"Content-Type: {mime}", data)
    buffer.extend(f"--{boundary}--\r\n".encode("ascii"))
    return f"multipart/form-data; boundary={boundary}", bytes(buffer)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--project-id")
    parser.add_argument("--review-date")
    parser.add_argument("--port", default=8765, type=int)
    parser.add_argument("--timeout", default=300, type=int)
    args = parser.parse_args()
    token = load_token(token_path())
    if not token:
        parser.error("无法读取本机 API 令牌文件。")
    if not 1 <= len(args.files) <= MAX_FILES or any(
            p.suffix.lower() not in {".docx", ".zip", *IMAGE_FORMATS} or p.stat().st_size > MAX_FILE_BYTES for p in args.files):
        parser.error("请提交 1–10 个 DOCX、PNG、JPG、JPEG 或代码 ZIP，每个不超过 2 MB。")
    if not 1 <= args.port <= 65535 or args.timeout < 1:
        parser.error("端口或等待时间无效。")
    fields = {name: value for name, value in (("project_id", args.project_id), ("review_date", args.review_date)) if value}
    media, body = multipart(fields, [(path.name, path.read_bytes()) for path in args.files])
    origin = f"http://127.0.0.1:{args.port}"
    opener = build_opener(ProxyHandler({}))
    authorization = {"Authorization": "Bearer " + token.decode("ascii")}

    def request(path, *, data=None, headers=None):
        with opener.open(Request(origin + path, data, {**authorization, **(headers or {})}), timeout=20) as response:
            return json.load(response)

    try:
        submission = request(COLLECTION, data=body, headers={"Content-Type": media})
        status_path = f"{COLLECTION}/{submission['review_id']}"
        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline:
            state = request(status_path)
            if state["status"] == "failed":
                raise SystemExit(json.dumps(state, ensure_ascii=False))
            if state["status"] == "completed":
                print(json.dumps(request(status_path + "/result"), ensure_ascii=False, indent=2))
                return
            time.sleep(2)
        raise SystemExit(f"等待超时，可继续查询 {status_path}。")
    except HTTPError as exc:
        raise SystemExit(f"HTTP {exc.code} {exc.read().decode('utf-8', errors='replace')}") from None


if __name__ == "__main__":
    main()
