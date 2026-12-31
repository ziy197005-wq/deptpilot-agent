# 本地知识库检索

命令行与 HTTP 服务共用 [Agent 运行逻辑](../nanobot/agent/rag_runtime.py)。启动服务、鉴权与接口示例见 [FastAPI 使用说明](local-api.zh.md)。

## MCP 工具接入

在项目根目录检查工具发现。第一条 Python 命令只做握手与发现，不调用模型。

```powershell
$env:PYTHONUTF8 = "1"
.\.venv\Scripts\python.exe scripts/local_agent.py --list-tools
.\.venv\Scripts\python.exe scripts/local_agent.py "新员工领电脑该找哪个部门？该部门分机是多少？"
.\.venv\Scripts\python.exe -m pytest -q tests/agent/test_business_mcp.py tests/agent/test_local_rag_loop.py
```

当前 [运行配置](../configs/agent-runtime.json) 选择 stdio，无需额外端口或 Docker 容器。客户端先初始化并通过 tools/list 获取名称、描述和参数约束。模型选择工具后，AgentRunner 通过注册表发起 tools/call，将结果交回模型。工具在模型侧沿用原名，nanobot 日志中可见带 mcp_business_ 前缀的注册名。

命令行单次问答结束时关闭连接。HTTP 服务按需启动一个业务子进程，工具发现、问答和检索复用同一注册表。每次借用先检查已建立的连接，探测超过 2 秒或失败时先关闭再重建。工具返回错误、请求取消或异常时丢弃当前连接，业务调用不会由复用层自动重发。空闲 90 秒或服务关闭时回收子进程。文件内容仍在每次检索时读取。

