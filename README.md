# Windows 本地毕设智能审阅 Agent

现有启动方式同时提供 `/api/v1`。接口定义、令牌初始化和调用示例见 [API.md](API.md)。

## 本机 MySQL 审阅记录

审阅完成后，程序先将报告、执行轨迹和上传的 DOCX 原件写入 `runs/<审阅编号>/`，再把结构化记录写入本机 MySQL。Word 原件在子目录 `materials` 中保存，`sources.json` 保存原文件名、类型和本地位置。数据库只保存材料元数据、审阅结果和文件位置。网页会分别显示本地报告和 MySQL 保存状态。若 MySQL 保存未完成，报告仍可下载，可按审阅编号核实数据库是否存在该记录。

使用已安装的 MySQL 9.6。首次在一台电脑配置时，在项目目录执行下面的命令，然后在隐藏提示中输入密码。当前机器已配置，日常运行仍双击 `启动演示.cmd`。

```powershell
python -X utf8 mysql_store.py --configure --port 3306 --user root
```

配置保存在当前 Windows 用户的 `%LOCALAPPDATA%\ThesisAgent\mysql-client.cnf`，权限仅授予当前用户、系统和本机管理员。该文件包含连接凭据，请留在本机。可以用 `THESIS_MYSQL_EXE` 指定已安装的客户端路径，用 `THESIS_MYSQL_OPTIONS` 指定项目目录之外的连接配置。当前按要求使用 `root`，其权限覆盖整个 MySQL 实例。应用只对 `thesis_agent` 写入和查询，初始化也仅涉及该库。

在项目目录查询最近记录，或按编号读出结构化审阅结果：

```powershell
python -X utf8 mysql_store.py --limit 10
python -X utf8 mysql_store.py --id 审阅编号
```

表结构见 `mysql_schema.sql`。`thesis_agent.review_runs` 以 `review_id` 为主键，保存 `review_date`、`review_status`、材料清单 `materials`（JSON）、结构化结果 `result`（JSON）、`report_path`、`trace_path` 和 `saved_at`。查询直接读取 MySQL，Agent 重启后仍可使用。已有历史文件不会自动导入。

新增材料、发现、证据明细和升级命令见 [数据库结构与迁移.md](数据库结构与迁移.md)。同一次分析的主表和明细在同一事务中保存。

## 项目历史审阅

从已有版本升级时，在项目目录运行 `python -X utf8 mysql_store.py --init`。程序只在现有 `review_runs` 增加可空的 `project_id` 字段及 `(project_id, saved_at, review_id)` 索引。旧记录保持不关联，避免根据文件名或课题标题猜测归属。

网页和命令行均可填写项目编号，留空时审阅不关联历史。编号为 1 至 48 位英数字、点、短横线或下划线，首位为英数字，区分大小写。`read_project_history` 默认查询该编号最近 3 次成功审阅，可传入 `limit` 查询 2 至 10 条。首次分析正常记录本轮证据。再次提交时，Qwen 按实际功能或技术问题对照历次和本轮证据，报告会给出分析编号、原文定位和待核验事项。

进展对比沿用现有的分析、发现和证据表。对比记录的历史引文保留原分析编号，本次引文仍关联本轮材料。更新已具备项目分析表的版本无需执行新迁移。

```powershell
python -X utf8 mysql_store.py --project DEMO-SE-HISTORY-20261121-B --limit 10 --include-result
```

## 本机通用规范知识库

知识库使用同一个 `thesis_agent`，建表脚本为 `knowledge_schema.sql`。`knowledge_sources` 保存来源文件、标题、适用范围、版本和提取的完整文本。`knowledge_chunks` 通过 `source_id` 关联来源，保存片段序号、原文位置和摘录。相同文件内容和元数据重复导入时不会生成额外条目。不同版本分别保留。

升级后先在项目目录运行 `knowledge_store.py --init`，为正式来源增加独立的确认表 `knowledge_formal_confirmations`。既有来源和片段保留。随附规范专用于明确标识的内置模拟演示。DOCX 上传和 HTTP API 默认只检索经确认的正式来源。

