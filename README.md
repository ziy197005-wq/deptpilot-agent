# DeptPilot · 企业部门知识库 Agent

基于 [HKUDS/nanobot](https://github.com/HKUDS/nanobot/tree/d7812966eca8db37398872df2a802641dcd0879b) 二次开发，保留上游 [MIT 许可](LICENSE)、[第三方声明](THIRD_PARTY_NOTICES.md) 与[上游说明](README.upstream.md)。初始提交为上游源码快照，省略 GitHub 自动化配置。后续按功能组织项目改动。

## 一名员工怎样查到本部门的制度？

员工登录后，FastAPI 根据会话确定部门和工具权限。AgentRunner 协调模型与 MCP 工具，从该部门的文档中检索证据，返回原文和出处。请假与报销走人工审批，模型不能替代审批人。

- 检索支持 BM25、BGE-M3、加权 RRF、按需重排及可选 PostgreSQL / pgvector。
- 管理中台支持员工注册审核、部门权限、文档版本、知识反馈和审批记录。
- 运行时提供排队限流、低内存降级、请求追踪和分阶段耗时统计。

## 快速启动

在 Python 3.12 环境中，从仓库根目录执行以下 PowerShell 命令。离线模式可以先体验账号、关键词检索与审批。

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[rag]"
$env:NANOBOT_RAG_OFFLINE = "1"
.\.venv\Scripts\python.exe -m nanobot.rag_api
~~~

首次启动按提示设置管理员密码，打开 [登录页](http://127.0.0.1:8765/login)。启用模型时先在本机 Ollama 安装 qwen3.5:2b 和 bge-m3，设置 NANOBOT_RAG_OFFLINE 为 0 并重启服务。虚拟机脚本为模板，使用前需准备自己的虚拟机、网络地址、SSH 信任与路径。仓库不含私钥、虚拟磁盘和业务数据库。

## 可复现评测

~~~powershell
.\.venv\Scripts\python.exe -m scripts.eval_bank
.\.venv\Scripts\python.exe -m scripts.eval_agent --model qwen3.5:2b --bank
~~~

本地 Qwen3.5:2B 与 BM25 在 52 道合成题中通过 50 道。两道失败涉及算术误选工具和缺少依据时错误引用。混合检索、跨部门隔离另行验收。结果仅代表实验环境。

[运行接口](docs/local-api.zh.md) · [架构与验收](docs/release-22.zh.md) · [模型调度实验](docs/scheduling-21.zh.md) · [性能追踪](docs/observability.zh.md) · [评测记录](docs/eval-22.json)
