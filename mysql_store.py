"""Persist completed local reviews with the installed MySQL command-line client."""

import argparse
import csv
from getpass import getpass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


DATABASE = "thesis_agent"
SCHEMA = Path(__file__).with_name("mysql_schema.sql")
ANALYSIS_SCHEMA = Path(__file__).with_name("mysql_analysis_schema.sql")


class DatabaseError(RuntimeError):
    pass


def normalize_project_id(value):
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}", value.strip()):
        raise ValueError("项目编号须为 1–48 个英文字母、数字、点、短横线或下划线，且首位为字母或数字。")
    return value.strip()


def sql_text(value):
    # Pass UTF-8 as hex, so even newlines, quotes, and backslashes in material
    # names or report values cannot change the SQL statement.
    return f"CONVERT(X'{value.encode('utf-8').hex()}' USING utf8mb4)"


def insert_rows(table, columns, rows):
    values = [", ".join("NULL" if value is None else sql_text(str(value)) for value in row) for row in rows]
    if not values:
        return ""
    return f"INSERT INTO {table} ({columns}) VALUES\n(" + "),\n(".join(values) + ");"


def json_value(value):
    return json.dumps(value, ensure_ascii=False)


def analysis_details(review_id, report, materials):
    material_rows = [
        (review_id, item["document_id"], item["material_type"], item["role"], item["source_name"],
         item.get("original_path"), json_value(item.get("metadata", {})))
        for item in materials
    ]
    finding_rows, evidence_rows = [], []
    references = {ref["reference"]: ref for ref in report.get("knowledge", {}).get("references", [])}
    for field, default_type in (("checks", "content_check"), ("findings", "reported_finding")):
        for item in report.get(field, []):
            number = len(finding_rows) + 1
            detail = {key: value for key, value in item.items() if key != "evidence"}
            finding_rows.append((review_id, number, item.get("finding_type", default_type), item.get("rule_id"),
                                 item.get("status"), item.get("title") or item.get("issue"), json_value(detail)))
            sources = [("material", source["document_id"], source) for source in item.get("evidence", [])]
            sources += [("knowledge", None, references[key]) for key in item.get("knowledge_ids", [])]
            evidence_rows.extend((review_id, number, ordinal, kind, document_id, json_value(source))
                                 for ordinal, (kind, document_id, source) in enumerate(sources, 1))
    return [
        insert_rows("review_materials", "review_id, document_id, material_type, role, source_name, original_path, metadata", material_rows),
        insert_rows("review_findings", "review_id, finding_number, finding_type, check_id, status, title, detail", finding_rows),
        insert_rows("review_evidence", "review_id, finding_number, evidence_number, source_type, document_id, source", evidence_rows),
    ]


def protect_options(path):
    if os.name != "nt":
        path.chmod(0o600)
        return
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        identity = subprocess.check_output(["whoami.exe", "/user", "/fo", "csv", "/nh"], creationflags=flags)
        sid = next(csv.reader([identity.decode("mbcs").strip()]))[1]
        if not re.fullmatch(r"S-1-[0-9-]+", sid):
            raise ValueError("Invalid Windows user identifier")
        result = subprocess.run(["icacls.exe", str(path), "/inheritance:r", "/grant:r",
                                 f"*{sid}:(F)", "*S-1-5-18:(F)", "*S-1-5-32-544:(F)"],
                                capture_output=True, creationflags=flags, timeout=10)
        if result.returncode:
            raise OSError("icacls failed")
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as exc:
        raise DatabaseError("无法限制本机凭据文件的访问权限，未保存密码。") from exc


