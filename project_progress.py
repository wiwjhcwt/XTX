"""Ground longitudinal comparisons in current and saved material evidence."""

import re

from chat_analysis import ATTRIBUTION
from code_zip import PLACEHOLDER, file_kind, substantive_code


PROGRESS_OUTCOMES = {
    "new_progress": "新增进展",
    "improved": "有改善证据",
    "still_present": "问题仍存在",
    "no_new_evidence": "暂无新的证据",
    "unconfirmed": "待核验",
}
OUTCOME_NOTES = {
    "new_progress": "本轮出现了新的材料证据，实际运行结果待核验。",
    "improved": "本轮材料支持此前问题有所改善，实际运行结果待核验。",
    "still_present": "本轮材料仍支持该问题，判断范围限于已引证据。",
    "no_new_evidence": "本轮未提供该事项的新证据，无法据此判断是否有进展或退步。",
    "unconfirmed": "现有材料不足以确认变化，仍需核验。",
}
ARTIFACT = {"implementation", "test_code", "document_result"}
ISSUE = {"placeholder", "document_problem"}
BASIS_LABELS = {
    "self_report": "自述", "guidance": "指导消息", "implementation": "实现代码", "test_code": "测试代码",
    "placeholder": "占位代码", "code_excerpt": "代码片段", "document": "文档原文",
    "document_problem": "文档问题证据", "document_result": "成果文档记载",
}
REPAIR_ASSERTION = re.compile(r"(?:已|已经|彻底)(?:解决|修好|修复)")
CLAIM_CONFLICT = re.compile(r"与(?:历史|此前|上轮|前轮|前次|自述|声称|声明)[^。；]{0,24}(?:不一致|不符|矛盾|冲突)")
UNCERTAIN_MATCH = re.compile(r"(?:无法|不能|尚不能|难以)(?:可靠)?(?:关联|对应|确认.{0,10}同一)|同一(?:功能|模块|问题)待确认")
UNCERTAIN_VERDICT = re.compile(
    r"(?:出现|发生|功能|证据显示|判断为|认定为)(?:了|明显|实际)?(?:退步|倒退|回退)|"
    r"已核验|实际(?:已|已经)完成|(?:运行|测试|部署)(?:均|都|已|已经)?(?:通过|成功|正常)|可(?:以)?正常运行|已验证可用|"
    r"(?:经|通过)(?:实测|测试|运行)证实|测试[^。；]{0,50}(?:验证了|证实了)|"
    r"完成(?:率|度|百分比)|(?:完成|进度).{0,12}\d+(?:\.\d+)?[%％]|逾期")


def classify_basis(finding, ev):
    kind = ev.get("kind")
    if kind in {"chat_ocr", "student_statement"}:
        return "self_report" if ev.get("speaker_role") != "mentor" else "guidance"
    if kind == "code_lines":
        category = file_kind(ev.get("path", ""))
        placeholder = finding.get("code_status") == "placeholder" or finding.get("outcome") == "placeholder"
        implementation = finding.get("code_status") == "implemented" or finding.get("outcome") in {"implementation", "partial"}
        if category == "test" and substantive_code(ev["quote"]):
            return "test_code"
        if category == "source" and placeholder and PLACEHOLDER.search(ev["quote"]):
            return "placeholder"
        if category == "source" and implementation and substantive_code(ev["quote"]):
            return "implementation"
        return "code_excerpt"
    if kind == "deliverable_document":
        return "document_result"
    if finding.get("status") == "需修改":
        return "document_problem"
    return "document"


def evidence_rows(report):
    """Use material-backed findings only. Progress summaries never become fresh evidence."""
    rows, seen = [], set()
    for finding in (*report.get("checks", []), *report.get("findings", [])):
        if finding.get("source_kind") == "project_progress":
            continue
        for ev in finding.get("evidence", []):
            if not ev.get("quote") or not ev.get("document_id") or not ev.get("locations"):
                continue
            key = ev["document_id"], ev["quote"], str(ev["locations"])
            if key in seen:
                continue
            seen.add(key)
            rows.append({"basis": classify_basis(finding, ev), "evidence": ev,
                         "topic": finding.get("title") or finding.get("issue") or finding.get("analysis", "")})
    rows.sort(key=lambda row: row["basis"] not in ARTIFACT | ISSUE | {"self_report"})
    return rows


def catalog(records, prefix, *, per_record):
    entries = {}
    for review_id, rows in records:
        for row in rows[:per_record]:
            entries[f"{prefix}{len(entries) + 1}"] = {**row, **({"review_id": review_id} if review_id else {})}
    return entries


def model_catalog(entries):
    return [{"ref": ref, **({"review_id": row["review_id"]} if "review_id" in row else {}),
             "basis": row["basis"], "topic": row["topic"][:100],
             "location": (row["evidence"].get("path") or row["evidence"].get("message_id") or
                          row["evidence"].get("name") or row["evidence"]["document_id"])[:160],
             "excerpt": row["evidence"]["quote"][:320]} for ref, row in entries.items()]


def new_artifact_refs(past, current):
    previous_quotes = {row["evidence"]["quote"].strip() for row in past.values() if row["basis"] in ARTIFACT}
    return {ref for ref, row in current.items()
            if row["basis"] in ARTIFACT and row["evidence"]["quote"].strip() not in previous_quotes}


