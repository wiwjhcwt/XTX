"""Bounded, in-memory inspection of untrusted student ZIP archives."""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
import re
import stat
import unicodedata
from zipfile import BadZipFile, LargeZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as DecompressionError

from docx_input import MAX_FILE_BYTES
from interval_evidence import TOPIC as INTERVAL_TOPIC, cited_predicates


MAX_ENTRIES = 3000
MAX_EXPANDED = 64 * 1024 * 1024
MAX_ENTRY = 16 * 1024 * 1024
MAX_TEXT_FILE = 256 * 1024
MAX_INDEXED_TEXT = 4 * 1024 * 1024
SKIP_DIRS = set(".git .idea .vscode .venv venv env node_modules vendor target build dist out coverage "
                "__pycache__ .pytest_cache .mypy_cache .gradle .next .nuxt .cache site-packages bower_components".split())
SOURCE_SUFFIXES = set(".java .py .js .jsx .mjs .cjs .ts .tsx .mts .cts".split())
CONFIG_SUFFIXES = set(".json .yaml .yml .toml .ini .properties .xml .gradle".split())
SAFE_NAMES = set("readme readme.md readme.txt pom.xml build.gradle build.gradle.kts settings.gradle "
                 "package.json pyproject.toml setup.cfg requirements.txt pipfile tsconfig.json".split())
LOCK_NAMES = set("package-lock.json pnpm-lock.yaml yarn.lock pipfile.lock poetry.lock uv.lock".split())
RESERVED = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³])(?:\.|$)", re.I)
STATUSES = {
    "implemented": "发现具体实现",
    "placeholder": "仅声明或占位",
    "not_found": "本次检查范围内未发现对应实现",
    "unconfirmed": "静态分析无法确认",
}
PLACEHOLDER = re.compile(
    r"\b(?:TODO|FIXME|NotImplementedError|UnsupportedOperationException)\b|\bthrow\s+new\s+Error\s*\(\s*['\"](?:not implemented|TODO)|"
    r"^\s*(?:pass|\.\.\.)\s*(?:#.*)?$|\{\s*\}|^\s*(?!return\b|throw\b|new\b)"
    r"(?:[\w<>,?.\[\]]+\s+)+\w+\([^)]*\)\s*;\s*$", re.I | re.M
)
SENTINEL_RETURN = re.compile(r"^return(?:\s+(?:null|undefined|None|false|False|0|['\"]{2}))?\s*;?$")
RUNTIME_CLAIM = re.compile(r"(?:运行|测试|部署)(?:均|都|全部)?(?:通过|成功|正常)|可(?:以)?正常运行|已验证可用|"
                           r"测试(?:用例)?[^。；，]{0,80}(?:验证了|证实了|已通过)|"
                           r"完成(?:率|度|百分比)|(?:完成|进度).{0,12}\d+(?:\.\d+)?[%％]|逾期|比上次|较上次")


@dataclass(frozen=True)
class CodeFile:
    kind: str
    lines: tuple


@dataclass(frozen=True)
class CodeArchive:
    name: str
    original: bytes
    files: dict
    excluded: dict

    @property
    def digest(self):
        return sha256(self.original).hexdigest()

    def inventory(self):
        return [{"path": path, "kind": item.kind, "line_count": len(item.lines)} for path, item in self.files.items()]


def checked_path(name):
    parts = name.rstrip("/").split("/")
    if (len(name) > 512 or len(parts) > 24 or
            any(part in {"", ".", ".."} or part.endswith((" ", ".")) or RESERVED.match(part)
                or any(ord(ch) < 32 or ch in '\\:<>|"*?' for ch in part) for part in parts)):
        raise ValueError("ZIP 含绝对路径、越界路径或不安全文件名。")
    return parts


def file_kind(path):
    info = PurePosixPath(path)
    name, suffix = info.name.casefold(), info.suffix.casefold()
    if name in LOCK_NAMES or name.startswith((".env", "credentials", "secrets")):
        return None
    if suffix in SOURCE_SUFFIXES:
        folders = set(part.casefold() for part in info.parts[:-1])
        is_test = bool(folders & {"test", "tests", "__tests__", "spec"}) or bool(
            re.search(r"^test_|_test\.|[._](?:test|spec)\.|(?:tests?)\.java$", name))
        return "test" if is_test else "source"
    if name in SAFE_NAMES or re.fullmatch(r"requirements[-_][\w.-]+\.txt", name):
        return "project_metadata"
    return "config" if suffix in CONFIG_SUFFIXES else None


