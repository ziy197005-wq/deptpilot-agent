# DeptPilot · 企业部门知识库 Agent

**[下载稳定版源码 ZIP（main）](https://github.com/ziy197005-wq/deptpilot-agent/archive/refs/heads/main.zip)** · [查看源码](https://github.com/ziy197005-wq/deptpilot-agent) · [部署说明](docs/vm.zh.md)

DeptPilot 让员工查询本部门制度、核对原文出处、提交请假与报销申请。管理员可以审核账号、维护文档和查看审批记录。

> 第一次体验建议用下方的本机离线模式。ZIP 内含源码和示例制度，需先安装 Python 依赖。离线检索无需模型、API 密钥、Docker 或 VMware。根目录的 `启动知识库.cmd` 和 `关闭知识库.cmd` 专供已配置好的虚拟机环境使用。

## 1. 下载并打开项目

1. 安装 [Python 3.12](https://www.python.org/downloads/)（项目最低要求 3.11）。
2. 点击上方下载链接，**全部解压**。进入 `deptpilot-agent-main`，确认能看到 `pyproject.toml` 和 `nanobot` 文件夹。
3. 在该目录打开终端。Windows 可以在文件资源管理器地址栏输入 `powershell` 后按回车。

<details>
<summary>使用 Git 下载，或选择其他分支</summary>

```bash
git clone https://github.com/ziy197005-wq/deptpilot-agent.git
cd deptpilot-agent
```

日常体验用 `main`。需要验证新功能时可下载 [test 测试版](https://github.com/ziy197005-wq/deptpilot-agent/archive/refs/heads/test.zip) 或 [develop 开发版](https://github.com/ziy197005-wq/deptpilot-agent/archive/refs/heads/develop.zip)。

</details>

## 2. 安装并启动

首次安装需要联网。按操作系统选择一组命令，逐行执行。安装完成后保留项目目录和 `.venv`。

**Windows PowerShell**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[rag]"
$env:NANOBOT_RAG_OFFLINE = "1"
.\.venv\Scripts\python.exe -m nanobot.rag_api
```

如果找不到 `py`，先用 `python --version` 确认版本，再将第一行换成 `python -m venv .venv`。

<details>
<summary>macOS / Linux</summary>

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[rag]"
export NANOBOT_RAG_OFFLINE=1
.venv/bin/python -m nanobot.rag_api
```

</details>

<details>
<summary>pip 下载失败时，改用已安装的 uv</summary>

保留第一步创建的虚拟环境，将安装命令替换为下面对应的一行。安装成功后继续执行启动步骤。若提示文件校验失败，请检查网络或软件源，保留校验。

```powershell
uv pip install --python .venv\Scripts\python.exe -e ".[rag]"
```

macOS / Linux 使用 `uv pip install --python .venv/bin/python -e ".[rag]"`。

</details>

## 3. 登录并完成第一次检索

1. 首次启动时，在终端为 `admin` 设置 **10～128 个字符**的密码，输入两遍。输入时屏幕不会显示字符。
2. 等终端显示 `Uvicorn running`，保持窗口打开，访问 [本机登录页](http://127.0.0.1:8765/login)，使用 `admin` 和刚设置的密码登录。
3. 打开[知识库管理](http://127.0.0.1:8765/knowledge)，点击「检索调试」，选择「关键词 BM25」，输入 **差旅报销**，点击「检索」。
4. 看到“差旅报销期限为出差结束后七天。”即表示示例检索成功。示例文档位于管理员工作区，新部门需要单独添加自己的制度。

**停止与再次启动**　回到终端按 `Ctrl+C` 停止服务。下次从同一目录打开终端，只执行对应命令块的最后两行即可。忘记管理员密码时，先停止服务，再在启动命令末尾加上 `--set-admin` 执行一次，随后正常启动。

## 4. 可选 · 开启本地 AI 问答

安装并启动 [Ollama](https://ollama.com/download)，停止离线服务后，依次下载本地生成模型和向量模型。

```bash
ollama pull qwen3.5:2b
ollama pull bge-m3
ollama list
```

确认列表中有两个模型，然后在项目目录执行以下命令。

```powershell
$env:NANOBOT_RAG_OFFLINE = "0"
.\.venv\Scripts\python.exe -m nanobot.rag_api
```

macOS / Linux 使用 `NANOBOT_RAG_OFFLINE=0 .venv/bin/python -m nanobot.rag_api`。

进入 [Agent 问答](http://127.0.0.1:8765/chat)，试问“差旅报销期限是几天？”，核对回答下方的引用和执行链路。首次加载模型需要等待。内存不足时可能只展示检索结果。可打开 [健康检查](http://127.0.0.1:8765/health) 查看 `offline` 状态。

## 常见问题

| 现象 | 处理方法 |
|---|---|
| 安装时找不到项目 | 确认已解压，并在包含 `pyproject.toml` 的目录执行安装命令。 |
| 浏览器无法连接 | 确认密码初始化完成、终端仍在运行，并使用本机地址 `http://127.0.0.1:8765/login`。 |
| 普通员工无法登录 | 注册后由管理员在[账号管理](http://127.0.0.1:8765/admin)审核，并分配部门与角色。 |
| 只想演示知识库管理 | 使用离线模式即可。请假和报销仍需人工审批。 |

## 一名员工怎样查到本部门的制度？

员工登录后，FastAPI 根据会话确定部门和工具权限。AgentRunner 协调模型与 MCP 工具，从该部门的文档中检索证据，返回原文和出处。请假与报销走人工审批，模型不能替代审批人。

- 检索支持 BM25、BGE-M3、加权 RRF、按需重排及可选 PostgreSQL / pgvector。
- 管理中台支持员工注册审核、部门权限、文档版本、知识反馈和审批记录。
- 运行时提供排队限流、低内存降级、请求追踪和分阶段耗时统计。

## 可复现评测

安装 Ollama 和 Qwen 后可在项目根目录运行以下 Windows 命令。评测题库独立生成，不会添加到员工知识库。

~~~powershell
.\.venv\Scripts\python.exe -m scripts.eval_bank
.\.venv\Scripts\python.exe -m scripts.eval_agent --model qwen3.5:2b --bank
~~~

本地 Qwen3.5:2B 与 BM25 在 52 道合成题中通过 50 道。两道失败涉及算术误选工具和缺少依据时错误引用。混合检索、跨部门隔离另行验收。结果仅代表实验环境。

[运行接口](docs/local-api.zh.md) · [架构与验收](docs/release-22.zh.md) · [模型调度实验](docs/scheduling-21.zh.md) · [性能追踪](docs/observability.zh.md) · [评测记录](docs/eval-22.json)

## 上游项目与许可

基于 [HKUDS/nanobot](https://github.com/HKUDS/nanobot/tree/d7812966eca8db37398872df2a802641dcd0879b) 二次开发，保留上游 [MIT 许可](LICENSE)、[第三方声明](THIRD_PARTY_NOTICES.md) 与[上游说明](README.upstream.md)。初始提交为上游源码快照，省略 GitHub 自动化配置。后续按功能组织项目改动。
