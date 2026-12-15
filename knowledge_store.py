"""Local policy import and keyword retrieval on the existing MySQL schema."""

import argparse
import hashlib
import json
from pathlib import Path
import re

from docx_input import MAX_FILE_BYTES, read_word
from mysql_store import DatabaseError, ReviewStore, sql_text


SCHEMA = Path(__file__).with_name("knowledge_schema.sql")


class KnowledgeStore:
    def __init__(self, database=None):
        self.database = database if database is not None else ReviewStore()

    def initialize(self):
        self.database.execute(SCHEMA.read_text(encoding="utf-8"))

    def import_file(self, path, *, title, scope, version, confirm_formal=False):
        path = Path(path)
        metadata = [path.name, title.strip(), scope.strip(), version.strip()]
        if any(not value or len(value) > limit for value, limit in zip(metadata, (255, 255, 255, 100))):
            raise ValueError("来源文件名、标题、适用范围和版本必须有效且不可为空。")
        with path.open("rb") as handle:
            data = handle.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise ValueError("规范文件超过 2 MB。")
        if path.suffix.lower() == ".txt":
            body = data.decode("utf-8-sig")
            blocks = [(f"第 {n} 行", line.strip()) for n, line in enumerate(body.splitlines(), 1) if line.strip()]
        elif path.suffix.lower() == ".docx":
            doc = read_word(data, path.name)
            body = doc.text
            blocks = [(b["location"], b["text"]) for b in doc.blocks]
        else:
            raise ValueError("只支持 UTF-8 TXT 或 DOCX。")
        if not blocks or len(body) > 30000:
            raise ValueError("规范须有可检索正文，且不超过 30000 字。")
        if confirm_formal and any("模拟" in value for value in [*metadata, *[text for _, text in blocks[:3]]]):
            raise ValueError("标记为模拟的材料不能确认为正式规范。")
        source_id = hashlib.sha256(json.dumps([*metadata, body], ensure_ascii=False).encode()).hexdigest()
        chunks = []
        for location, content in blocks:
            for start in range(0, len(content), 360):
                text = content[start:start + 360]
                position = location if len(content) <= 360 else f"{location}，第 {start + 1}–{start + len(text)} 字"
                chunks.append((len(chunks) + 1, position, text))
        values = ", ".join(map(sql_text, [source_id, *metadata, body]))
        statements = ["START TRANSACTION;", "INSERT INTO knowledge_sources (source_id, source_file, title, scope, version, body) "
                      f"VALUES ({values}) ON DUPLICATE KEY UPDATE source_id=knowledge_sources.source_id;"]
        for number, position, text in chunks:
            statements.append("INSERT INTO knowledge_chunks (source_id, ordinal, location, excerpt) VALUES "
                              f"({sql_text(source_id)}, {number}, {sql_text(position)}, {sql_text(text)}) "
                              "ON DUPLICATE KEY UPDATE ordinal=knowledge_chunks.ordinal;")
        if confirm_formal:
            self.initialize()
            statements.append("INSERT IGNORE INTO knowledge_formal_confirmations (source_id) "
                              f"VALUES ({sql_text(source_id)});")
        self.database.execute("\n".join([*statements, "COMMIT;"]))
        return {"source_id": source_id, "source_file": path.name, "chunks": len(chunks)}

    def search(self, query, *, source_kind=None):
        terms = list(dict.fromkeys(re.findall(r"[^\W_]+", query.lower())))[:8]
        terms = [term for term in terms if 2 <= len(term) <= 30]
        if not terms:
            raise ValueError("请提供 2 至 30 字的检索关键词，可用空格分隔多词。")
        # Rank by matching keywords, never by apparent authority or version.
        score = " + ".join(f"(LOCATE({sql_text(term)}, c.excerpt) > 0)" for term in terms)
        metadata_hit = " OR ".join(f"LOCATE({sql_text(term)}, s.title) > 0" for term in terms)
        predicates = f"({score}) > 0"
        sources = "FROM knowledge_chunks c JOIN knowledge_sources s ON s.source_id = c.source_id "
        if source_kind == "formal":
            sources += "JOIN knowledge_formal_confirmations f ON s.source_id = f.source_id "
            predicates += " AND LOCATE('模拟', CONCAT_WS(' ',s.source_file,s.title,s.scope,s.version)) = 0"
        elif source_kind == "simulation":
            predicates += " AND LEFT(s.title, 4) = '【模拟】'"
        rows = self.database.execute(
            "SELECT JSON_OBJECT('chunk_id', CONCAT(s.source_id, ':', c.ordinal), 'source_id', s.source_id, "
            "'title', s.title, 'source_file', s.source_file, 'scope', s.scope, 'version', s.version, "
            "'location', c.location, 'excerpt', c.excerpt) " + sources +
            f"WHERE {predicates} ORDER BY ({score}) DESC, ({metadata_hit}) DESC, s.source_id, c.ordinal LIMIT 3;"
        )
        found = [json.loads(line) for line in rows.split("\n") if line.strip()]
        # Count every matching source, including candidates below the display limit.
        count = self.database.execute(f"SELECT COUNT(DISTINCT s.source_id) {sources}WHERE {predicates};").strip()
        return found, int(count)


def main():
    parser = argparse.ArgumentParser(description="导入和查询本机 MySQL 通用规范")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--init", action="store_true")
    action.add_argument("--import-file", type=Path)
    action.add_argument("--search")
    parser.add_argument("--title")
    parser.add_argument("--scope")
    parser.add_argument("--version")
    parser.add_argument("--confirm-formal", action="store_true", help="确认本次导入的是已核实来源及版本的正式规范")
    args = parser.parse_args()
    store = KnowledgeStore()
    try:
        if args.init:
            store.initialize()
            print("知识库表已初始化。")
        elif args.import_file:
            if not all((args.title, args.scope, args.version)):
                parser.error("导入须指定 --title、--scope、--version")
            print(json.dumps(store.import_file(args.import_file, title=args.title, scope=args.scope,
                                               version=args.version, confirm_formal=args.confirm_formal), ensure_ascii=False, indent=2))
        else:
            rows, count = store.search(args.search)
            data = {"results": rows, "matching_sources": count}
            if not rows:
                data["note"] = "未检索到相关规范，不能据此补充审阅要求。"
            print(json.dumps(data, ensure_ascii=False, indent=2))
    except (DatabaseError, ValueError, OSError) as exc:
        print(f"知识库操作未完成：{exc}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
