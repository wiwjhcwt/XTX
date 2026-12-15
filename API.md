# 毕设智能审阅 HTTP API v1

服务由原有 `启动演示.cmd` 启动，默认地址为 `http://127.0.0.1:8765`。网页和 API 共用模型，每次运行一个审阅任务。API 监听本机地址，供同一台 Windows 电脑上的调用方访问。

## 鉴权

首次在项目目录运行以下命令创建随机令牌，重启 Agent 后生效。

```powershell
python -X utf8 review_api.py --init-token
```

调用方从受保护的 `%LOCALAPPDATA%\ThesisAgent\api-token.txt` 读取令牌，或通过 `THESIS_API_TOKEN_FILE` 指定另一个受保护的本机文件。命令不会显示令牌，访问接口时只通过 `Authorization: Bearer <令牌>` 请求头发送。`GET /api/v1/health` 无需鉴权，返回 `{"status":"ok"}` 表示服务已响应，不代表模型或数据库可用。

## 提交审阅

`POST /api/v1/reviews`，请求类型为 `multipart/form-data`。发送 `Content-Length`，无需传入项目编号以外的历史标识。

| 表单字段 | 必填 | 说明 |
|---|---|---|
| `files` | 是 | 每份文件单独使用一个同名字段。接受 DOCX、PNG、JPG、JPEG 和代码 ZIP，可混合提交，共 1～10 份，每份最多 2 MiB。DOCX 提取文字合计不超过 30,000 字。截图限静态单帧，最长边 4096 像素，面积最多 1200 万像素。 |
| `project_id` | 否 | 1～48 位，首位为英文字母或数字，其余可含点、短横线和下划线。区分大小写，历史读取按精确编号。省略时不关联历史。 |
| `review_date` | 否 | `YYYY-MM-DD`，缺省取本机日期，用于报告元数据。 |
| `roles` | 否 | 与 `files` 顺序对应的 JSON 数组。DOCX 可填 `task_book`、`proposal`、`progress`、`other` 或 `null`。截图和 ZIP 填 `null`。省略字段时，DOCX 沿用自动分类。 |

成功返回 `202 Accepted` 和 `Location: /api/v1/reviews/{review_id}`。ID 是本次任务的唯一编号，也用作运行目录和 MySQL 审阅编号。请求返回时，模型无需已经开始运行。重复 POST 会创建新任务，客户端可保存 ID 后使用 GET 继续查询。

```json
{
  "review_id": "20261123-091500-0123456789abcdef0123456789abcdef",
  "project_id": "DEMO-SE-01",
  "review_date": "2026-11-23",
  "status": "queued",
  "database_status": "not_started",
  "submitted_at": "2026-11-23T01:15:00+00:00",
  "error": null
}
```

## 查询状态和结果

`GET /api/v1/reviews/{review_id}` 返回 `200` 和上面的状态格式。`status` 为 `queued`、`running`、`completed` 或 `failed`。`database_status` 为 `not_started`、`saving`、`saved` 或 `failed`。若报告已生成但入库未确认，状态为 `completed`、数据库状态为 `failed`，`error.code` 为 `database_save_failed`，结果仍可查询。

`GET /api/v1/reviews/{review_id}/result` 在完成后返回 `200`，保留状态字段并增加 `result`。处理中返回 `202`，已失败返回 `409`，两者都只返回状态及可能的错误信息。

混合材料交叉核验或历史对比连续三次收到无效工具参数时，任务状态为 `failed`，`error.code` 为 `model_tool_validation_failed`，消息指出失败的工具。具体拒绝原因可在本机 `trace.jsonl` 中查阅。

| `result` 字段 | 内容 |
|---|---|
| `review_id`、`project_id`、`review_date` | 审阅和项目标识 |
| `materials` | 材料列表，每项含 `document_id`、`name`、`role`。截图和 ZIP 分别返回 `material_type: "chat_screenshot"` 或 `"code_zip"`。 |
| `code_analysis` | 上传 ZIP 时返回。每份归档含文件清单、索引和已读数量、排除统计、SHA-256 及分析状态。 |
| `chat_code_crosscheck` | 同时提交聊天截图和代码 ZIP 时返回核验摘要，包括 `status`、`finding_count` 和 `artifact_verification`。 |
| `chat_screenshots` | 上传截图时返回，按截图上传顺序。每张图包含材料编号、原文件名、尺寸、SHA-256、识别状态、身份线索、可见时间、消息和无法归类的文字区域。 |
| `chat_analysis` | 上传截图时返回聊天分析状态、专题数量及成果核验状态。状态为 `analyzed` 或 `insufficient_evidence`。 |
| `review_mode` | 新结果为 `dynamic_v1`。未返回该字段的历史结果沿用旧结构。 |
| `checks` | 动态专题，含本报告内的 `rule_id`（如 `C01`）、`title`、`status`、`analysis`、`evidence`，可含 `suggestion`、`evidence_gap`、`knowledge_ids`。 |
| `progress`、`artifact_verification` | `progress` 保留兼容，新结果为空数组，阶段材料证据见 `checks`。新结果的 `artifact_verification` 为 `not_verified`。 |
| `summary`、`problems`、`suggestions`、`findings` | 总结、待修改或待确认项、建议及结构化补充发现 |
| `knowledge_references`、`knowledge` | 引用条款、版本、来源与检索记录 |
| `history` | 有项目编号时返回最近已保存的审阅索引或无历史状态。新结果的 `records` 按保存时间从新到旧列出分析编号、审阅日期、入库时间、结果模式和材料与发现数量。原有最近一条的字段继续保留，`comparisons` 在有历史时为空。 |
| `project_progress` | 新分析在提供项目编号时返回进展对比摘要，包括 `status`、`history_review_ids`、`finding_count` 和 `artifact_verification`。 |

