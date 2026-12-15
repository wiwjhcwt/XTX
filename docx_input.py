"""Read local Word uploads and retain original document positions."""

import base64
import binascii
from dataclasses import dataclass, field, replace
from io import BytesIO
from pathlib import PureWindowsPath
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
from zlib import error as DecompressionError


ROLE_LABELS = {"task_book": "任务书", "proposal": "开题报告", "progress": "阶段进度", "other": "其他／无法识别"}
ROLES = {role: f"{label}.docx" for role, label in ROLE_LABELS.items() if role != "other"}
ROLE_NAMES = {
    "task_book": r"任务书|任务下达",
    "proposal": r"开题(?:报告|材料|方案)?|立项报告",
    "progress": r"阶段(?:性)?(?:进度|报告|汇报)|进度(?:报告|汇报|记录)|中期(?:检查|报告|进展)|周报",
}
CONTENT_MARKERS = {
    "task_book": (r"任务书要求|任务要求|下达任务", r"验收指标|验收要求|应提交", r"基本任务|主要任务|数据要求"),
    "proposal": (r"选题背景|研究背景|研究意义", r"拟采用|拟开展|技术路线", r"开题计划|验收方案|数据方案|预期成果"),
    "progress": (r"阶段(?:汇报|检查)日期|进度自述|学生自述", r"我已完成|目前已完成|已完成工作", r"尚未开始|尚未完成|未随本次材料提交|下一阶段计划"),
}
MAX_FILES = 10
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_UPLOAD_BYTES = MAX_FILES * (4 * ((MAX_FILE_BYTES + 2) // 3) + 2048)
MAX_XML_BYTES = 4 * 1024 * 1024
NAMESPACES = {"http://schemas.openxmlformats.org/wordprocessingml/2006/main",
              "http://purl.oclc.org/ooxml/wordprocessingml/main"}


@dataclass(frozen=True)
class WordDocument:
    name: str
    blocks: tuple
    role: str = "other"
    original: bytes = field(default=b"", repr=False)

    @property
    def text(self):
        return "\n".join(block["text"] for block in self.blocks)

    def locations(self, quote):
        return [block["location"] for block in self.blocks if quote in block["text"]]


def read_word(data, name):
    if not 0 < len(data) <= MAX_FILE_BYTES:
        raise ValueError("文件大小必须在 2 MB 以内。")
    try:
        with ZipFile(BytesIO(data)) as archive:
            if archive.namelist().count("word/document.xml") != 1:
                raise ValueError("文件缺少唯一的 Word 正文。")
            part = archive.getinfo("word/document.xml")
            if part.file_size > MAX_XML_BYTES:
                raise ValueError("Word 正文解压后过大。")
            with archive.open(part) as source:
                xml = source.read(MAX_XML_BYTES + 1)
        if len(xml) > MAX_XML_BYTES:
            raise ValueError("Word 正文解压后过大。")
        if b"<!DOCTYPE" in xml.replace(b"\x00", b"").upper():
            raise ValueError("Word 正文包含不支持的 XML 声明。")
        root = ET.fromstring(xml)
    except (BadZipFile, ET.ParseError, RuntimeError, NotImplementedError, OSError, LookupError, DecompressionError) as exc:
        raise ValueError("无法解析 Word 文件，请上传未加密的有效 DOCX。") from exc
    namespace, _, kind = root.tag.lstrip("{").partition("}")
    if namespace not in NAMESPACES or kind != "document":
        raise ValueError("文件的 Word 正文格式无效。")

    def tag(local):
        return f"{{{namespace}}}{local}"

    body = root.find(tag("body"))
    if body is None:
        raise ValueError("找不到 Word 正文。")
    blocks = []

    def children(parent, kinds):
        for node in parent:
            if node.tag in kinds:
                yield node
            elif node.tag in {tag("sdt"), tag("sdtContent"), tag("customXml"), tag("ins")}:
                yield from children(node, kinds)

    def paragraph_text(node):
        for child in node:
            if child.tag == tag("t"):
                yield child.text or ""
            elif child.tag == tag("tab"):
                yield "\t"
            elif child.tag in {tag("br"), tag("cr")} and child.get(tag("type"), "textWrapping") == "textWrapping":
                yield "\n"
            elif child.tag in inline_containers:
                yield from paragraph_text(child)

    def visit(parent, container=""):
        paragraphs = tables = 0
        for node in children(parent, {tag("p"), tag("tbl")}):
            if node.tag == tag("p"):
                paragraphs += 1
                text = "".join(paragraph_text(node)).strip()
                if text:
                    position = f"{container}第 {paragraphs} 段" if container else f"正文第 {paragraphs} 段"
                    blocks.append({"location": position, "text": text})
            else:
                tables += 1
                for row_number, row in enumerate(children(node, {tag("tr")}), 1):
                    for cell_number, cell in enumerate(children(row, {tag("tc")}), 1):
                        visit(cell, f"{container}表 {tables} 第 {row_number} 行第 {cell_number} 个单元格 / ")

    inline_containers = {tag(x) for x in ("r", "hyperlink", "ins", "moveTo", "sdt", "sdtContent", "smartTag", "fldSimple", "customXml")}
    try:
        visit(body)
    except RecursionError as exc:
        raise ValueError("Word 正文嵌套过深。") from exc
    if not blocks:
        raise ValueError("正文和表格中没有可读取的文字。")
    return WordDocument(name, tuple(blocks), original=data)


def classify_word(doc):
    headings = [block["text"] for block in doc.blocks if block["location"].startswith("正文")][:4]
    scores = {}
    signals = {}
    for role, pattern in ROLE_NAMES.items():
        title_match = any(len(line) <= 85 and re.search(pattern, line) for line in headings)
        name_match = bool(re.search(pattern, doc.name))
        content_matches = sum(bool(re.search(marker, doc.text)) for marker in CONTENT_MARKERS[role])
        scores[role] = 7 * title_match + 3 * name_match + 2 * content_matches
        signals[role] = [label for found, label in ((title_match, "正文开头"), (name_match, "文件名"), (content_matches, "内容线索")) if found]
    first, second, _ = sorted(scores, key=scores.get, reverse=True)
    if scores[first] < 3 or scores[first] - scores[second] < 2:
        return "other", "线索不足或类型冲突，请核对。"
    return first, "参考线索：" + "、".join(signals[first]) + "。"


def read_uploads(files):
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
        raise ValueError(f"请选择 1 至 {MAX_FILES} 份 DOCX 文件。")
    documents = []
    for index, item in enumerate(files, 1):
        name = f"第 {index} 份文件"
        try:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not isinstance(item.get("content"), str):
                raise ValueError("上传文件信息不完整。")
            name = PureWindowsPath(item["name"]).name
            if not name.lower().endswith(".docx") or len(name) > 255 or not name.isprintable():
                raise ValueError("请选择扩展名为 .docx 的文件。")
            try:
                data = base64.b64decode(item["content"], validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError("上传内容不完整，请重新选择文件。") from exc
            documents.append(read_word(data, name))
        except ValueError as exc:
            raise ValueError(f"{name}：{exc}") from exc
    if sum(len(doc.text) for doc in documents) > 30000:
        raise ValueError("DOCX 提取后的文字合计不能超过 30000 字。")
    return documents


def parse_uploads(files):
    return assign_roles(read_uploads(files), [file.get("role") for file in files])


def assign_roles(uploads, roles):
    documents = {}
    counts = {}
    if len(uploads) != len(roles):
        raise ValueError("分类覆盖数量必须与文件数一致。")
    for doc, role in zip(uploads, roles):
        if not isinstance(role, str) or role not in ROLE_LABELS:
            raise ValueError(f"{doc.name}：请先识别并确认材料类型。")
        counts[role] = counts.get(role, 0) + 1
        suffix = f"-{counts[role]}" if counts[role] > 1 else ""
        label = "其他材料" if role == "other" else ROLE_LABELS[role]
        documents[f"{label}{suffix}.docx"] = replace(doc, role=role)
    return documents