生命周期设计参考 [MCP Python SDK 的 SessionGroup](https://github.com/modelcontextprotocol/python-sdk/blob/main/src/mcp/client/session_group.py)（[MIT 许可证](https://github.com/modelcontextprotocol/python-sdk/blob/main/LICENSE)）。本项目复用 Nanobot 已有的连接所有者任务，用应用级异步上下文统一控制释放，保留原有单任务限制。参见[性能对照](../examples/agent-eval/README.md)。

| 配置项 | 作用 |
|---|---|
| toolTransport | stdio 使用 MCP，direct 供本地对照调试。MCP 启动或发现失败时报告错误，不自动改为直接调用。 |
| allowedTools | 本次允许的工具名。可只保留 knowledge_search 或 department_lookup，空列表关闭全部业务工具。 |
| toolTimeout | 单次 MCP 调用的秒数，默认 90。启动与发现另有 25 秒超时。 |

知识库还受 tools.file.enable 和 knowledgeSearch 开关约束。模型不能指定工作区、文件路径、命令或数据库地址。通讯录使用模拟数据。固定检索脚本只申请知识库权限。记忆、主模型、向量与数据库内部接口不走 MCP。白名单限制本地进程提供的功能，不提供多用户身份认证。

关键源码为 [客户端与服务端](../nanobot/rag_tools.py)、[上游 MCP 客户端](../nanobot/agent/tools/mcp.py) 和 [集成测试](../tests/agent/test_business_mcp.py)。要在其他本地 MCP 客户端使用，可将 command 设为虚拟环境的 python，cwd 设为项目根目录，args 设为以下数组。独立运行时默认只有关键词检索及模拟通讯录。

```json
["-m", "nanobot.rag_tools", "--workspace", "C:/Projects/deptpilot-agent/examples/local-rag", "--allow", "knowledge_search", "department_lookup"]
```

## 本地会话、长期记忆与上下文预算

在项目根目录运行。以下示例使用虚构的个人偏好。记忆管理不调用生成模型。

```powershell
$env:PYTHONUTF8 = "1"
.\.venv\Scripts\python.exe scripts/local_agent.py --profile demo --remember 交通偏好 "出差优先坐高铁"
.\.venv\Scripts\python.exe scripts/local_agent.py --profile demo --session A "年假如何申请？"
.\.venv\Scripts\python.exe scripts/local_agent.py --profile demo --session A "需要提前几天？"
.\.venv\Scripts\python.exe scripts/local_agent.py --profile demo --session B --recall "去外地办公通常怎么走？"
.\.venv\Scripts\python.exe scripts/local_agent.py --profile demo --memories
```

- 不带参数的问答仍不读写个人记忆。指定 `--session` 后，本地生成成功的用户问题和最终回答以明文保存，不保存中间工具消息。低内存只展示候选资料时不追加会话。只指定 `--profile` 时可读长期备注，不保存本轮对话。
- 同一档案的不同会话共享显式备注，各自保留短期历史。省略档案时使用 default。重复保存同名备注会更新它。每个档案最多 24 条，每条最多 240 字符。不要保存密码、密钥或敏感数据。
- 会话由 nanobot 的 SessionManager 管理。示例工作区的 SQLite 数据位于 examples/.rag-state/，已排除在 Git 之外。档案名用于区分数据，不提供登录认证。记忆功能仅开放给当前本机 Ollama 配置，切换到云端提供方时禁止携带记忆。
- 问答前按当前问题召回个人备注。默认最多两条，语义相似度阈值为 0.55，另用 BM25 补充。小规模备注临时计算向量，不写入企业知识库。内存不足、向量接口异常时仅按关键词匹配。个人偏好不能作为公司制度证据。
- 历史与备注共享 768 Token 上限，并根据模型窗口、当前问题、工具定义和预留输出空间进一步收紧。优先保留最近一轮，再放入备注、相关旧问答和近期问答。按完整问答对选取，不改写原始记录。统计基于 nanobot 的 cl100k_base 估算，不是 Qwen 实际账单。

以下命令分别移除指定备注和清除指定会话。删除备注不会改写历史回答，清空会话也不删除跨会话备注。

```powershell
.\.venv\Scripts\python.exe scripts/local_agent.py --profile demo --forget 交通偏好
.\.venv\Scripts\python.exe scripts/local_agent.py --profile demo --session A --clear-session
```

可用 `python -m pytest -s tests/agent/test_rag_memory.py` 重跑模拟测试。默认预算下，20 轮构造历史从估算 3549 Token 选到 710 Token。此数字只衡量送入模型的历史部分，不代表整体推理成本降低同等比例。

## 切换生成模型

两个脚本共享 [RagChat](../nanobot/providers/rag_chat.py)，使用 Nanobot 原生响应类型，直接访问 Ollama，云端复用 OpenAICompatProvider。AgentRunner 仍负责执行工具和控制循环。切换只影响本项目脚本，未重写 nanobot 全局模型工厂。首次在新机器安装需执行 `python -m pip install -e ".[rag]"`。

1. 在 [local-rag.json](../configs/local-rag.json) 中修改 `modelPresets.primary.model`。同一个 Ollama 服务下，兼容的模型可先只改这个值。新模型需已安装，Agent 需要工具调用能力，guided 和固定检索问答还要求 JSON Schema 输出。主模型变更无需重建向量。
2. 同一预设中调整 `maxTokens`、`contextWindowTokens` 和 `temperature`。Ollama 的 `reasoningEffort` 设为 `none` 时关闭思考，删除此项时沿用模型默认，其他非空值开启思考。OpenAI 兼容接口不会收到 Ollama 的思考、卸载和上下文参数。
3. 在 [agent-runtime.json](../configs/agent-runtime.json) 选择 `strategy`。默认 `guided` 强制单次单工具、单条证据选择和部门核实。可关掉 `integerShortcut`，用 `maxQueryRewrites` 限制换词次数。改为 `native` 后跳过这些补偿，模型直接接收工具结果并组织最终回答，可以返回多个工具调用，也需要自行保证引用正确。两种模式都受 `maxIterations` 限制。仅在需要时开启 `parallelTools`。
4. 本机默认保持 `unloadAfterRequest=true` 和 `knowledgeMemoryGuard=true`。前者控制 Ollama 主模型请求结束后卸载，后者控制 Windows 内存检查。关闭卸载不适合这台低内存电脑。独立的词向量和重排仍使用本机 Ollama，由 `knowledgeEmbedding` 和 `knowledgeReranker` 分别指定，重排设为空字符串即可关闭。

使用 OpenAI 兼容服务时，将 `primary.provider` 设为 `custom` 或 `openai`，并设置对应的 `providers.custom.apiBase` 或 `providers.openai.apiBase`（含 /v1）、模型名及环境变量 `NANOBOT_RAG_API_KEY`。不要把密钥写入项目配置。外部服务会收到问题和被送入模型的资料，切换前确认数据可外发。只通过了模拟接口测试，不同服务对工具和结构化输出支持程度可能不同。

## 检索、证据核对与拒答

本地服务先分别检索原查询和办公词汇归一化后的查询。例如「带薪休假」可以匹配「年假」。两路 BM25 通过加权倒数排名融合，权重分别为 1 和 0.85。启用向量时，先按余弦相似度过滤向量候选，再与词法排名融合。词法和向量权重为 0.2 和 1，两个阶段的排名常数均为 5。模型不可用时保留词法检索。调整入口见[本地配置](local-api.zh.md)。

知识库索引只保存子块的向量。排序完成后，长度允许时将命中子块展开到其所在原文行，按文件和行号去重。不会把相邻制度合并到同一引用中。实际原文仍从工作区读取。

在 guided 模式下，普通制度问题只要求模型选出能回答问题的证据编号。涉及联系信息时，模型还需提出原文可核对的部门名。没有证据、编号越界或返回无效时，可在改写预算内换词重试。重试后只核对最新检索结果，忽略仅有标点和大小写差异的重复查询。耗尽预算后返回「资料不足」。native 模式仍由模型自主决定引用与回答。

设计参考了 LlamaIndex 的[父子节点合并](https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/retrievers/auto_merging_retriever.py)和[相似度过滤](https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/postprocessor/node.py)（[MIT](https://github.com/run-llama/llama_index/blob/main/LICENSE)），以及 Haystack 的[多路文档合并](https://github.com/deepset-ai/haystack/blob/main/haystack/components/joiners/document_joiner.py)（[Apache 2.0](https://github.com/deepset-ai/haystack/blob/main/LICENSE)）。实现复用本项目的行号、BM25、向量缓存和加权排名函数，无需安装这两个框架。

## 可选重排与检索评测

项目配置 configs/local-rag.json 已启用按需重排。将 `tools.file.knowledgeReranker` 设为空字符串可关闭。BM25 与向量的首条不一致、或只有向量命中时才尝试重排。候选不足两条时跳过。模型从前五条中选出一条置顶，其余条款保持相对顺序。超时、返回无效编号或数据格式错误时沿用原顺序。重排不负责判断是否应该拒答。

### 内存保护

本地配置的 knowledgeMemoryGuard 在 Windows 下默认开启。启动生成前可用内存低于 3.5 GiB 时只显示候选原文，低于 3 GiB 时再跳过 BGE-M3，使用带少量办公词汇归一化的 BM25。此时向量库同步延后至下次正常检索。阈值是本项目的保守选择，不能保证运行过程中内存不会继续下降。生成上下文设为 4096，生成上限 512。日常请求结束后要求 Ollama 卸载模型，因此冷启动可能更慢。请避免多个窗口同时跑问答和评测。

在项目根目录运行以下命令，重新生成 examples/retrieval-eval/adaptive.json。评测独立于问答开关，使用本地配置中的问答模型重排，分阶段预热并批量处理。内存不足时会暂停，保留已有结果。

```powershell
.\.venv\Scripts\python.exe scripts/eval_retrieval.py
```

详细结果、失败案例和计时口径见[本地检索评测](../examples/retrieval-eval/README.md)。

## PostgreSQL 与 pgvector

在项目根目录运行以下命令。首次安装时使用 Python 3.11+ 的虚拟环境安装可选依赖 `pip install -e ".[rag]"`。本机已安装。Docker Desktop 需处于运行状态。

```powershell
.\.venv\Scripts\python.exe scripts/start_rag_db.py
.\.venv\Scripts\python.exe scripts/local_rag.py "差旅报销期限是多少？"
.\.venv\Scripts\python.exe scripts/local_agent.py
```

启动脚本创建本地随机密码文件 .env.rag，两个问答脚本自动读取。请保留此文件，不要分享或提交。数据库仅监听 127.0.0.1:55432，使用独立卷 nanobot-local-rag_vectors。可用以下命令停止数据库并保留数据，下次重新运行启动脚本。

```powershell
docker compose --env-file .env.rag -f compose.rag.yml stop
```

在 examples/local-rag/knowledge/ 中添加、编辑或移除文档，保留目录。下次知识库查询会自动同步。按工作区路径和模型名隔离，按片段文本的 SHA-256 去重。数据库保存哈希和 1024 维向量，原文和行号从文件实时读取。移动工作区或更换模型会建立新分区，旧分区不会自动清理。每次仍需计算问题向量，并扫描本地文件供 BM25 使用。

local_rag.py 输出新增、复用和移除的唯一片段数。数据库不可用时显示 memory_fallback，仍可使用内存检索。没有密码配置时直接使用内存。集成测试使用临时工作区，可在 PowerShell 设置 `$env:TEST_LOCAL_PGVECTOR='1'` 后运行 `python -m pytest tests/tools/test_knowledge_postgres.py`。

## 运行本地 Agent

在项目根目录运行。需要本机 Ollama、qwen3.5:2b 和 bge-m3:latest。

```powershell
$env:PYTHONUTF8 = "1"
.\.venv\Scripts\python.exe scripts/local_agent.py "新员工领电脑该找哪个部门？该部门分机是多少？"
.\.venv\Scripts\python.exe scripts/local_agent.py "员工餐补标准是多少？"
.\.venv\Scripts\python.exe -m pytest -q tests/agent/test_local_rag_loop.py
```

命令行先输出工具名和参数，再输出回答。示例制度和通讯录均为虚构数据。可在以下三个位置观察调用流程。

1. scripts/local_agent.py 的 run 将 MCP 发现并获准使用的只读工具传入 nanobot 的 AgentRunner。默认独立运行，最多四轮。使用 --session 可延续之前的问答。
2. LocalProvider.chat 让 Qwen 通过 Ollama 原生工具调用选择直接回答、检索制度或查分机。每轮仅处理首个请求。若模型猜测了用户未提供的部门，程序强制先检索制度。简单双整数加减乘由程序直接计算。
3. AgentRunner 调用注册表执行工具，将结果写回消息。LocalProvider._review 让 Qwen 选择证据编号、部门和改写词。证据不足最多换词重查一次。程序从真实命中片段提取引用和原文，从模拟通讯录读取分机，避免让模型编造号码。无证据返回“资料不足”。

| 示例问题 | 本机观察到的工具调用 |
|---|---|
| 你好 | 无 |
| 差旅报销期限是几天？ | knowledge_search |
| 信息技术部分机是多少？ | department_lookup |
| 新员工领电脑该找哪个部门？该部门分机是多少？ | knowledge_search → department_lookup |
| 员工餐补标准是多少？ | knowledge_search → 换词后再次 knowledge_search |

这些结果只覆盖示例资料。模型仍可能直接回答需要查证的问题或选错证据。当前版本一次只引用一条制度，适合单条事实查询。下方 local_rag.py 仍保留为固定检索基线。

## 使用本地 Qwen 和 BGE-M3

在项目根目录运行以下 PowerShell 命令。Ollama 需在本机 11434 端口提供 qwen3.5:2b 和 bge-m3:latest。

```powershell
$env:PYTHONUTF8 = "1"
.\.venv\Scripts\python.exe scripts/local_rag.py "新人入职找谁领电脑？"
```

脚本读取 configs/local-rag.json 和 examples/local-rag/knowledge/ 下的模拟资料。可以添加 UTF-8 Markdown 或 TXT 文件。它只注册知识检索工具，固定先检索再生成，不要求模型自主调用工具。生成走本机 Ollama 原生 /api/chat，关闭思考，要求模型选择一个支持答案的片段编号。程序将编号映射到文件和行号。编号为 0 或越界时显示“资料不足”。引用有效不保证内容正确，仍需核对原文。

工具在 tools.file.knowledgeEmbedding 非空时向本机 /api/embed 分批发送片段和问题，按余弦相似度排序，与 BM25 各取前 20 名，以加权 RRF 融合（k=5，关键词权重 0.2，向量权重 1）。hybrid 表示两路正常执行，bm25_fallback 表示向量服务出错或内存不足后回退到关键词检索。若整个 Ollama 服务离线，生成也会不可用。将该字段置为空字符串即可对照纯 BM25。

仅使用内存时，相同片段只在同一工具实例内复用向量。向量检索会返回最相似的候选，即使资料与问题无关，是否有依据仍由生成模型判断。

本次改造基于 HKUDS/nanobot 的 d781296。先用 BM25 建立可复现的关键词检索基线，方便后续与向量检索和混合检索比较。

## 离线演示

在项目目录下执行以下 PowerShell 命令。演示仅使用临时示例文档，无需模型或密钥。

```powershell
.\.venv\Scripts\python.exe scripts/demo_knowledge.py "差旅报销期限"
.\.venv\Scripts\python.exe scripts/demo_knowledge.py "年假申请"
.\.venv\Scripts\python.exe -m pytest -q tests/tools/test_knowledge.py
```

第一条查询应命中 knowledge/policy.md 第 2 行。第二条应命中第 3 行。示例公司的条款均为虚构。

## 在 nanobot 中启用

将下面的字段合并到 ~/.nanobot/config.json 的现有配置中，保留其他设置。将可供当前工作区使用的 UTF-8 文档放到工作区下的 knowledge 目录中，重启 nanobot。模型调用时，命中的原文可能会发送给配置的模型服务商，首次试用请使用模拟资料。

```json
{
  "tools": {
    "file": {"enable": true, "knowledgeSearch": true}
  }
}
```

可用提示词为「请调用 knowledge_search 查询差旅报销期限，并引用文件名和行号。没有依据时请明确告知。」

## 运行流程与限制

1. ToolLoader 根据文件工具和检索开关决定是否注册。默认关闭，仅向主 Agent 提供。
2. ToolRegistry 校验查询和条数，随后 KnowledgeSearchTool 在工作线程内读取当前工作区文档。
3. 仅扫描目录第一层的非隐藏 .md 和 .txt 文件，跳过符号链接。单文件最多 256 KiB，单次读取预算 1 MiB，最多 5000 个片段。长行切分遵循[本地分块配置](local-api.zh.md)，默认每段最多 500 字符，最多重叠 50 字符。
4. 中文按连续双字、英文按词匹配。BM25 默认返回前三条，最多五条。每条含文件名、行号和原文。skipped 表示未能完整处理的候选文件数。没有命中不能证明资料中不存在答案。
5. 工具只负责返回证据。离线演示没有调用模型生成回答，也没有持久化索引。开关仅控制该工具的注册，不替代文件权限或多用户隔离。