动态引文含原句 `quote`、文档编号 `document_id`、原文件名 `name`、定位数组 `locations` 和 `kind`。证据类型为 `project_requirement`、`project_plan`、`student_statement`、`document_content` 或 `deliverable_document`。无引文的待确认项通过 `evidence_gap` 说明缺失依据。规范检索引用通过 `knowledge_references` 返回，上传审阅只检索已确认的正式来源。模型提出的 `suggestion` 为 AI 专业建议。

调用方应按数组展示 `checks`，用 `title` 作新报告标题，旧报告可回退至原有编号显示。编号仅在同一报告内用于关联 `checks`、`problems`、`suggestions`，不能作为跨报告的问题标识。提交参数、路由、鉴权和 HTTP 状态沿用 v1。

### 历次项目进展对比

同一 `project_id` 自动读取该项目最近的成功记录，默认查询最近 3 次。结果在 `findings` 中按 `source_kind: "project_progress"` 筛选。旧 `progress`、`history.records` 和 `history.comparisons` 的结构沿用原约定。

| 字段 | 含义 |
| --- | --- |
| `outcome` | `new_progress` 新增进展、`improved` 有改善证据、`still_present` 问题仍存在、`no_new_evidence` 暂无新的证据、`unconfirmed` 待核验。 |
| `history_review_ids`、`historical_evidence` | 用于对照的历史分析编号及历史原文。每条历史引文带 `review_id`、原材料定位和 `basis`。全新事项可仅列对照的分析编号。 |
| `evidence` | 本轮原文和定位，分别保留截图消息、文档位置或代码行。缺少同项更新时可为空。 |
| `basis`、`artifact_verification` | 引文区分自述、指导、实现代码、测试代码、占位和文档记载等。运行级核验状态为 `not_verified`。 |

摘要 `status` 为 `analyzed`、`first_review`、`unavailable`、`insufficient_history` 或 `insufficient_current`。历史对比按业务功能或技术问题关联，旧检查编号仍只用于报告内部定位。模型对照每轮最多 6 处历史引文和本轮最多 18 处引文，报告保留各条实际引用的原文。

### 代码 ZIP 结果

只提交 ZIP 时，`checks` 为空，代码专题位于 `findings`，按 `source_kind: "code_analysis"` 筛选。每条发现包含 `title`、`analysis`、`code_status` 和 `evidence`。状态包括 `implemented`（读到具体实现）、`placeholder`（声明或占位）、`not_found`（已检查范围内未发现实现）和 `unconfirmed`（静态分析无法确认）。

引文含 `document_id`、`name`、归档相对 `path`、从 1 开始且含首末行的 `start_line` 和 `end_line`、`quote` 及 ZIP 的 `sha256`。每份原始 ZIP、哈希和存储路径随材料记录保存。归档没有符合条件的文本时返回 `insufficient_evidence`，其余完成分析的归档返回 `analyzed`。运行结果始终待核验。混合提交时，原 DOCX 和聊天字段照常返回，代码发现单独记录。

每份 ZIP 最多 3000 条目、64 MiB 声明解压总量、16 MiB 单条目、4 MiB 可索引 UTF-8 文本。超过 256 KiB 的单个文本文件跳过。非法相对路径、链接、重名、加密成员和异常压缩比会被拒绝。依赖、构建目录和不受支持的文件跳过。分析只读取文本片段。

### 聊天与代码交叉核验

沿用同一 `POST /api/v1/reviews`，将截图和 ZIP 分别作为 `files` 提交。在 `GET /api/v1/reviews/{review_id}/result` 中，核验发现位于 `findings`，可以按 `source_kind: "chat_code_crosscheck"` 筛选。

