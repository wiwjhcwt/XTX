"""Ground chat analysis in OCR messages and their original image regions."""

import re

from chat_ocr import MENTION


CATEGORIES = {
    "guidance": ("mentor_guidance", "导师指导"),
    "feedback": ("student_feedback", "学生反馈"),
    "progress_clue": ("student_feedback", "进展线索"),
    "technical_issue": ("technical_issue", "技术问题"),
    "todo": ("needs_verification", "待办"),
    "material_relation": ("needs_verification", "材料对照"),
    "needs_verification": ("needs_verification", "待核实"),
}
CHAT_RESTRICTION = re.compile(
    r"完成百分比|完成率|(?:完成|进度).{0,10}\d+(?:\.\d+)?[%％]|"
    r"比(?:上次|前次)|(?:真实姓名|实名|身份)(?:已经?|可)?(?:确认|认定|核实)为|"
    r"已(?:经)?实际(?:完成|交付|实现|修复)|有实际进展|取得实际进展|(?:经|通过)(?:测试|验证)证实"
)
COMPLETION = re.compile(r"已(?:经)?(?:完成|实现|修复|解决|通过测试)|完成了|已经通过")
ATTRIBUTION = re.compile(r"自述|声称|表示|提到|称|反馈|回应|回复|记载|消息|截图|发言中|文档|记录|待核验|待核实|无法确认")
QUOTED_TEXT = re.compile(r"“([^”]+)”|‘([^’]+)’")
STUDENT_RECIPIENT = re.compile(r"(?:请|要求|建议|提醒|让|希望)学生")
IDENTITY_ASSERTION = re.compile(
    r"(?:学生|导师|发言人|聊天对象|发送者)(?:的)?(?:真实姓名|姓名|实名|身份)(?:为|是|[:：])|"
    r"(?:学生|导师|发言人|聊天对象|发送者)(?:名叫|叫作|叫做|叫)|(?:确定|确认|认定)(?:此人|发言者|聊天对象)(?:为|是)"
)


def guard_identity_prose(prose, chat, message):
    """Keep identity-like strings in their source fields and raw quotations."""
    labels = [clue["value"] for clue in chat["identity_clues"]]
    labels.extend(row["display_name"] for row in chat.get("header_regions", [])
                  if row["kind"] in {"name_as_shown", "note", "nickname"})
    sender = message.get("sender_display")
    if sender:
        labels.append(sender["display_name"])
    mentions = {mention["value"] for mention in message.get("name_mentions", [])}
    # A cited request to contact someone may name them, without attributing the message to them.
    attribution_text = MENTION.sub(lambda match: "被提及人员" if match[1] in mentions else match[0], prose)
    if IDENTITY_ASSERTION.search(prose) or any(len(label) >= 2 and label in attribution_text for label in [*labels, *mentions]):
        raise ValueError("请用发言角色、消息方向或“被提及人员”描述。姓名、昵称和备注仅随原文保留。")


def readable_messages(chat):
    return [message for message in chat["messages"] if message["ocr_status"] == "recognized"]


def chat_evidence(chat, message):
    return {
        "document_id": chat["document_id"], "name": chat["name"], "message_id": message["message_id"],
        "quote": message["ocr_text"], "locations": [{"type": "image_box", "box": message["box"]}],
        "sha256": chat["sha256"], "kind": "chat_ocr", "ocr_status": message["ocr_status"],
        "direction": message["direction"], "speaker_role": message["speaker_role"],
        "speaker_status": message["speaker_status"], "identity_status": "unconfirmed",
        **({"sender_display": message["sender_display"]} if "sender_display" in message else {}),
    }


def bounded_chat_title(title, category, evidence):
    if category in {"feedback", "progress_clue"} and COMPLETION.search(title) and not ATTRIBUTION.search(title):
        if any(COMPLETION.search(source["quote"]) for source in evidence):
            return "发言自述：" + title
    return title


def additional_literal_evidence(prose, evidence, chats, limit):
    """Attach a readable message if its actual wording is repeated in the analysis."""
    by_source = {(item["document_id"], item["speaker_role"], item["direction"]) for item in evidence}
    used = {(item["document_id"], item["message_id"]) for item in evidence}
    extra = []
    for chat in chats:
        for msg in readable_messages(chat):
            source = (chat["document_id"], msg["speaker_role"], msg["direction"])
            body = msg["text"].strip().rstrip("。！？!?；;")
            key = (chat["document_id"], msg["message_id"])
            if source in by_source and key not in used and len(body) >= 6 and body in prose:
                extra.append(chat_evidence(chat, msg))
    return extra[:max(0, limit - len(evidence))]


def validate_chat_conclusion(item, evidence, document_evidence):
    category = item["category"]
    if (category == "material_relation") != bool(document_evidence):
        raise ValueError("跨材料对照使用 material_relation，并同时提交截图消息和 DOCX 原文。")
    roles = {source["speaker_role"] for source in evidence if source["speaker_status"] == "as_shown"}
    required = {"guidance": "mentor", "feedback": "student", "progress_clue": "student"}.get(category)
    if required and required not in roles:
        raise ValueError("证据没有相应的可见发言角色。角色不明时用技术问题、待办或待核实，并沿用左右方向。")
    prose = item["title"] + "。" + item["analysis"]
    if CHAT_RESTRICTION.search(prose):
        raise ValueError("请只描述本次材料线索，身份与成果状态保留待核验。")
    source_text = [item["quote"] for item in evidence + document_evidence]
    for match in QUOTED_TEXT.finditer(prose):
        quote = match[1] or match[2]
        if not any(quote in text for text in source_text):
            raise ValueError("带引号的字句必须出现在本项已引用的原文，可改为有依据的概括。")
    for label, role in (("导师", "mentor"), ("学生", "student")):
        speech = STUDENT_RECIPIENT.sub("", prose) if role == "student" and "mentor" in roles else prose
        if label in speech and role not in roles:
            raise ValueError(f"本项没有可支持称为{label}的发言标签，请按左右方向或发言人待确认描述。")
    for sentence in re.split(r"[。；！？!?\n]", prose):
        if COMPLETION.search(sentence) and not ATTRIBUTION.search(sentence):
            raise ValueError("请将完成说法明确归于发言自述或材料记载，并保留实际成果待核验。")
