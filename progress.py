"""Calculate milestone timing and render claims separately from verification."""

import datetime as dt
import re


DATE = re.compile(r"(?<!\d)(20\d{2})(?:年\s*(\d{1,2})月\s*(\d{1,2})日|-(\d{2})-(\d{2})(?!\d))")
DEADLINE_PREFIX = re.compile(r"(?:截至|截止(?:日期)?|最迟于)\s*[：:]?\s*$")
PLAN_PREFIX = re.compile(r"(?:计划|拟定?|预计|调整至|改至)(?:于|在)?\s*$")
ACTUAL_PREFIX = re.compile(r"(?:已于|已在|实际(?:于|在|完成日期|完成时间))\s*[：:]?\s*$")
CLAIMS = {"completed": "学生声明已完成", "incomplete": "阶段材料显示仍有工作未完成或交付物未提交",
          "unknown": "阶段材料未找到对应声明"}


def dated_action(text, *, planned=False):
    """Read one explicit date and the associated action from a source sentence."""
    matches = list(DATE.finditer(text))
    if len(matches) != 1:
        return None
    match = matches[0]
    before, after = text[:match.start()], text[match.end():].lstrip()
    if ACTUAL_PREFIX.search(before):
        return None
    prefix = DEADLINE_PREFIX.search(before) or (PLAN_PREFIX.search(before) if planned else None)
    if not prefix and not after.startswith(("前", "截止")):
        return None
    year, month, day, iso_month, iso_day = match.groups()
    try:
        date = dt.date(int(year), int(month or iso_month), int(day or iso_day))
    except ValueError:
        return None
    after = after.removeprefix("之前").removeprefix("前").removeprefix("截止").strip()
    action = after.strip(" ：:，,。；;") or before[:prefix.start() if prefix else len(before)].strip(" ：:，,。；;")
    action = re.sub(r"^(?:完成|提交|交付)\s*", "", action)
    return (date, action) if action else None


def milestones_from(text, review_date):
    """Recognize explicitly dated deadline sentences in the task book."""
    milestones = []
    day = dt.date.fromisoformat(review_date)
    for line in text.splitlines():
        parsed = dated_action(line)
        if not parsed:
            continue
        deadline, _ = parsed
        timing = "future" if deadline > day else "today" if deadline == day else "past"
        milestones.append({"id": f"M{len(milestones) + 1}", "deadline": deadline.isoformat(), "timing": timing, "requirement": line})
    return milestones


def conclusion(milestone, claim, deliverable_evidence=None):
    timing = milestone["timing"]
    if timing == "future":
        return "尚未到期，按计划后续核查"
    if timing == "today":
        return "今日到期，待核对本日交付"
    if deliverable_evidence:
        return "已过截止日期，已有交付物证据，完成情况待核验"
    return "已过截止日期，完成情况待核验" + ("，需跟进" if claim == "incomplete" else "")


def source_reference(document_id, sources, locations=None):
    name = sources.get(document_id, document_id)
    return " · ".join((name, *locations)) if locations else name


def progress_lines(items, document_id, sources=None):
    if not items:
        return ["任务书未识别到可直接比较的明确截止日期，请人工确认阶段时间。", ""]
    due_today = sum(item["timing"] == "today" for item in items)
    date_note = f"审阅日有 {due_today} 项任务到期。" if due_today else "任务书列出的截止日期均不在审阅日当天。"
    lines = [f"{date_note}阶段自述与交付物证据分别列示，完成及交付时间由教师核验。", ""]
    for item in items:
        requirement = source_reference(item.get("task_document_id", document_id), sources or {}, item.get("requirement_locations"))
        lines.extend([f"- **{item['deadline']}** · {item['conclusion']}",
                      f"  - 任务书要求（{requirement}）：{item['requirement']}",
                      f"  - 阶段声明：{CLAIMS[item['claim']]}。"])
        if item.get("quote"):
            origin = source_reference(item["document_id"], sources or {}, item.get("locations"))
            lines.append(f"  - 声明原文（{origin}）：「{item['quote']}」")
        if item.get("deliverable_evidence"):
            evidence = item["deliverable_evidence"]
            origin = source_reference(evidence["document_id"], sources or {}, evidence.get("locations"))
            lines.append(f"  - 交付物证据（{origin}）：「{evidence['quote']}」")
        lines.append("  - 交付物核验：未验证。")
    return lines + [""]
