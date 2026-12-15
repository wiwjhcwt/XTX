"""Local screenshot decoding, OCR transcription and conservative chat attribution."""

from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import math
from pathlib import Path
import re


IMAGE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG"}
MAX_SIDE = 4096
MAX_PIXELS = 12_000_000
OCR_THRESHOLD = 0.88
OCR_ENGINE = "rapidocr-ppocrv6-small-cpu"
TIME = re.compile(r"(?:(?:\d{4}年)?\d{1,2}月\d{1,2}日|\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|今天|昨天|前天)?\s*"
                  r"(?:上午|下午|晚上)?\s*(?:[01]?\d|2[0-3])[:：][0-5]\d(?:(?:[:：])[0-5]\d)?")
VISIBLE_DATE = re.compile(r"(?:\d{4}年)?\d{1,2}月\d{1,2}日|\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|今天|昨天|前天|(?:周|星期)[一二三四五六日天]")
IDENTITY = re.compile(r"^(学生姓名|姓名|聊天备注|备注|昵称|学生昵称)\s*[:：]\s*(.{1,40})$")
HEADER = re.compile(r"^(群聊|群名称|群名|聊天标题)\s*[:：]\s*(.{1,80})$")
GROUP_COUNT = re.compile(r"^(.{1,80}?)\s*[（(]\s*([0-9]{1,5})\s*[)）]$")
SENDER_NAME = re.compile(r"^(?:发送者|发言人|昵称)\s*[:：]\s*(.{1,32})$")
GROUP_ALIAS = re.compile(r"[\w·-]{2,24}")
SPEAKER = re.compile(r"^(导师|学生)\s*[:：]\s*(.*)$")
SELF_NAME = re.compile(r"^(?:我叫|我的姓名[：:])([\u4e00-\u9fff·]{2,10})(?=$|[，。；、！!])")
MENTION = re.compile(r"(?:请让|请通知|请联系|请|让|通知|找|问|联系|由|告诉|转告)([\u4e00-\u9fff·]{2,4})(?=同学|老师)")
GUIDANCE = {
    "mentor_question": re.compile(r"[？?]|是否|为什么|如何|怎么|请说明"),
    "mentor_suggestion": re.compile(r"建议|可以先|考虑|可先"),
    "mentor_requirement": re.compile(r"请|务必|需要|要求"),
}
FEEDBACK = {
    "claimed_work": re.compile(r"已经?完成|已完成|完成了|已补充|已提交|已实现|做完"),
    "difficulty": re.compile(r"报错|困难|失败|卡在|不会|遇到|没有解决|跑不通"),
}


class OcrUnavailable(RuntimeError):
    """Screenshot OCR dependencies or local weights are unavailable."""


@dataclass(frozen=True)
class ChatScreenshot:
    name: str
    original: bytes
    format: str
    width: int
    height: int

    @property
    def suffix(self):
        return Path(self.name).suffix.lower()

    @property
    def digest(self):
        return sha256(self.original).hexdigest()


def pillow():
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError as exc:
        raise OcrUnavailable("截图功能缺少本机 Pillow，请先安装 OCR 依赖。") from exc
    return Image, ImageOps, UnidentifiedImageError


def read_screenshot(data, name):
    from docx_input import MAX_FILE_BYTES

    kind = IMAGE_FORMATS.get(Path(name).suffix.lower())
    if not kind or not 0 < len(data) <= MAX_FILE_BYTES:
        raise ValueError("截图须为不超过 2 MB 的 PNG、JPG 或 JPEG。")
    Image, _, identification_error = pillow()
    try:
        with Image.open(BytesIO(data), formats=[kind]) as image:
            width, height = image.size
            if max(width, height) > MAX_SIDE or width * height > MAX_PIXELS:
                raise ValueError("截图最长边不得超过 4096 像素，面积不得超过 1200 万像素。")
            if getattr(image, "n_frames", 1) != 1:
                raise ValueError("截图只接受单帧静态图像。")
            image.verify()
        with Image.open(BytesIO(data), formats=[kind]) as image:
            image.load()
    except (identification_error, Image.DecompressionBombError, OSError, SyntaxError) as exc:
        raise ValueError("截图无法解码，文件格式须与扩展名一致。") from exc
    return ChatScreenshot(name, data, kind, width, height)


@lru_cache(maxsize=1)
def local_engine():
    try:
        import rapidocr
        from rapidocr import RapidOCR
        # Use only the detection and recognition weights bundled with the pinned wheel.
        model_dir = Path(rapidocr.__file__).with_name("models")
        paths = {"Det.model_path": model_dir / "PP-OCRv6_det_small.onnx",
                 "Rec.model_path": model_dir / "PP-OCRv6_rec_small.onnx"}
        if not all(path.is_file() and path.stat().st_size for path in paths.values()):
            raise OcrUnavailable("缺少随安装包提供的本地 OCR 模型文件。")
        return RapidOCR(params={"Global.use_cls": False, "Global.text_score": 0.35, "Global.log_level": "error",
                                "EngineConfig.onnxruntime.intra_op_num_threads": 2,
                                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                                **{key: str(path) for key, path in paths.items()}})
    except OcrUnavailable:
        raise
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        raise OcrUnavailable("本地 OCR 引擎初始化失败，请检查依赖及模型文件。") from exc