| 字段 | 含义 |
| --- | --- |
| `outcome` | `implementation` 具体实现线索、`partial` 部分实现、`placeholder` 占位、`insufficient` 本次代码证据不足、`unmatched` 无法可靠对应。 |
| `relation` | `consistent`、`partial`、`inconsistent`、`related_only`、`insufficient` 或 `unmatched`。技术问题或指导找到相关代码时用 `related_only`。 |
| `analysis`、`conclusion`、`verification_needed` | 具体代码逻辑或证据缺口、两侧关系、后续核验事项。运行状态保留为 `artifact_verification: "not_verified"`。 |
| `evidence` | 首项是 `chat_ocr` 截图消息，含消息编号、原文、原图哈希和像素框。随后是相关 `code_lines`，含归档名、归档内路径、行号、原文和 ZIP 哈希。无法对应时仅保留截图证据。 |

摘要状态为 `analyzed`、`no_specific_claims` 或 `insufficient_material`。仅有截图或仅有 ZIP 时分别生成对应的独立分析，省略交叉核验摘要。

### 聊天截图结果

仅提交截图时，`checks` 为空数组，OCR 内容位于 `chat_screenshots`，本机 Qwen 的聊天专题位于 `findings`。聊天专题的 `source_kind` 为 `chat_analysis`，包含 `finding_type`、`category`、`title`、`analysis`、`status` 和 `evidence`。例如导师指导、学生反馈、技术问题和待核实事项分别写入现有结构化发现。没有可靠可引用的消息时返回 `insufficient_evidence` 和空聊天专题。

混合提交同时返回原 DOCX 专题和聊天专题。有可引用消息时，`category: "material_relation"` 的对照项同时链接两类材料。同项的截图证据含 `document_id`、`message_id`、`sha256`、`quote` 和原图像素位置，DOCX 引用沿用段落或单元格定位。聊天自述在结构化结果中保留成果状态 `not_verified`。

截图状态为 `recognized`、`partial`、`unreadable` 或 `unavailable`。OCR 无法处理时保留原图并记录原因，数据库保存状态单独计算。

身份线索始终是 `unconfirmed`。明确的「姓名」或自报姓名按线索记录，昵称或备注独立表示。消息的 `direction` 为 `left`、`right` 或 `unknown`，`speaker_role` 为 `mentor`、`student` 或 `unknown`。只有截图明确写出发言角色时才标为 `as_shown`。正文取自本机 OCR，低置信度文字的 `ocr_status` 为 `uncertain`。相邻换行保留各自的 `regions`。

坐标 `box` 为显示方向的原图像素 `[x0, y0, x1, y1]`，原点在左上角。可见的独立时间行记录在 `time_markers`。消息行自身没有明确时间时，`time_text` 为 `null`。项目关联只使用请求的 `project_id`。

含 `identity_policy: "evidence_v1"` 的截图结果将界面标题、群标题及顶部备注或昵称保存在 `header_regions`。消息的可见发送者显示名在 `sender_display`，`kind` 表示明确标签或群聊排版关联。正文中有明确称谓的部分人名在 `name_mentions`。这些字段保留原文和像素位置。仅明确的第一人称姓名自述可进入 `identity_clues`，其状态为 `unconfirmed`。识别不到可用标题或消息时，截图的 `identity_status` 为 `unrecognized`。可信的角色标签表示截图上所见角色，身份仍待确认。缺少 `identity_policy` 的快照是旧版结果，其身份线索来自旧版规则。

重复 GET 不会再次调用模型。完成任务的状态及结果保存于本机，重启后可继续查询。服务停止时尚未完成的任务会标记为 `failed`，需重新提交。网页和 API 同时只使用一个模型执行位，API 队列满时返回 `429`。

## 错误响应

常规错误使用 `{"error":{"code":"invalid_request","message":"只接受 DOCX、PNG、JPG、JPEG 或代码 ZIP 文件。"}}`。状态或结果查询中返回的任务级错误放在该任务的 `error` 字段。

| HTTP | 常见原因 |
|---|---|
| `200` | 健康检查或查询成功 |
| `202` | 任务已接收，或结果仍在处理中 |
| `400` | 无效表单、编号、类型、文件路径，或损坏及违反归档限制的材料 |
| `401` | 令牌缺失或错误，响应含 `WWW-Authenticate: Bearer` |
| `403` | Host 不在本机允许列表 |
| `404` | 接口或审阅 ID 不存在 |
| `408` | 上传读取超时 |
| `409` | 任务失败且查询结果 |
| `413` | 文件数量、大小、表单或提取文本超限 |
| `415` | 提交请求不是 multipart/form-data |
| `429` | 队列已满，响应含 `Retry-After` |
| `500` | 本机任务文件或结果文件无法读写 |
| `503` | 服务端没有有效令牌配置，或无法验证截图格式所需的 OCR 依赖 |

## 可运行示例

启动 Agent 后，在项目目录执行。脚本使用 Python 标准库，从本机文件读取令牌并自动轮询。

```powershell
$docs = Get-ChildItem -LiteralPath .\samples\docx -Filter '*.docx' | Select-Object -ExpandProperty FullName
python -X utf8 api_example.py --project-id DEMO-SE-API-01 @docs
```