```powershell
python -X utf8 knowledge_store.py --init
python -X utf8 knowledge_store.py --import-file "samples/模拟软件工程毕设审阅规范.txt" --title "【模拟】软件工程毕业设计审阅规范" --scope "软件工程专业模拟毕设演示" --version "模拟 v1.0"
python -X utf8 knowledge_store.py --search "验收指标"
```

用户核实学校或专业文件的来源、范围和版本后，可导入并明确确认。以下路径和元数据请替换为真实文件信息。

```powershell
python -X utf8 knowledge_store.py --import-file "已核实的来源文件.docx" --title "来源标题" --scope "适用专业与对象" --version "实际版本" --confirm-formal
```

可导入 UTF-8 TXT 或 DOCX。检索按 MySQL 关键词匹配，多词用空格分隔，最多返回 3 条片段。报告仅引用本次检索返回的编号，原文、文件名、位置和版本由程序填入。检索无匹配和数据库不可用会分别标记。适用性及来源冲突由教师复核。缺少正式规范时继续开展材料内容审阅，并将改进建议标为 AI 专业建议。

Python 通过本机 LM Studio 调用 Qwen。模型读取实际材料、选择专题并逐项提交检查结果。网页展示工具调用和真实执行轨迹。

## 快速启动

1. 将整个项目解压到一个可写目录。启动 LM Studio，加载 `qwen/qwen3-4b-2507`（Qwen3-4B-Instruct-2507 Q4_K_M），开启本地服务，端口 `1234`。
2. 双击 `启动演示.cmd`。它会创建 `.venv`、检查真实工具调用并打开本地浏览器页面。DOCX 审阅可直接运行；截图依赖见下面的首次配置。
3. 选择材料来源。使用内置 TXT 时，可选择「校园失物招领管理系统」或「河道水质监测与分析」，并以 **2026-11-20** 为演示基准。使用 Word 时，选择「上传 DOCX」，在同一个入口选中一份或多份文件。核对每份文件的类型，需要时使用该行下拉菜单修改，再点击「开始真实审阅」。`samples/docx` 提供了可直接测试的模拟材料。
4. 展开“实际执行轨迹”，可看到模型请求、模型返回的原生 `tool_calls`、工具参数和返回值。完成后查看、下载中文报告及轨迹。
5. 保持命令窗口和 LM Studio 开启。按 `Ctrl+C` 停止页面服务；停止过程中在跑的任务可能中断。

PowerShell 等价启动方式：

```powershell
Set-Location '你的解压目录\graduation-review-agent'
powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-Demo.ps1
```

启动脚本可反复运行，会复用已有虚拟环境。Python 3.10 及以上可用；本机目标版本为 3.14.2。默认模型地址为 `http://127.0.0.1:1234/v1/chat/completions`。

## 代码 ZIP 静态分析 API

沿用原 `/api/v1/reviews` 接收 ZIP，可单独提交，也可与截图和 DOCX 混合提交。通过 `project_id` 归档。无需新增依赖或数据库表。

```powershell
.\.venv\Scripts\python.exe -X utf8 api_example.py .\学生项目.zip --project-id DEMO-CODE
```

Agent 列出 Java、Python、JavaScript/TypeScript 的源码、测试和常见配置，再按需读取重点文件及行号。报告区分可见的具体实现、声明或占位、检查范围内未发现和静态无法确认，逐项附原文。原 ZIP 保留在 `runs/<编号>/materials`，哈希、位置和结构化发现沿用现有 MySQL 记录。分析过程中只读取 ZIP 里的受支持文本，运行与测试结果留待独立核验。上传和响应字段见 [API.md](API.md)。

同一请求提交聊天截图和代码 ZIP 时，Qwen 还会对截图中的具体功能声明和技术问题查询相关源码。报告会列出消息原文、代码依据、两侧的关系和待核验事项。没有可靠对应关系时标为「无法对应，待核验」。同一发现的图片和代码引文通过原材料编号写入现有 MySQL 证据表。

