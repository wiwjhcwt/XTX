"""Conservative cross-checks between OCR messages and already-read source lines."""

import re

from chat_analysis import ATTRIBUTION, COMPLETION, QUOTED_TEXT
from code_zip import PLACEHOLDER, RUNTIME_CLAIM, substantive_code


OUTCOMES = {
    "implementation": "存在具体实现线索",
    "partial": "存在部分实现线索",
    "placeholder": "相关代码仍为占位",
    "insufficient": "本次提交的代码中未发现足够证据",
    "unmatched": "无法对应，待核验",
}
FINISHED_CLAIM = re.compile(r"实现了|修复了|搞定了|做完|写完|实现完毕|实现完了|已(?:经)?(?:接入|写好|修复|解决)")
FORBIDDEN_VERDICT = re.compile(r"已解决|已经解决|彻底解决|证实.*已(?:实现|完成|修复)|项目(?:已|未)完成|没有完成|"
                              r"实际(?:已|已经)完成|通过实测|已通过测试|已验证(?:正确|成功)")
EXPLICIT_STUB = re.compile(r"^\s*(?:raise\s+NotImplementedError\b|throw\s+new\s+UnsupportedOperationException\b|"
                           r"throw\s+new\s+Error\s*\(\s*['\"](?:not implemented|TODO)\b)", re.I | re.M)


def build_cross_finding(item, chat, message, code):
    outcome = item["outcome"]
    title, analysis = item["title"].strip(), item.get("analysis", "").strip()
    prose = title + "。" + analysis
    if len(title) > 90 or len(analysis) > 350 or RUNTIME_CLAIM.search(prose) or FORBIDDEN_VERDICT.search(prose):
        raise ValueError("仅说明业务逻辑及本次代码证据。运行、修复和交付结果留待核验。")
    for label, role in (("导师", "mentor"), ("学生", "student")):
        if chat["speaker_role"] != role and re.search(label + r"(?:自述|声称|表示|提到|称|反馈|回应|提出|要求)", prose):
            raise ValueError("请按截图可见标签描述发言来源，角色不明时使用“消息中提到”。")
    refs = item.get("code_refs", [])
    matched = outcome in {"implementation", "partial", "placeholder"}
    if len(refs) > 3 or (matched and not refs) or (outcome == "unmatched" and refs):
        raise ValueError("对应实现须附 1 至 3 处已读代码；无法对应请省略 code_refs。")
    evidence = [code.evidence(ref["document_id"], ref) for ref in refs]
    source = [ev["quote"] for ev in evidence
              if code.archives[ev["document_id"]].files[ev["path"]].kind == "source"]
    symbol = item.get("symbol", "").strip()
    if symbol and not re.fullmatch(r"[^\W\d][\w$]*|\$[\w$]+", symbol):
        raise ValueError("symbol 须为源码标识符。没有可靠匹配时填空字符串。")
    named_source = [quote for quote in source if symbol and
                    re.search(r"(?<![\w$])" + re.escape(symbol) + r"(?![\w$])", quote)]
    if matched and not named_source:
        raise ValueError("symbol 须为引文源码中实际出现的函数、方法或业务标识符，不能用文件名。")
    if outcome in {"implementation", "partial"} and not any(substantive_code(quote) for quote in named_source):
        raise ValueError("请引用同时包含标识符和实际业务语句的源码。测试、声明、文件名或占位不能证明实现。")
    if outcome == "placeholder" and not any(PLACEHOLDER.search(quote) for quote in named_source):
        raise ValueError("占位结论需要引用对应源码中的明确占位语句。")
    if (outcome == "insufficient" and any(EXPLICIT_STUB.search(quote) for quote in named_source)
            and not any(substantive_code(quote) for quote in named_source)):
        # A cited unimplemented exception is positive evidence of a stub, rather than missing evidence.
        outcome = "placeholder"
        matched = True
    for quoted in QUOTED_TEXT.finditer(analysis):
        if not any((quoted[1] or quoted[2]) in text for text in [chat["quote"], *[ev["quote"] for ev in evidence]]):
            raise ValueError("引号内字句须逐字出现在引用的截图或代码中。")

    claim = (chat["speaker_role"] != "mentor" and
             ({"claimed_work"} & set(message["categories"]) or COMPLETION.search(message["text"])
              or FINISHED_CLAIM.search(message["text"])))
    if (COMPLETION.search(title) or FINISHED_CLAIM.search(title)) and not ATTRIBUTION.search(title):
        title = "消息自述：" + title if claim else "消息事项：" + title
    if outcome == "unmatched":
        relation = "unmatched"
        conclusion = OUTCOMES[outcome] + "。无法确认消息所述事项与已读代码描述的是同一功能。"
        verify = "请补充具体模块、接口、方法或提交版本。"
    elif outcome == "insufficient":
        relation = "insufficient"
        conclusion = OUTCOMES[outcome] + "。实际功能状态待核验。"
        verify = "请补充对应实现位置和可复现材料。"
    elif claim:
        relation, conclusion = {
            "implementation": ("consistent", "该项说法与本次代码中的业务逻辑基本一致。"),
            "partial": ("partial", "本次代码只支持该项说法的一部分。"),
            "placeholder": ("inconsistent", "该项完成说法与本次代码证据不一致：对应位置仍为占位。"),
        }[outcome]
        verify = "请核对提交版本，并使用对应场景实测功能及边界条件。"
    else:
        relation = "related_only"
        conclusion = "找到与消息所述事项相关的代码线索，实际现象及问题处理结果待核验。"
        verify = "请核对实际运行版本，并复现问题或验证导师提出的场景。"
    if not analysis:
        analysis = f"对照消息与所引代码中的 `{symbol}`，{OUTCOMES[outcome]}。" if matched else OUTCOMES[outcome] + "。"
    return {"source_kind": "chat_code_crosscheck", "finding_type": "needs_verification",
            "status": "待核验", "title": title, "issue": title, "outcome": outcome,
            "code_status_label": OUTCOMES[outcome], "relation": relation, "analysis": analysis,
            "conclusion": conclusion, "verification_needed": verify, "artifact_verification": "not_verified",
            **({"symbol": symbol} if matched else {}), "evidence": [chat, *evidence]}