class ReviewStore:
    def __init__(self, executable=None, options=None):
        self.executable = executable or os.getenv("THESIS_MYSQL_EXE") or shutil.which("mysql")
        if not self.executable:
            base = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "MySQL"
            self.executable = next(iter(sorted(base.glob("MySQL Server */bin/mysql.exe"), reverse=True)), None)
        local_data = Path(os.environ.get("LOCALAPPDATA", Path.home()))
        self.options = Path(options or os.getenv("THESIS_MYSQL_OPTIONS") or local_data / "ThesisAgent" / "mysql-client.cnf").resolve()

    def initialize(self):
        self.execute(SCHEMA.read_text(encoding="utf-8"), schema=False)
        # Existing installations retain all data. Old rows stay unassigned.
        column = self.execute("SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() "
                              "AND TABLE_NAME='review_runs' AND COLUMN_NAME='project_id';").strip()
        if column == "0":
            self.execute("ALTER TABLE review_runs ADD COLUMN project_id VARCHAR(48) CHARACTER SET ascii COLLATE ascii_bin NULL;")
        index = self.execute("SELECT COUNT(*) FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() "
                             "AND TABLE_NAME='review_runs' AND INDEX_NAME='ix_review_project';").strip()
        if index == "0":
            self.execute("ALTER TABLE review_runs ADD INDEX ix_review_project (project_id, saved_at, review_id);")
        self.execute(ANALYSIS_SCHEMA.read_text(encoding="utf-8"))

    def execute(self, sql, *, schema=True):
        if not self.executable:
            raise DatabaseError("找不到已安装的 mysql 客户端，请设置 THESIS_MYSQL_EXE。")
        if not self.options.is_file():
            raise DatabaseError("缺少本机 MySQL 连接配置，请先运行 mysql_store.py --configure。")
        args = [str(self.executable), f"--defaults-file={self.options}", "--no-login-paths", "--protocol=TCP",
                "--default-character-set=utf8mb4", "--connect-timeout=5", "--batch", "--raw", "--skip-column-names"]
        if schema:
            args.append(f"--database={DATABASE}")
        environment = {k: v for k, v in os.environ.items() if k.upper() != "MYSQL_PWD"}
        try:
            result = subprocess.run(args, input=sql.encode("utf-8"), capture_output=True, timeout=20,
                                    env=environment, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as exc:
            raise DatabaseError("MySQL 操作超时，未确认数据库写入。可按审阅编号查询核实。") from exc
        except OSError as exc:
            raise DatabaseError("无法启动 MySQL 客户端。") from exc
        if result.returncode:
            matches = re.findall(rb"\bERROR (\d+)\b", result.stderr)
            code = matches[-1].decode() if matches else "未知"
            messages = {"1045": "账号认证失败", "1044": "账号无数据库访问权限", "1049": "目标数据库尚未初始化",
                        "1142": "账号无相应的表权限", "1146": "审阅表尚未初始化", "2003": "无法连接到 MySQL 服务"}
            raise DatabaseError(f"MySQL {messages.get(code, '操作未完成')}（错误码 {code}）。")
        return result.stdout.decode("utf-8")

    def save(self, directory, materials):
        report_path = directory / "report.md"
        report = (directory / "report.json").read_text(encoding="utf-8")
        parsed = json.loads(report)
        date = parsed["review_date"]
        project = normalize_project_id(parsed.get("project_id"))
        typed_materials = [{"material_type": "document", **item} for item in materials]
        values = (directory.name, date, "completed", json_value(typed_materials),
                  report, str(report_path.resolve()), str((directory / "trace.jsonl").resolve()), project)
        parent = insert_rows("review_runs", "review_id, review_date, review_status, materials, result, report_path, trace_path, project_id",
                             [values])
        details = analysis_details(directory.name, parsed, typed_materials)
        self.execute("\n".join(statement for statement in ("START TRANSACTION;", parent, *details, "COMMIT;") if statement))

    def query(self, *, review_id=None, project_id=None, limit=10, include_result=False):
        if not 1 <= limit <= 100:
            raise ValueError("查询条数须在 1 至 100 之间。")
        fields = ["review_id", "project_id", "review_date", "review_status", "materials", "report_path", "trace_path", "saved_at"]
        if review_id or include_result:
            fields.append("result")
        projection = ", ".join(f"'{field}', {field}" for field in fields)
        filters = [f"review_id={sql_text(review_id)}"] if review_id else []
        if project_id is not None:
            project = normalize_project_id(project_id)
            if not project:
                raise ValueError("查询历史需要明确的项目编号。")
            # Use the project's ASCII binary collation, preserving case and exact identity.
            filters.append(f"project_id=CONVERT({sql_text(project)} USING ascii) COLLATE ascii_bin")
            filters.append("review_status='completed'")
        where = " WHERE " + " AND ".join(filters) if filters else ""
        rows = self.execute(f"SELECT JSON_OBJECT({projection}) FROM review_runs{where} ORDER BY saved_at DESC, review_id DESC LIMIT {limit};\n")
        return [json.loads(line) for line in rows.split("\n") if line.strip()]


def configure(store, port, user):
    if not 1 <= port <= 65535 or not re.fullmatch(r"[A-Za-z0-9_.-]+", user):
        raise ValueError("请提供有效的本机 MySQL 端口和账号。")
    if store.options.exists():
        raise DatabaseError("连接配置已存在。本命令不会覆盖。可使用现有配置执行 --init。")
    password = getpass("MySQL password (hidden): ")
    if not password or any(ch in password for ch in "\r\n\x00"):
        raise ValueError("密码不能为空或包含换行。")
    value = password.replace("\\", "\\\\").replace('"', '\\"')
    store.options.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="mysql-", suffix=".cnf", dir=store.options.parent)
    candidate = Path(temporary)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            protect_options(candidate)
            handle.write(f'[client]\nhost=127.0.0.1\nport={port}\nuser={user}\npassword="{value}"\n')
        setup = ReviewStore(store.executable, candidate)
        print("MySQL 版本与登录账号：" + setup.execute("SELECT VERSION(), CURRENT_USER();\n", schema=False).strip())
        setup.initialize()
        # A separate initializer must not silently overwrite a saved config.
        os.link(candidate, store.options)
    finally:
        candidate.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description="初始化或查询本机 MySQL 审阅记录")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--configure", action="store_true")
    action.add_argument("--init", action="store_true")
    action.add_argument("--id", dest="review_id")
    action.add_argument("--project", dest="project_id", help="按精确项目编号查询审阅历史")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--include-result", action="store_true", help="同时返回每次分析原有的结构化结果和证据")
    parser.add_argument("--port", type=int, default=3306, help="配置时所用端口")
    parser.add_argument("--user", default="root", help="配置时所用账号")
    args = parser.parse_args()
    store = ReviewStore()
    try:
        if args.configure:
            configure(store, args.port, args.user)
        elif args.init:
            store.initialize()
        else:
            rows = store.query(review_id=args.review_id, project_id=args.project_id, limit=args.limit,
                               include_result=args.include_result)
            print(json.dumps(rows, ensure_ascii=False, indent=2))
            if args.review_id and not rows:
                raise SystemExit(2)
    except (DatabaseError, ValueError, OSError) as exc:
        print(f"数据库操作失败：{exc}" if isinstance(exc, (DatabaseError, ValueError)) else "数据库操作失败：无法读写本机配置。")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