def recognize(image):
    Image, ImageOps, _ = pillow()
    engine = local_engine()
    with Image.open(BytesIO(image.original)) as original:
        oriented = ImageOps.exif_transpose(original)
        width, height = oriented.size
        # Composite transparency onto white before local text recognition.
        rgba = oriented.convert("RGBA")
        background = Image.new("RGBA", rgba.size, "white")
        background.alpha_composite(rgba)
        rgb = background.convert("RGB")
        import numpy as np
        try:
            output = engine(np.asarray(rgb)[:, :, ::-1].copy(), use_cls=False)
        except Exception as exc:
            raise OcrUnavailable("本机 OCR 未能处理此截图。") from exc
    if output.boxes is None or output.txts is None or output.scores is None:
        return width, height, []
    regions = []
    for points, text, score in zip(output.boxes, output.txts, output.scores):
        x, y = zip(*points)
        box = [max(0, math.floor(min(x))), max(0, math.floor(min(y))),
               min(width, math.ceil(max(x))), min(height, math.ceil(max(y)))]
        if box[0] < box[2] and box[1] < box[3] and text.strip():
            regions.append({"text": text.strip(), "box": box, "confidence": round(float(score), 4)})
    return width, height, regions


def direction_for(region, width):
    x0, _, x1, _ = region["box"]
    if x0 <= width * 0.27 and x1 < width * 0.74:
        return "left"
    if x1 >= width * 0.73 and x0 > width * 0.26:
        return "right"
    return "unknown"


def signals(role, text):
    guidance = [key for key, pattern in GUIDANCE.items() if pattern.search(text)]
    feedback = [key for key, pattern in FEEDBACK.items() if pattern.search(text)]
    if role == "mentor":
        return guidance or ["mentor_message"]
    if role == "student":
        return ["student_feedback", *feedback]
    return (["possible_guidance"] if guidance else []) + (["possible_student_feedback", *feedback] if feedback else [])


def matching_wrap(previous, region, direction, width):
    if direction == "unknown" or previous["direction"] != direction:
        return False
    first = previous["regions"][-1]["box"]
    second = region["box"]
    gap = second[1] - first[3]
    edge = 0 if direction == "left" else 2
    return 0 <= gap <= min(first[3] - first[1], second[3] - second[1]) * 0.4 and abs(first[edge] - second[edge]) < width * 0.025


def sender_for_next(region, following, width, group):
    """Associate a label only with a closely aligned following message."""
    if not following or min(region["confidence"], following["confidence"]) < OCR_THRESHOLD:
        return None
    label = SENDER_NAME.fullmatch(region["text"])
    if not label and not (group and GROUP_ALIAS.fullmatch(region["text"])):
        return None
    first, second = region["box"], following["box"]
    direction = direction_for(region, width)
    if direction == "unknown" or direction != direction_for(following, width):
        return None
    edge = 0 if direction == "left" else 2
    if (not 0 <= second[1] - first[3] <= max(8, (first[3] - first[1]) * 1.3) or
            abs(first[edge] - second[edge]) > width * 0.035 or
            TIME.fullmatch(following["text"]) or
            (not label and not any(char in following["text"] for char in "，。！？：,.!?"))):
        return None
    return {**region, "display_name": label[1] if label else region["text"],
            "kind": "explicit_label" if label else "group_layout", "status": "unconfirmed"}


