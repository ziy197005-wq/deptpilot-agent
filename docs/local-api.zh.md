# 本地 Agent 服务

使用已部署的 Nanobot-Lab 请先看[VMware 启动、连接与备份说明](vm.zh.md)。下文介绍 Windows 直接运行方式。两者共用本机 8765 端口，请分开启动。

在项目根目录用 PowerShell 运行。服务仅监听 127.0.0.1 的 8765 端口。首次安装依赖可用 `python -m pip install -e ".[rag]"`，当前虚拟环境已安装。

```powershell
Set-Location C:\Projects\deptpilot-agent
$env:PYTHONUTF8 = "1"
.\.venv\Scripts\python.exe -m nanobot.rag_api
```

按 Ctrl+C 停止。在服务运行时，可查看 [接口文档](http://127.0.0.1:8765/docs) 或 [OpenAPI JSON](http://127.0.0.1:8765/openapi.json)。本机 Ollama 提供生成和向量模型。数据库可选，配置与启动步骤见[知识库说明](knowledge-search.zh.md)。Windows 下使用单进程，不加热重载选项。

## 成员、权限和审批

1. 首次启动时，在本机终端为固定管理员 `admin` 设置密码并再次确认。密码长度 10 至 128 个字符，输入时不回显。没有默认密码。忘记管理员密码时，停服后执行 `.\.venv\Scripts\python.exe -m nanobot.rag_api --set-admin`，设置完成后重新启动。
2. 员工打开[登录页](http://127.0.0.1:8765/login)，选择「员工注册」，填写用户名、申请部门和密码。用户名和部门限 1 至 32 个中英文字符、数字、下划线或短横线。注册后处于待审核状态，不能登录，也不能自行指定角色。
3. 管理员登录[管理控制台](http://127.0.0.1:8765/admin)，在成员列表核实申请人身份，选择实际部门及只读或编辑权限，再批准或拒绝。注册审核没有 15 分钟的时限。
4. 员工审核通过后自行登录。浏览器保持登录 8 小时。管理员可以修改角色和部门、停用、重新启用或重置账号。变更授权会注销原登录并撤销待处理的删除申请。重置会清除密码，员工须用原用户名重新注册并再次通过审核。被拒绝后需管理员重置方可重新申请。

升级时旧令牌失效，无需再读取 `.rag-state/api.token`。原启用成员须用原用户名重新注册，原停用成员保持停用且需先重置。管理员应核实本人身份和原部门后再批准，避免他人获得历史会话。旧版待处理的删除申请会撤销。

| 能力 | 管理员 | 编辑 | 只读 |
|---|---|---|---|
| 问答、读文档、检索 | 默认部门 | 所属部门 | 所属部门 |
| 会话和备注 | 个人 | 个人 | 个人 |
| 模拟通讯录工具 | 可用 | 可用 | 禁用 |
| 上传、改写、同步向量、申请删除 | 可用 | 可用 | 禁用 |
| 成员管理、审批、审计 | 全局 | 禁用 | 禁用 |

权限受服务端工具开关和允许列表进一步限制。服务端根据已登录账号确定角色和部门，客户端不能通过 profile 或请求参数切换部门。部门名完全一致才会共享知识库，包括大小写。填写「默认」可以共享原有文档。管理员可审批所有部门的删除，问答和检索仍使用默认部门。切换部门或工具权限时先释放旧 MCP 子进程，再按当前授权范围建立连接。同一时刻只保留一组业务工具。

### 本地演示

1. 让三名员工分别注册，管理员批准同一部门的一名编辑和一名只读成员，以及另一部门的成员。使用独立浏览器配置或依次退出再登录。不要使用敏感材料做演示。
2. 编辑在知识库上传测试文档。同部门只读成员可以搜索，其他部门无法检索。使用相同的 profile 和 session 也无法读取其他成员的个人会话。
3. 编辑保存修改后填写删除原因，再选择「申请删除」。管理员在「删除审批」核对原因、申请人、部门、文档名和版本，再选择拒绝或批准。原因保存在审批表中，请勿粘贴敏感内容。重复提交同版本沿用首次原因及期限。批准将永久删除对应版本，请先自行备份。
4. 申请有效期 15 分钟。文档内容发生变化、账号停用、重置账号、修改权限或已审批时，原申请无法再次删除文件。管理员本人的删除也需要第二步批准，允许管理员审批自己的申请。文档编辑保存无需审批。
5. 在「操作审计」按员工、部门、文件名、工具、接口或请求编号查找，也可以只看失败请求。SQLite 最多保留 2000 条 HTTP 访问记录，每次显示最新 100 条匹配结果。审计记录不含删除原因、密码、登录凭据、问答正文或工具参数。目标可能包含文件名、成员名等元数据。

原样保存角色和部门保留员工会话与待审申请。实际变更权限会注销会话并撤销待审申请。

聊天页可切换「制度核验」。每次最多 256 字，仅在本人部门范围检索，不读取个人记忆或保存本次会话。模型可选取原文并由程序附出处，也可在依据不足时拒答。离线或内存不足时只显示候选，不能当作已核验的结论。使用云端模型时，问题与候选可能发给云端。

成员、审批和日志保存在当前工作区下的 `.rag-state/access.sqlite3`。新部门使用工作区下 `.departments/<部门摘要>/workspace/knowledge`。目录由服务生成。调岗后只访问新部门，原部门的会话和文档不会随之迁移。停用账号不会删除其历史数据。

设计参考 [PyCasbin 按域授权模型](https://github.com/casbin/pycasbin/blob/master/examples/rbac_with_domains_model.conf) 和 [OpenAI Agents SDK 人工审批流程](https://github.com/openai/openai-agents-python/blob/main/docs/human_in_the_loop.md)。本项目在 FastAPI 端实现固定角色和持久化删除申请，无需安装这两个框架。

## 浏览器问答

保持启动窗口打开，访问[问答页](http://127.0.0.1:8765/chat)。未登录时会先进入登录页。根地址也提供登录入口。

- 「Agent 问答」显示回答、调用工具的顺序和服务耗时。本地 Ollama 使用默认档案，每次新对话分配独立会话。会话明文保存在本机。新对话、退出登录和刷新只清空页面，不删除已保存的会话。
- 「查原文」直接检索最多 256 字的查询，展示候选片段、文件和行号，不写入会话。若内存保护阻止 Agent 生成，页面也会展示检索原文并注明原因。
- 云端问答只提交当前问题，不携带本地会话。Agent 可能把调用工具得到的内容发给配置的模型，请避免使用敏感资料。

## 知识库管理

打开 [知识库管理](http://127.0.0.1:8765/knowledge)，与问答页共用登录状态。聊天页和接口文档也提供入口。管理页只操作当前配置的工作区，默认是 `examples/local-rag/knowledge`，不改动评测题库。

1. 上传 UTF-8 的 .md、.txt，或选择 .pdf、.docx 提取文字。文件名以中文、字母或数字开头，不含目录。先核对草稿，点击保存后才进入知识库。保存时忽略首尾空白及换行格式差异检测重复内容，重复会提示已有文件名。单份文本最多 256 KiB，整库读取预算 1 MiB、5000 块。
2. 点击文档查看已保存的正文分块、章节和行号。默认按行处理，长行优先在句末切分，每块最多 500 字符，重叠最多 50 字符。编辑页可修改或申请删除文档。版本冲突时先复制草稿，再刷新列表核对最新内容。
3. 在检索调试中输入关键词。默认 BM25 不加载模型。选择「按项目配置」可测试混合检索和降级，可能调用 Ollama。两种模式均只查询已保存文档。
4. 配置向量模型及数据库密码后，可点击「同步向量索引」。它按当前目录和向量模型同步去重后的内容，移除失效向量，报告新增、复用和移除数量。同步时如有文件未完整读取或可用内存不足会暂停。未同步时，下次成功使用 pgvector 检索也会自动更新。

### PDF、Word 和分块配置

PDF 和 DOCX 原文件最多 8 MiB。解析在本地临时目录完成，原件不入库。PDF 最多 100 页，带文字的页面转成 Markdown，以页码作标题。DOCX 段落和表格转为纯文本。不支持旧版 .doc、加密文档或 OCR，混合扫描件中的图片文字可能缺失。引用行号指向保存后的草稿文本。

在 `configs/local-rag.json` 的 `tools.file` 中修改以下字段后重启服务。管理页、Agent 和 MCP 共用这套分块规则。

| 字段 | 本地配置 | 作用 |
|---|---|---|
| knowledgeChunkStrategy | sentence | 优先在句末切分，超长句再尝试分句、空白和字符边界。fixed 沿用固定长度 |
| knowledgeChunkSize | 500 | 每块 64 至 1000 字符 |
| knowledgeChunkOverlap | 50 | 相邻长段重叠字符数，从 0 到块长的一半 |
| knowledgeHeadings | true | 识别 Markdown 的一至六级井号标题，章节路径参与检索，正文行号不变 |
| knowledgeParentChars | 850 | 同一行拆出多个子块时，若整行不超过此长度，检索命中后恢复整行并去重。设为 0 关闭 |
| knowledgeQueryExpansion | true | 分别使用原词和办公同义词归一化两路 BM25 排名，按加权倒数排名融合 |
| knowledgeMinSimilarity | 0.45 | 进入混合检索的向量候选最低余弦相似度。范围为 -1 至 1，-1 关闭过滤。关键词候选独立保留 |

在「检索调试」里选择「关键词 BM25」查看原始子块，选择「按项目配置」查看合并结果。归一化候选和向量候选是融合前各路的数量，可能包含同一份证据，不能直接相加。超过父块长度限制的行只返回命中片段。切换向量模型后应重新测量相似度分布。

标题模式跳过围栏代码块中的标题标记，每级标题最多保留 64 字符。修改分块后可在管理页预览并同步向量索引。其他工作区默认使用固定长度且不开启标题模式。

分块实现参考 LlamaIndex 的 [SentenceSplitter](https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/node_parser/text/sentence.py) 和 [MarkdownNodeParser](https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/node_parser/file/markdown.py) 的设计思路（[MIT 许可证](https://github.com/run-llama/llama_index/blob/main/LICENSE)）。本项目按字符预算在同一原文行内保留完整句子，遇到超长无标点文本再固定切分。不会把相邻行的不同制度合并，也不引入外部分词模型。

## 查看执行链路

管理员可通过 `GET /v1/admin/metrics` 查看最近 512 次已认证问答和查询的阶段耗时分布。通过 `?trace_id=编号` 查单条。编号取自响应头 X-Trace-ID，与审计编号一致。统计口径及使用方法见[分段计时说明](observability.zh.md)。

在「Agent 问答」下发送问题，收到响应后展开回答下方的「执行链路」。记录来自本次请求的 trace 字段，按步骤开始顺序展示。刷新后不会从历史会话恢复。可对照观察以下几种路径。

- 输入「3+4」，在 guided 策略开启整数快捷计算且内存充足时，可看到本地算术计算，不调用对话模型。
- 输入「新员工如何领取门禁卡？」，观察模型是否调用知识库、返回多少候选、使用何种检索方式，以及是否再次核对证据或改写检索词。命中数不代表答案正确。
- 可用内存不足时，若请求入口触发保护，会直接查原文，最后返回候选证据。若执行途中触发保护，已完成的步骤仍然可见。

步骤耗时只覆盖对应操作，检索工具内部的向量化、重排等耗时合并显示。请求总耗时还包含工具初始化等开销，并行步骤可能重叠。链路不包含问题、模型推理内容、工具参数或原文。独立「查原文」及 HTTP 错误响应不返回 Agent 链路。

## 一次完整请求

在另一个 PowerShell 窗口登录，后续请求复用当前窗口的登录会话。

```powershell
Set-Location C:\Projects\deptpilot-agent
$base = "http://127.0.0.1:8765"
$credential = Get-Credential -UserName admin -Message "输入 Nanobot 管理员密码"
$body = @{name=$credential.UserName; password=$credential.GetNetworkCredential().Password} | ConvertTo-Json
Invoke-RestMethod "$base/v1/auth/login" -Method Post -SessionVariable account -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($body))
Remove-Variable body, credential
Invoke-RestMethod "$base/health"
Invoke-RestMethod "$base/v1/tools" -WebSession $account
$json = @{question="差旅报销期限是几天？"} | ConvertTo-Json
Invoke-RestMethod "$base/v1/agent/chat" -Method Post -WebSession $account -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($json))
Invoke-RestMethod "$base/v1/auth/logout" -Method Post -WebSession $account
```

正常模式下 answer 包含最终回答，tools 记录调用顺序。若可用内存低于保护阈值，mode 为 retrieval_only，answer 为空，retrieval.hits 提供候选原文，不写入会话。该模式只检索问题前 256 个字符。

## 接口

登录页、注册与登录接口、健康检查和接口文档公开。业务请求使用登录后的 HttpOnly Cookie。下表路径均以 /v1 开头。

| 方法及路径 | 用途 | 示例请求体 |
|---|---|---|
| POST /auth/register | 申请员工账号 | 用户名 name、部门 department、密码 password |
| POST /auth/login | 登录 | name、password |
| POST /auth/logout | 退出 | 无 |
| GET /admin/users | 列出员工和申请 | 无 |
| PUT /admin/users/{name} | 批准、更新或启用 | `{"action":"approve","department":"研发","role":"reader"}`，action 可选 approve、update、enable |
| POST /admin/users/{name}/{action} | 拒绝、停用或重置 | 路径中 action 可选 reject、disable、reset |
| GET /admin/approvals | 查看审批队列 | 无 |
| POST /admin/approvals/{number} | 批准或拒绝 | `{"action":"approve"}` 或 `{"action":"reject"}` |
| GET /admin/audit | 搜索审计元数据 | 可选 q（最长 128 字）、errors=true（仅 HTTP 400 及以上） |
| GET /models | 当前模型配置与可用内存，不检查模型是否在线 | 无 |
| GET /tools | 发现被允许的 MCP 工具及其参数 | 无 |
| POST /agent/chat | 自动选择工具并回答，可选 profile 和 session | `{"question":"谁审批年假？","profile":"demo","session":"A"}` |
| POST /agent/chat | 制度核验，不能同时传 profile 或 session | `{"question":"报销期限？","policy_only":true}` |
| POST /knowledge/search | 返回前 1 至 5 条候选和来源 | `{"query":"年假","limit":3}` |
| POST /knowledge/keywords | 仅用 BM25 调试 | `{"query":"年假","limit":3}` |
| POST /knowledge/extract?format=pdf | 提取临时草稿，格式可选 pdf 或 docx | 原始二进制文件 |
| GET /knowledge/documents | 文档列表、分块和跳过数量 | 无 |
| GET /knowledge/document?name=制度.md | 读取原文、版本 revision 和预览 | 无 |
| PUT /knowledge/document?name=制度.md | 新建；更新时追加 &revision=当前版本 | text/plain 原文 |
| DELETE /knowledge/document?name=制度.md&revision=当前版本 | 提交删除申请，返回 202 和申请编号 | 网页必填，API 可省略请求体。传入时使用 `{"reason":"已合并到新版制度"}`，限 1 至 160 字 |
| POST /knowledge/sync | 增量同步 pgvector | 无 |
| POST /tools/department_lookup | 查询模拟分机 | `{"department":"信息技术部"}` |
| GET /profiles/{profile}/memories | 列出档案备注 | 无 |
| PUT /profiles/{profile}/memories/{key} | 新增或覆盖一条备注 | `{"value":"出差优先坐高铁"}` |
| DELETE /profiles/{profile}/memories/{key} | 删除该条备注 | 无 |
| POST /profiles/{profile}/recall | 按相关性查找备注，受配置的 memoryTopK 限制 | `{"query":"交通偏好"}` |
| GET /profiles/{profile}/sessions/{session} | 读取本地会话 | 无 |
| DELETE /profiles/{profile}/sessions/{session} | 清除指定会话，保留长期备注 | 无 |

## 运行边界

- 这是本地单进程演示服务。授权只覆盖 HTTP 入口和该入口启动的 MCP 工具。能直接读写本机文件、运行 CLI 或启动独立 MCP 服务的用户不受这层授权限制。不要直接暴露到公网。路径中的名称限 1 至 64 个中英文字符、数字、下划线或短横线。会话与备注以明文保存在本机，切换为云端模型后不能在问答中携带个人档案或会话。
- 成员按角色访问所在部门知识库和个人记忆。文档管理不注册为 Agent 或 MCP 工具。客户端不能指定文件路径、模型地址、系统指令配置或任意工具名。模型与工具配置在启动时加载，修改后重启生效。
- 模型与 MCP 共一个执行位，关键词检索与工单列表共两个执行位，合计最多四个请求等待 15 秒。受保护写操作独占执行。排队超时、队满或独占冲突返回 429，可按 Retry-After 稍后再试。401 表示未登录、登录已过期或凭据错误，403 表示功能未授权，422 表示参数不合法，502 表示工具或模型调用失败，503 表示内部服务不可用，504 表示超时。
- X-Queue-Ms 为排队毫秒数。X-Audit-Status 为 unavailable 表示审计落库失败，请核对业务结果，避免重复提交。详见[可靠性说明](reliability.zh.md)。
- 响应头 X-Request-ID 与 X-Elapsed-Ms 用于识别请求和查看服务耗时。/health 只表示进程存活及繁忙状态。服务不自动启动 Docker 或 Ollama。

## 验证

### 知识库业务验收

在仓库根目录运行 [验收脚本](../scripts/accept_knowledge.py)。脚本在临时目录初始化账号库、随机密码和文档，结束后自动清理。它通过进程内 HTTP 客户端访问 FastAPI，每个账号有独立的登录会话。检索使用真实 stdio MCP 子进程与 BM25，无需先启动网页服务、Docker 或 Ollama。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m scripts.accept_knowledge
```

| 步骤 | 验收标准 |
|---|---|
| 1. 注册和授权 | 研发编辑、研发只读员工和财务编辑审核前无法登录，批准后获得指定角色 |
| 2. 文档入库 | DOCX 提取后未保存时无法读取，保存后能预览分块，财务能另外保存同名文件 |
| 3. 权限隔离 | 只读员工不能改写、删除或查审计。搜索“门禁卡”，研发只见蓝桥窗口，财务只见银杏窗口 |
| 4. 待审状态 | 研发编辑提交指定版本的删除申请，不能自行批准，审批前仍能检索 |
| 5. 审批后复查 | 研发文件读取返回 404，搜索为空。重复审批返回 409，财务同名文档仍可检索 |
| 6. 审计核对 | 申请和批准可通过同一审批编号关联，记录越权请求，日志不包含两份测试正文 |

成功时依次输出 1/6 至 6/6 并以 0 退出。失败时在首个未满足的条件停下。HTTP 状态不符时会显示接口、预期值、实际值和请求 ID。这套测试不覆盖浏览器交互、模型生成或向量召回。

### 真实模型联合验收

单独启动本机 Ollama，确认已安装配置中的对话和向量模型、可用内存充足。无需 Docker。运行以下命令。

```powershell
.\.venv\Scripts\python.exe -u -X utf8 -m scripts.accept_knowledge --hybrid
```

在以上六步中追加四次非空库检索检查、三道真实 Agent 问答。脚本使用临时部门、内存向量和本机 Ollama，按顺序执行，保留内存保护及请求后卸载。每个部门只有一条测试制度，关闭重排。检索检查要求实际模式为 hybrid 且有一个向量候选。问答要求调用知识库、各轮均为 hybrid、返回预期原文与行号或明确拒答。空库单独验证零命中。出现跳过、降级或回答不符时联合验收失败，前面的业务检查仍可独立通过。

2026-12-15 本机 qwen3.5:2b 和 bge-m3:latest 的联合检查为 7/7。研发只读和财务编辑分别引用各自 badge.md 第 1 行的蓝桥、银杏窗口。询问补办费用时两次检索后返回“资料不足。”。此结果只覆盖这三道合成问答，不代表真实企业准确率。真实 pgvector 需单独验证。

排查时看「执行链路」和「检索调试」。low_memory 表示可用内存不足，embedding_error 表示向量生成或处理失败，两个分支都可回退到词法检索。读取文档不完整时，自动同步返回 sync_deferred=incomplete_scan，仅查询成功读取的片段，等完整扫描后再清理持久化索引。内存向量在下一次检索时剔除已不在文档集合内的内容。

### Agent 评测和接口回归

要比较工具选择、检索命中和回答规则匹配率，请参考[独立 Agent 评测](../examples/agent-eval/README.md)。无需启动 HTTP 服务。

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/agent/test_rag_api.py
```

测试使用临时工作区和真实 stdio 子进程，覆盖鉴权、参数校验、工具发现、知识检索、档案隔离、低内存降级、并发拒绝和错误恢复。测试不需要云端密钥。