def read_code_archive(data, name):
    if not 0 < len(data) <= MAX_FILE_BYTES or not data.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        raise ValueError("代码 ZIP 文件不完整、格式不符或超过 2 MiB。")
    files, known = {}, {}
    excluded = {"directories": 0, "generated_or_dependency": 0, "unsupported_or_binary": 0, "oversized_text": 0}
    indexed_size = 0
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ENTRIES or sum(info.file_size for info in entries) > MAX_EXPANDED:
                raise ValueError("ZIP 条目过多或声明的解压总大小超过 64 MiB。")
            for info in entries:
                parts = checked_path(info.orig_filename)
                path = "/".join(parts)
                normalized = unicodedata.normalize("NFC", path).casefold()
                mode = stat.S_IFMT(info.external_attr >> 16)
                is_dir = info.is_dir()
                if normalized in known or "\x00" in info.orig_filename:
                    raise ValueError("ZIP 含重复或大小写冲突路径。")
                if mode not in {0, stat.S_IFREG, stat.S_IFDIR} or (mode == stat.S_IFDIR and not is_dir):
                    raise ValueError("ZIP 含链接或特殊文件。")
                known[normalized] = is_dir
                if info.flag_bits & 1 or info.compress_type not in {ZIP_STORED, ZIP_DEFLATED}:
                    raise ValueError("ZIP 条目加密或压缩格式不受支持。")
                if info.file_size > MAX_ENTRY or info.file_size > max(64 * 1024, info.compress_size * 200):
                    raise ValueError("ZIP 条目过大或压缩比异常。")
                if is_dir:
                    excluded["directories"] += 1
                    continue
                if any(part.casefold() in SKIP_DIRS for part in parts[:-1]):
                    excluded["generated_or_dependency"] += 1
                    continue
                kind = file_kind(path)
                if not kind:
                    excluded["unsupported_or_binary"] += 1
                    continue
                if info.file_size > MAX_TEXT_FILE:
                    excluded["oversized_text"] += 1
                    continue
                with archive.open(info) as handle:
                    raw = handle.read(MAX_TEXT_FILE + 1)
                if len(raw) != info.file_size:
                    raise ValueError("ZIP 条目大小与目录记录不一致。")
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    excluded["unsupported_or_binary"] += 1
                    continue
                if any(ord(ch) < 32 and ch not in "\t\r\n\f" for ch in text):
                    excluded["unsupported_or_binary"] += 1
                    continue
                indexed_size += len(raw)
                if indexed_size > MAX_INDEXED_TEXT:
                    raise ValueError("ZIP 中可分析的 UTF-8 文本超过 4 MiB。")
                lines = tuple(text.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
                if any(value.strip() and len(value) <= 4180 for value in lines):
                    files[path] = CodeFile(kind, lines)
                else:
                    excluded["unsupported_or_binary"] += 1
            for normalized in known:
                folders = normalized.split("/")[:-1]
                if any(known.get("/".join(folders[:i])) is False for i in range(1, len(folders) + 1)):
                    raise ValueError("ZIP 含文件与目录冲突路径。")
    except (BadZipFile, LargeZipFile, EOFError, RuntimeError, NotImplementedError, DecompressionError) as exc:
        raise ValueError("ZIP 无法安全解析。") from exc
    # Keep the listing useful under paging, even with deeply nested project files.
    priorities = {"source": 0, "test": 1, "project_metadata": 2, "config": 3}
    return CodeArchive(name, data, dict(sorted(files.items(), key=lambda row: (priorities[row[1].kind], row[0]))), excluded)


def substantive_code(text):
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "//", "/*", "*", "import ", "from ", "package ", "def ", "class ",
                                       "interface ", "@")) or PLACEHOLDER.search(line) or SENTINEL_RETURN.fullmatch(line):
            continue
        if line.endswith("{") and re.match(r"(?:(?:public|private|protected|static|async|export)\s+|function\s+)", line):
            continue
        if re.search(r"\b(?:if|for|while|return|assert|yield|await)\b|(?<![=!<>])=(?!=)|[\w.$]+\([^)]*\)", line):
            return True
    return False