def available_outcomes(past, current):
    bases = {row["basis"] for row in current.values()}
    allowed = {"no_new_evidence", "unconfirmed"}
    if new_artifact_refs(past, current):
        allowed.add("new_progress")
        if any(row["basis"] in ISSUE for row in past.values()):
            allowed.add("improved")
    if bases & ISSUE:
        allowed.add("still_present")
    return [name for name in PROGRESS_OUTCOMES if name in allowed]


def history_links(snapshots, past):
    """Follow previously established evidence links within the queried records."""
    def key(review_id, ev):
        return review_id, ev.get("document_id"), ev.get("quote"), ev.get("message_id"), ev.get("path"), ev.get("start_line")

    known = {key(row["review_id"], row["evidence"]): ref for ref, row in past.items()}
    links = {}
    for review_id, report in snapshots:
        for finding in report.get("findings", []):
            if finding.get("source_kind") != "project_progress" or finding.get("outcome") not in {"still_present", "improved"}:
                continue
            predecessors = [known[key(ev["review_id"], ev)] for ev in finding.get("historical_evidence", [])
                            if "review_id" in ev and key(ev["review_id"], ev) in known]
            for ev in finding.get("evidence", []):
                if ref := known.get(key(review_id, ev)):
                    links.setdefault(ref, []).extend(predecessors)
    return links


def record_comparison(item, past, current, links=None):
    status = item["outcome"]
    title, analysis = item["title"].strip(), item.get("analysis", "").strip()
    prose = title + "。" + analysis
    if (len(title) > 100 or len(analysis) > 380 or UNCERTAIN_VERDICT.search(prose) or
            any(REPAIR_ASSERTION.search(sentence) and not ATTRIBUTION.search(sentence)
                for sentence in re.split(r"[。；！？\n]", prose))):
        raise ValueError("只比较材料证据，不判断运行验证、问题解决、退步或时效。")
    h_refs, c_refs = [list(dict.fromkeys(item[key])) for key in ("history_refs", "current_refs")]
    if len(h_refs) > 8 or len(c_refs) > 6:
        raise ValueError("只选同一事项的证据，历史最多 8 条，本次最多 6 条。")
    if ((not h_refs and (status != "new_progress" or not past)) or
            any(ref not in past for ref in h_refs) or any(ref not in current for ref in c_refs)):
        raise ValueError("引用必须使用本次 read_progress_evidence 返回的 H 和 C 编号。")
    before, now = [past[key] for key in h_refs], [current[key] for key in c_refs]
    if (status == "unconfirmed" and CLAIM_CONFLICT.search(analysis) and not UNCERTAIN_MATCH.search(analysis)
            and any(row["basis"] == "self_report" for row in before)
            and any(row["basis"] == "placeholder" for row in now)
            and not any(row["basis"] == "implementation" for row in now)):
        # A matched stub establishes the submission-side problem even though the earlier claim is unverified.
        status = "still_present"
    new_artifact = bool(new_artifact_refs(past, {ref: current[ref] for ref in c_refs}))
    if status in {"improved", "new_progress"} and not new_artifact:
        raise ValueError("所选证据没有新增的实现、测试或成果文档原文。请引用新增证据，或改用暂无新的证据／待核验。")
    if status == "improved" and not any(row["basis"] in ISSUE for row in before):
        raise ValueError("有改善证据须同时引用此前的占位或明确的问题原文。")
    if status == "improved" and any(row["basis"] == "placeholder" for row in before) and not any(
            row["basis"] == "implementation" for row in now):
        raise ValueError("判断该占位问题有改善须引用本轮实际实现，测试代码只能证明新增了测试证据。")
    if status == "still_present" and not any(row["basis"] in ISSUE for row in now):
        raise ValueError("问题仍存在须引用本轮占位或明确的问题原文；未再次上传和学生自述均不足。")
    if links and status in {"improved", "still_present", "no_new_evidence"}:
        linked = list(dict.fromkeys([*h_refs, *(older for ref in h_refs for older in links.get(ref, []))]))[:8]
        before = [past[ref] for ref in linked]
    if status == "no_new_evidence":
        # No new evidence is a limit of the submission, not a claim of unchanged project state.
        analysis = "本轮材料没有可用于判断该历史事项变化的更新。"
    if status == "unconfirmed" and not now:
        analysis = "本轮没有可可靠关联到该历史事项的直接证据。"
    if not analysis:
        previous = "、".join(dict.fromkeys(BASIS_LABELS[row["basis"]] for row in before)) or "无可对应引文"
        current_types = "、".join(dict.fromkeys(BASIS_LABELS[row["basis"]] for row in now)) or "无可对应引文"
        analysis = f"历史依据为{previous}。本次依据为{current_types}。"
    return {"source_kind": "project_progress", "finding_type": "needs_verification" if status not in
            {"new_progress", "improved"} else "artifact_evidence", "title": title, "issue": title,
            "status": PROGRESS_OUTCOMES[status], "outcome": status, "analysis": analysis,
            "conclusion": OUTCOME_NOTES[status], "artifact_verification": "not_verified",
            "history_review_ids": list(dict.fromkeys(row["review_id"] for row in (before or past.values()))),
            "historical_evidence": [{"review_id": row["review_id"], "basis": row["basis"], **row["evidence"]} for row in before],
            "evidence": [{"basis": row["basis"], **row["evidence"]} for row in now]}