```powershell
.\.venv\Scripts\python.exe -X utf8 api_example.py .\指导聊天.png .\学生项目.zip --project-id DEMO-CROSS
```

## 聊天截图 API

在已创建 `.venv` 的项目目录安装本地 OCR 依赖。此步骤下载程序包和随包提供的权重，分析运行时只使用本地文件。

```powershell
.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
```

通过原 `/api/v1/reviews` 的 `files` 提交 PNG、JPG 或 JPEG。每次最多 10 份材料，截图可与 DOCX 混合提交。下面的文件名可替换为本机文件。

```powershell
.\.venv\Scripts\python.exe -X utf8 api_example.py .\截图1.png .\截图2.jpg --project-id DEMO-CHAT
```

截图使用 RapidOCR 的 PP-OCRv6 small CPU 模型。保留每张原图，结果按截图分别记录正文、左右位置、可见时间和身份线索。消息的原图像素坐标、识别候选及其状态保存在 JSON。

Qwen 通过 `read_chat_messages` 读取可引用的已识别消息，生成指导意见、反馈、进展线索、技术问题和待办专题，程序按消息编号附上原图证据。混合任务额外支持截图与 DOCX 的证据对照。身份待人工确认，学生自述保留为声明。截图没有可引用消息时只报告证据不足。DOCX 沿用现有 Qwen 审阅、知识库和历史查询。

## 给领导展示的操作流程

- 先选一个案例，展示其任务书、开题报告和阶段进度。两套材料均为模拟数据。
- 点击开始，展开工具事件，观察模型自己决定读取顺序和调用次数。
- 对比两个案例。失物招领核查功能范围、测试指标和数据库计划。水质监测核查点位数量、记录次数和仪器校准计划。
- 展示阶段证据。报告单独标明学生自述和所引文档内容，完成情况由教师核验。
- 最后展示真实报告和轨迹文件，说明教师仍须复核，系统不自动评分。

这些是模拟材料中的可审阅内容。模型会按材料生成检查项，每次检查标题和工具调用顺序可能不同。

## 文件与实际处理流程

```text
agent.py                模型客户端、工具白名单、循环、报告校验与保存
server.py               127.0.0.1 本地服务和实时操作页面
Start-Demo.ps1          一键建环境、检查及启动
启动演示.cmd             双击入口
progress.py              日期解析与旧版阶段报告支持
docx_input.py            读取 DOCX 正文和表格并记录原文位置
samples/docx/            仪器预约系统的3份模拟 DOCX
data/*.txt               校园失物招领案例的3份模拟材料
data/water-quality/*.txt 河道水质监测案例的3份模拟材料
tests/test_agent.py     离线基本测试（明确使用测试替身）
runs/<时间-随机编号>/    每次运行单独保存，不覆盖旧报告
  report.md             中文报告（成功时才生成）
  report.json           结构化报告（成功时才生成）
  trace.jsonl           时间戳、实际模型返回和工具输入输出
  conversation.json     发送给模型的对话记录
```

默认工具流程为 `list_documents`、`get_review_rules`、`read_document`、`record_content_checks` 和 `save_review`。模型还可检索知识和读取该项目历史索引。检查主题和数量根据材料生成；模型引用原文块编号时，程序填入真实原文和位置。缺乏材料依据时可标为待确认并说明缺口。时间只对照上传材料的计划安排，实际滞后或提交及时性不在审阅范围。最多 24 轮，失败时保留轨迹。

协议兼容：本机实测发现，Qwen偶尔把工具调用作为完整的 `{"name":"工具名","arguments":{...}}` 文本返回，并可能只带闭合的 `</tool_call>` 标签。程序只对这种完整JSON调用封套作明确兼容转换，记录 `protocol_adapter` 事件，并继续执行相同的工具白名单和参数校验。不会把普通报告文本、嵌入散文的JSON或未知工具当成调用。轨迹始终保留模型原始返回，便于区分原生调用与兼容转换。

报告中的引文必须与已加载文本逐字一致，至少4个字符。该校验保证引文存在，不能保证推理正确或发现所有问题。报告没有自动成绩结论。材料中声称存在的附件如未实际提供，不能当成验证过的附件。

