"""Compact project history and evidence gates for comparing review rounds."""

import re

from mysql_store import DatabaseError


OUTCOMES = {"evidence_of_fix": "有整改证据", "still_present": "仍存在", "unconfirmed": "证据不足，待确认"}
MINIMUM = re.compile(r"(?:至少|不少于|不低于)\s*(\d+)\s*([^\d，。；、,;\n]{2,36})")
QUANTITY = re.compile(r"(?:^|[。；;\n])\s*(?:计划|拟|将)(?:测试|覆盖|构造|提供|完成)\s*(\d+)\s*([^\d，。；、,;\n]{2,36})")
SELF_REPORT = re.compile(r"(?:已|完成|已经).{0,6}(?:整改|修正|修复)|(?:整改|修正|修复).{0,6}(?:已|完成)")


def minimum_plan_checks(task_quotes, proposal_quotes):
    """Pair unambiguous quantities for the same metric in the cited sources."""
    limits, planned = {}, {}
    for quotes, pattern, values in ((task_quotes, MINIMUM, limits), (proposal_quotes, QUANTITY, planned)):
        for evidence in quotes:
            if pattern is QUANTITY and SELF_REPORT.search(evidence["quote"]):
                continue
            for match in pattern.finditer(evidence["quote"]):
                values.setdefault(match[2].strip(), {})[int(match[1])] = evidence
    for metric, minimums in limits.items():
        quantities = planned.get(metric, {})
        if len(minimums) == len(quantities) == 1:
            limit, task = next(iter(minimums.items()))
            value, proposal = next(iter(quantities.items()))
            yield metric, limit, value, task, proposal


def compare_minimum(issue, task_quotes, proposal_quotes):
    """Resolve a previously evidenced numeric mismatch independent of new issues."""
    old_task = [item for item in issue["previous_evidence"] if item["role"] == "task_book"]
    old_plan = [item for item in issue["previous_evidence"] if item["role"] == "proposal"]
    old_values = {(metric, limit): value
                  for metric, limit, value, _, _ in minimum_plan_checks(old_task, old_plan) if value < limit}
    for metric, limit, value, task, proposal in minimum_plan_checks(task_quotes, proposal_quotes):
        if (metric, limit) in old_values:
            status = "evidence_of_fix" if value >= limit else "still_present"
            return status, [task, proposal], f"该数量要求至少为 {limit}，上次计划为 {old_values[metric, limit]}，本次计划为 {value}。本轮其他发现见对应核查项。"
    return None


def load_previous(store, project_id, *, reference_only=False, limit=1, snapshots=None):
    try:
        rows = store.query(project_id=project_id, limit=limit, include_result=True)
    except DatabaseError:
        return {"status": "unavailable", "note": "MySQL 历史查询未完成，本次只根据本轮材料审阅。"}
    if not rows:
        return {"status": "first_review", "note": "该项目编号没有已保存的历史审阅。",
                **({"records": []} if reference_only else {})}
    row = rows[0]
    if any(item.get("project_id") != project_id or item.get("review_status") != "completed" for item in rows):
        return {"status": "unavailable", "note": "历史结果未通过项目编号或状态核验，本次只根据本轮材料审阅。"}
    report = row["result"]
    if reference_only:
        if snapshots is not None:
            snapshots.extend((item["review_id"], item["result"]) for item in rows)
        records = [
            {"review_id": item["review_id"], "review_date": item["review_date"], "saved_at": item.get("saved_at"),
             "review_mode": item["result"].get("review_mode", "fixed_v1"),
             "material_count": len(item.get("materials", [])),
             "finding_count": len(item["result"].get("checks", [])) + len(item["result"].get("findings", []))}
            for item in rows
        ]
        return {"status": "found", "review_id": row["review_id"], "review_date": row["review_date"],
                "review_mode": records[0]["review_mode"], "records": records,
                "comparisons": [],
                "note": "可按审阅编号查看原报告。对比以本次和历次材料证据为准。"}
    roles = report.get("source_roles", {})

    def role(document_id):
        if document_id in roles:
            return roles[document_id]
        if document_id == report.get("task_book"):
            return "task_book"
        return "proposal" if "开题报告" in document_id else "other"

    issues = []
    for check in report.get("checks", []):
        if check.get("status") not in {"需修改", "待确认"}:
            continue
        issues.append({"rule_id": check["rule_id"], "status": check["status"],
                       "issue": check.get("analysis", "")[:100], "suggestion": check.get("suggestion", "")[:85],
                       "previous_evidence": [{"role": role(ev["document_id"]), "quote": ev["quote"][:100]}
                                             for ev in check.get("evidence", [])[:2]]})
    overdue = [item["requirement"] for item in report.get("progress", [])
               if item.get("timing") == "past" and item.get("claim") == "incomplete"]
    if overdue and not any(issue["rule_id"] == "R4" for issue in issues):
        issues.append({"rule_id": "R4", "status": "需跟进", "issue": "；".join(overdue)[:100],
                       "suggestion": "对照交付物核验完成情况。", "previous_evidence": []})
    return {"status": "found", "review_id": row["review_id"], "review_date": row["review_date"], "issues": issues}


def compare_previous(history, checks, task_books, proposals):
    if history["status"] != "found":
        return history
    comparisons = []
    current = {item["rule_id"]: item for item in checks}
    for issue in history["issues"]:
        rule_id = issue["rule_id"]
        check = current.get(rule_id, {})
        status = check.get("history_status", "unconfirmed")
        quotes = check.get("evidence", [])
        task_quotes = [quote for quote in quotes if quote["document_id"] in task_books]
        proposal_quotes = [quote for quote in quotes if quote["document_id"] in proposals and not SELF_REPORT.search(quote["quote"])]
        numerical = compare_minimum(issue, task_quotes, proposal_quotes) if rule_id == "R2" else None
        if numerical:
            status, evidence, note = numerical
            comparisons.append({**issue, "comparison_status": status, "current_evidence": evidence, "comparison_note": note})
            continue
        # A fresh status plus both current source roles is required. Check
        # that at least one current baseline quote is shared with the old issue.
        def matching_old(role, current_quotes):
            return any(len(old["quote"]) >= 8 and len(now["quote"]) >= 8
                       and (old["quote"] in now["quote"] or now["quote"] in old["quote"])
                       for old in issue["previous_evidence"] if old["role"] == role for now in current_quotes)

        same_baseline = matching_old("task_book", task_quotes)
        same_proposal = matching_old("proposal", proposal_quotes)
        if "history_status" not in check and same_baseline and same_proposal and check.get("status") == "需修改":
            status = "still_present"
        expected = {"evidence_of_fix": "通过", "still_present": "需修改"}.get(status)
        has_old_proposal = any(old["role"] == "proposal" for old in issue["previous_evidence"])
        contradicts = (status == "evidence_of_fix" and (same_proposal or not has_old_proposal)) or (status == "still_present" and not same_proposal)
        if not expected or rule_id == "R4" or check.get("status") != expected or not proposal_quotes or not same_baseline or contradicts:
            status, evidence = "unconfirmed", []
        else:
            evidence = task_quotes + proposal_quotes
        comparisons.append({**issue, "comparison_status": status, "current_evidence": evidence})
    return {**history, "comparisons": comparisons}