def extract_chat(document_id, image, width, height, regions, *, unavailable=False):
    ordered = [{**r, "ocr_status": "recognized" if r["confidence"] >= OCR_THRESHOLD else "uncertain"}
               for r in sorted(regions, key=lambda region: (region["box"][1], region["box"][0]))]
    result = {"document_id": document_id, "name": image.name, "format": image.format, "sha256": image.digest,
              "width": width, "height": height, "ocr_engine": OCR_ENGINE, "identity_policy": "evidence_v1",
              "identity_clues": [], "header_regions": [], "time_markers": [], "messages": [], "unclassified_regions": []}
    previous = None
    pending_sender = None
    for index, region in enumerate(ordered):
        text = region["text"]
        x0, y0, x1, _ = region["box"]
        centered = abs((x0 + x1) / 2 - width / 2) < width * 0.12
        reliable = region["ocr_status"] == "recognized"
        sender, pending_sender = pending_sender, None
        is_time = TIME.fullmatch(text) or VISIBLE_DATE.fullmatch(text)
        if centered and is_time and y0 > height * 0.055:
            result["time_markers"].append({**region, "time_text": text})
            previous = None
            continue
        heading = IDENTITY.fullmatch(text) if y0 <= height * 0.15 and not result["time_markers"] else None
        header = HEADER.fullmatch(text) if y0 <= height * 0.15 and not result["time_markers"] else None
        count = GROUP_COUNT.fullmatch(text) if centered and y0 <= height * 0.12 else None
        group_count = count if count and int(count[2]) >= 3 else None
        if heading or header or (centered and y0 <= height * 0.12 and not is_time and not SPEAKER.fullmatch(text)):
            if heading:
                kind = {"姓名": "name_as_shown", "学生姓名": "name_as_shown", "备注": "note",
                        "聊天备注": "note"}.get(heading[1], "nickname")
            else:
                kind = "group_title" if (header and header[1] != "聊天标题") or group_count else "title"
            match = heading or header
            display = match[2] if match else group_count[1] if group_count else text
            result["header_regions"].append({**region, "kind": kind, "display_name": display})
            previous = None
            continue
        if centered and text == "模拟材料" and y0 >= height * 0.86:
            continue
        direction = direction_for(region, width)
        speaker = SPEAKER.fullmatch(text) if reliable else None
        time_text = None
        if reliable and not speaker and (time_prefix := TIME.match(text)):
            speaker = SPEAKER.fullmatch(text[time_prefix.end():].lstrip())
            if speaker:
                time_text = time_prefix[0].strip()
        if not speaker and not sender and index + 1 < len(ordered):
            group = any(row["kind"] == "group_title" and row["ocr_status"] == "recognized"
                        for row in result["header_regions"])
            pending_sender = sender_for_next(region, ordered[index + 1], width, group)
            if pending_sender:
                previous = None
                continue
        if y0 <= height * 0.055 or (direction == "unknown" and not speaker):
            result["unclassified_regions"].append(region)
            previous = None
            continue
        role = {"导师": "mentor", "学生": "student"}[speaker[1]] if speaker else "unknown"
        body = speaker[2] if speaker else text
        if not body:
            result["unclassified_regions"].append(region)
            previous = None
            continue
        if not speaker and not sender and previous and matching_wrap(previous, region, direction, width):
            previous["regions"].append(region)
            previous["box"] = [min(previous["box"][0], x0), previous["box"][1],
                               max(previous["box"][2], x1), max(previous["box"][3], region["box"][3])]
            previous["ocr_text"] += "\n" + text
            previous["text"] += "\n" + body
            previous["confidence"] = min(previous["confidence"], region["confidence"])
            previous["ocr_status"] = "recognized" if previous["confidence"] >= OCR_THRESHOLD else "uncertain"
            previous["categories"] = signals(previous["speaker_role"], previous["text"]) if previous["ocr_status"] == "recognized" else []
            continue
        previous = {**region, "message_id": f"M{len(result['messages']) + 1:02}", "regions": [region],
                    "ocr_text": text, "text": body, "direction": direction,
                    "speaker_role": role, "speaker_status": "as_shown" if speaker else "unconfirmed",
                    "speaker_label": speaker[1] if speaker else None, "time_text": time_text,
                    "categories": signals(role, body) if reliable else []}
        if sender:
            previous["sender_display"] = sender
        if reliable and (name := SELF_NAME.match(body)):
            result["identity_clues"].append({**region, "kind": "self_reported_name", "value": name[1],
                                             "message_id": previous["message_id"], "status": "unconfirmed"})
        result["messages"].append(previous)
    for message in result["messages"]:
        mentions = [{"value": match[1], "text": row["text"], "box": row["box"]}
                    for row in message["regions"] if row["ocr_status"] == "recognized"
                    for match in MENTION.finditer(row["text"])]
        if mentions:
            message["name_mentions"] = mentions
    identity_readable = any(row["ocr_status"] == "recognized" for row in
                            [*result["header_regions"], *result["messages"]])
    result["identity_status"] = "unconfirmed" if identity_readable and not unavailable else "unrecognized"
    available = [*result["messages"], *result["header_regions"], *result["time_markers"]]
    if unavailable:
        status = "unavailable"
    elif not available:
        status = "unreadable"
    elif not result["messages"] or result["unclassified_regions"] or any(r["ocr_status"] == "uncertain" for r in available):
        status = "partial"
    else:
        status = "recognized"
    return {**result, "status": status}


def chat_findings(chat):
    kinds = {"mentor": "mentor_guidance", "student": "student_feedback"}
    for message in chat["messages"]:
        evidence = {"document_id": chat["document_id"], "name": chat["name"], "quote": message["ocr_text"],
                    "locations": [{"type": "image_box", "box": message["box"]}], "message_id": message["message_id"],
                    "ocr_status": message["ocr_status"], "kind": "chat_ocr"}
        yield {"finding_type": kinds.get(message["speaker_role"], "needs_verification"),
               "source_kind": "chat_screenshot", "issue": message["text"], "categories": message["categories"],
               "status": "可读" if message["ocr_status"] == "recognized" and message["speaker_role"] in kinds else "待确认",
               "analysis": message["text"], "evidence": [evidence]}