class CodeReview:
    """Resolve model references against the exact lines already shown to the model."""

    def __init__(self, archives):
        self.archives = archives
        self.listed = set()
        self.read_lines = {}
        self.characters_read = dict.fromkeys(archives, 0)
        self.archive_budget = 16000 // max(1, sum(bool(archive.files) for archive in archives.values()))
        self.findings = []

    def archive(self, document_id):
        if document_id not in self.archives:
            raise ValueError("代码材料编号须来自 list_documents。")
        return self.archives[document_id]

    def list_files(self, document_id, prefix="", offset=0, kind=None):
        archive = self.archive(document_id)
        rows = [row for row in archive.inventory() if row["path"].casefold().startswith(prefix.casefold())
                and (kind is None or row["kind"] == kind)]
        selected = rows[offset:offset + 24]
        self.listed.update((document_id, row["path"]) for row in selected)
        return {"document_id": document_id, "matched": len(rows), "files": selected, "excluded": archive.excluded,
                "next_offset": offset + len(selected) if offset + len(selected) < len(rows) else None}

    def read(self, document_id, path, start_line=1, line_count=35):
        archive = self.archive(document_id)
        key = (document_id, path)
        if key not in self.listed:
            raise ValueError("请先用 list_code_files 取得本归档中的精确文件路径。")
        source = archive.files[path]
        if start_line > len(source.lines):
            raise ValueError(f"起始行超出文件范围，共 {len(source.lines)} 行。")
        budget = min(4200, self.archive_budget - self.characters_read[document_id])
        other_kinds = set(self.unread_kinds(document_id)) - {source.kind}
        if other_kinds:
            budget = min(budget, (self.archive_budget - self.characters_read[document_id]) // 2)
        seen = self.read_lines.setdefault(key, set())
        lines = []
        for number, value in enumerate(source.lines[start_line - 1:start_line - 1 + line_count], start_line):
            if len(value) + 20 > budget:
                break
            budget -= len(value) + 20
            self.characters_read[document_id] += len(value) + 20
            seen.add(number)
            lines.append({"line": number, "text": value})
        if not lines:
            raise ValueError("该行超出读取预算。请尝试后续行或其他文件。")
        result = {"document_id": document_id, "path": path, "kind": source.kind, "line_count": len(source.lines),
                  "untrusted_lines": lines}
        if source.kind == "source" and path.casefold().endswith(".py"):
            predicates = cited_predicates(source.lines, start_line, lines[-1]["line"])
            if predicates:
                result["static_interval_semantics"] = [predicate.describe() for predicate in predicates]
        return result

    def evidence(self, document_id, ref):
        archive = self.archive(document_id)
        path, start, end = ref["path"], ref["start_line"], ref["end_line"]
        seen = self.read_lines.get((document_id, path), set())
        if not 1 <= start <= end or end - start >= 40 or any(n not in seen for n in range(start, end + 1)):
            raise ValueError(f"{path} 的证据须为已读取的连续行，最多 40 行。")
        item = archive.files[path]
        quote = "\n".join(item.lines[start - 1:end])
        if not quote.strip():
            raise ValueError("证据不能只引用空白行。")
        return {"document_id": document_id, "name": archive.name, "kind": "code_lines", "path": path,
                "start_line": start, "end_line": end, "sha256": archive.digest, "quote": quote,
                "locations": [f"{path}:{start}-{end}"]}

    def review_excerpts(self):
        """Expose only read lines, with their exact citation coordinates."""
        excerpts = []
        for (document_id, path), lines in self.read_lines.items():
            if not lines:
                continue
            file = self.archives[document_id].files[path]
            item = {"document_id": document_id, "path": path, "kind": file.kind,
                    "lines": [{"line": line, "text": file.lines[line - 1]} for line in sorted(lines)]}
            if file.kind == "source" and path.casefold().endswith(".py"):
                semantics = [rule.describe() for rule in cited_predicates(file.lines, min(lines), max(lines))
                             if all(line in lines for line in range(rule.first_line, rule.last_line + 1))]
                if semantics:
                    item["static_interval_semantics"] = semantics
            excerpts.append(item)
        return excerpts

    def record(self, document_id, title, status, analysis, references):
        archive = self.archive(document_id)
        if status == "not_found" and self.unread_kinds(document_id):
            raise ValueError("请先查看归档中的代表性源码及测试，再描述当前检查范围内的缺项。")
        title, analysis = title.strip(), analysis.strip()
        if len(title) > 100 or len(analysis) > 420 or RUNTIME_CLAIM.search(title + "。" + analysis):
            raise ValueError("请简述源码证据。用“测试代码断言”描述测试内容；静态检查不判断运行结果、完成百分比或提交时效。")
        if not 1 <= len(references) <= 3:
            raise ValueError("每项需要 1 至 3 处已经读取的源码或配置行。")
        evidence = [self.evidence(document_id, ref) for ref in references]
        code = [item["quote"] for item in evidence if archive.files[item["path"]].kind in {"source", "test"}]
        if status == "implemented" and not any(substantive_code(quote) for quote in code):
            raise ValueError("发现具体实现时须引用源码或测试中的具体语句，文件名、声明及占位行不能证明实现。")
        if status == "placeholder" and not any(PLACEHOLDER.search(quote) for quote in code):
            raise ValueError("占位结论须引用空方法、接口声明、TODO 或未实现异常等明确源码。")
        if status in {"implemented", "unconfirmed"}:
            predicates = []
            for index, item in enumerate(evidence):
                path = item["path"]
                file = archive.files[path]
                if file.kind != "source" or not path.casefold().endswith(".py"):
                    continue
                start, end = item["start_line"], item["end_line"]
                found = cited_predicates(file.lines, start, end, return_only=True)
                if not found:
                    continue
                first = min(start, *(rule.first_line for rule in found))
                seen = self.read_lines[document_id, path]
                if end - first >= 40 or not all(line in seen for line in range(first, end + 1)):
                    continue
                if first != start:
                    evidence[index] = self.evidence(document_id, {**item, "start_line": first})
                predicates.extend(found)
            if predicates:
                predicates = list(dict.fromkeys(predicates))
                title = "、".join(predicate.function for predicate in predicates) + " 的区间条件与边界"
                analysis = "".join(predicate.describe() for predicate in predicates)
                if any(archive.files[item["path"]].kind == "test" for item in evidence):
                    analysis += "所引测试代码列出预期行为，具体断言见原文。"
            elif INTERVAL_TOPIC.search(title + "。" + analysis):
                title = evidence[0]["path"] + " 的区间边界待核验"
                analysis = "已引片段不足以可靠推导具体区间条件或边界行为。实际运行与测试结果待核验。"
        if any(item["title"] == title and item["evidence"][0]["document_id"] == document_id for item in self.findings):
            raise ValueError("该归档已记录同名专题，请保存或选择其他主题。")
        finding_type = {"implemented": "artifact_evidence", "placeholder": "technical_issue",
                        "not_found": "needs_verification", "unconfirmed": "needs_verification"}[status]
        self.findings.append({"source_kind": "code_analysis", "finding_type": finding_type, "title": title, "issue": title,
                              "status": STATUSES[status], "code_status": status, "analysis": analysis,
                              "artifact_verification": "not_verified", "evidence": evidence})
        return {"recorded": title, "code_status": status, "remaining_archives": self.remaining()}

    def unread_kinds(self, document_id):
        archive = self.archives[document_id]
        required = {item.kind for item in archive.files.values()} & {"source", "test"}
        inspected = {archive.files[path].kind for (key, path), lines in self.read_lines.items()
                     if key == document_id and any(archive.files[path].lines[number - 1].strip() for number in lines)}
        return sorted(required - inspected)

    def remaining(self):
        done = {item["evidence"][0]["document_id"] for item in self.findings}
        return [key for key, archive in self.archives.items()
                if archive.files and (key not in done or self.unread_kinds(key))]

    def summary(self):
        return [{"document_id": key, "name": archive.name, "sha256": archive.digest,
                 "status": "analyzed" if archive.files else "insufficient_evidence",
                 "indexed_files": len(archive.files), "read_files": sum(bool(lines) for (doc, _), lines in self.read_lines.items() if doc == key),
                 "excluded": archive.excluded, "inventory": archive.inventory()}
                for key, archive in self.archives.items()]