## 命令行与基本测试

```powershell
# 无需LM Studio的离线基本测试
powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-Demo.ps1 -TestOnly

# 真实模型连接及原生工具调用检查
powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-Demo.ps1 -CheckOnly

# 不开网页，直接生成真实报告
.\.venv\Scripts\python.exe agent.py --review-date 2026-11-20
.\.venv\Scripts\python.exe agent.py --case water-quality --review-date 2026-11-20

# 换页面端口
powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-Demo.ps1 -Port 8766
```

离线测试覆盖专题生成、原文定位、缺失材料、规范来源权限、证据类别、历史隔离、错误修正和本地服务入口。真实模型检查与运行结果见 `验证记录.md`。

## 替换模拟材料

内置 TXT 模式可替换相应目录中的模拟材料。保留文件名中的「任务书」和「阶段进度」，并以 UTF-8 保存。DOCX 模式根据文件名、正文开头和内容线索给出分类建议。分类包括任务书、开题报告、阶段进度和其他／无法识别，均可手动修改。每次可选择 1 至 10 份 DOCX，每份最多 2 MB，合计提取文字最多 30000 字。实际可审阅长度还受本机模型上下文容量限制，建议先用样例验证。

同类材料作为独立文件保留，报告列出每份文件及其确认后的类型。仅上传部分材料时也可开始审阅，报告会列出缺项，并把无法完成的对照标为待确认。

DOCX 审阅提取正文段落和表格中的文字，报告标注原文件名和段落或表格单元格序号。若相同引文在文档中出现多次，会列出匹配位置。`runs/<编号>/sources.json` 保存提取文字和位置映射，DOCX 原件在同次运行的 `materials` 子目录。图片、扫描页、页眉页脚和嵌入附件不在本轮解析范围内。

计划日期请连同对应工作写入材料同一段落或单元格，便于对照和引用。

## 本地与数据边界

页面仅监听 `127.0.0.1`，不开放局域网。模型接口只允许明确端口的HTTP回环IP，禁用代理和重定向，避免误发到云接口。项目本身无外部依赖下载和云API；LM Studio 的下载、更新等自身行为不由本项目控制。保持 LM Studio 的访问范围为本机。

材料和完整工具结果会保存在本机运行日志中。本原型仅允许模拟数据演示；不要放入真实学生信息。页面无需用户账号，不作为多用户或生产服务。每次只能运行一个任务。

## 常见问题

- **模型连接失败**：确认 LM Studio 已加载模型并启动端口1234服务。先运行 `-CheckOnly`，保存错误文本。接口可聊天不代表一定支持工具，本项目会检查原生 `tool_calls`。
- **上下文不足**：在 LM Studio 将上下文长度设为8192或更高（按内存余量调整）；先用附带的三份短材料验证。16GB RAM应避免同时加载多个大模型。
- **超时或很慢**：单次模型请求超时为180秒。检查 LM Studio 的模型加载、GPU卸载设置和队列；保留失败日志后重试。页面会持续轮询状态，尚未返回的推理不会显示为已完成。
- **引用校验反复失败**：打开轨迹查看 `save_review` 的工具错误。模型需使用原文标点逐字引用；达到24轮会明确失败，可重试或使用更强的本机模型。
- **页面端口占用**：用 `-Port 8766` 重启；不要直接关闭不明进程。
- **终端中文乱码**：优先用一键脚本，它会启用Python UTF-8；报告和日志本身以UTF-8保存。
- **修改模型或端口**：启动前设置 `$env:LOCAL_LLM_MODEL='模型完整ID'`、`$env:LOCAL_LLM_URL='http://127.0.0.1:1234/v1/chat/completions'`。模型必须支持原生工具调用。
- **虚拟环境从其他电脑复制后不可用**：解压发布包到新目录后运行脚本即可创建新环境。发布包不包含 `.venv`。

若在另一台环境运行，不能把这里的本机验证当成那台机器的连通证明。应运行检查及完整审阅，把本机 `runs` 目录中相应失败轨迹回传分析；仅使用模拟材料。
