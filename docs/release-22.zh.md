# 企业知识库 Agent · 第二十二阶段结项

2026-12-23 冻结本地实验版。Ubuntu 部署包 SHA-256 为 `f6bef9561891fa469015a6b786d10ece60fa628dd836233a5f2fd76ba222ee69`。上游基线为 d781296，二次开发以源码快照为准。Windows 从工作区双击「启动知识库.cmd」，在启动窗口按回车退出。[启动和关闭](vm.zh.md)

## 题库与业务数据

本机和虚拟机的业务 SQLite 都已有记录。独立文件 `agent-eval.sqlite3`（使用 scripts.eval_bank 生成） 保存 52 道题和 15 条模拟制度。虚拟机位置为 `~/nanobot-data/evaluation/agent-eval.sqlite3`。两份库是同一份静态快照，没有双向同步。独立题库不在员工知识目录内，也未存入业务向量索引。管理中台不会把这些题目展示为员工制度。

- cases 表保存顺序、题号、问题、答案匹配规则、预期工具、依据行号、拒答标记和可选对话历史。policies 表按行号保存依据。标准答案是评测规则，不保证只有一种自然语言表述。
- 导入脚本读取原 8 题和新增 44 题，校验主键、问题唯一性、外键和正则表达式。临时库回读与源文件一致才发布。遇到相同内容可重复执行，遇到不同内容会停止，需另指定新文件。
- 评测程序只读打开指定库，仅把模拟制度写入独立临时工作区，给模型用户问题和可选历史。评分逻辑在回答后对照标准。评测脚本不加载正式 pgvector 密码。测试历史报告仍单独保存。
- 不要把未知来源的库用作评测输入。部署包和评测库分开分发，更新部署包不会覆盖数据库。虚拟机常规停服快照会包含该文件。

在 Windows 的 nanobot 目录执行。第一条只检查数据库，第二条需要本机 Ollama 和已安装的 Qwen，第三条可在新目录从源码重建题库。

```powershell
.\.venv\Scripts\python.exe -m scripts.eval_bank --check
.\.venv\Scripts\python.exe -m scripts.eval_agent --model qwen3.5:2b --bank
.\.venv\Scripts\python.exe -m scripts.eval_bank --path evaluation/rebuilt.sqlite3
```

在虚拟机中可用 `cd ~/nanobot && .venv/bin/python -m scripts.eval_bank --check --path ~/nanobot-data/evaluation/agent-eval.sqlite3` 核验。不带 --bank 的原始评测仍在 Windows 源码目录运行。虚拟机未打包 examples，调用评测时应显式提供库路径，且需要可用的 Ollama 隧道和主机内存保护。

## 一次问答应该怎样讲

1. [FastAPI](../nanobot/rag_api.py) 从会话恢复身份和部门，[并发控制](../nanobot/rag_capacity.py) 在排队后复核身份。模型不能指定其他部门的工作区。
2. [运行时](../nanobot/agent/rag_runtime.py) 准备上下文、受限工具和轮次预算，调用上游 [AgentRunner](../nanobot/agent/runner.py)。Runner 多轮调度，[Provider](../nanobot/providers/rag_chat.py) 负责模型请求和统一响应。制度核验路径能直接触发检索。
3. [工具适配层](../nanobot/rag_tools.py) 通过 MCP 或进程内注册表执行查询。[检索工具](../nanobot/agent/tools/knowledge.py) 组合词法与向量候选，按需重排。模型选择证据，程序拼接来源和行号，证据不足时有限次改写或拒答。
4. [业务审批](../nanobot/rag_work.py) 根据登录角色执行状态变更。请假和报销仍需人审批。审计编号可以关联[阶段耗时](../nanobot/rag_metrics.py)。
5. 独立的[题库脚本](../scripts/eval_bank.py)和[评分脚本](../scripts/eval_agent.py)让同一批测试可复现。对比相同问题的工具路线、证据与回答，再解释耗时变化。

上游提供 AgentRunner、Provider 基类、工具注册与 MCP 基础能力。项目二次开发覆盖部门权限、业务工具、知识管理、选证校验、调度、审批、审计、评测和部署。结项审查合并三套单模型测试环境，统一管理员鉴权和题库装载，保留上游框架及历史复测入口。新增数据库与验证代码，不宣称项目总行数下降。

## 最终验收

| 范围 | 实测 |
|---|---|
| Windows 相关回归 | 90 项通过，Chrome 员工流程补测 1 项通过 |
| 虚拟机 | 8 项专项通过，含真实 PostgreSQL 与 pgvector，业务流程 6/6，工作台 200，匿名监控 401 |
| 真实单模型 BM25 | 52 道题完成，综合 50/52，工具选择 51/52，标准行号命中及引用均 39/39，拒答 8/9 |
| 独立混合检索 | 真实 Qwen、BGE-M3、MCP 通过 7/7，临时内存向量索引。两部门隔离和业务流程通过 6/6 |
| 制度与审批 | 缓存命中、中止过期制度引用、恢复旧版、请假和报销两级审批通过 |
| 离线负载 | 五批每批五请求，共 25/25 有效，P95 为 124.4 ms |

[数据库评测记录](eval-22.json)与[上一版](eval-21.json)逐题核对，52 题回答与工具序列一致。P50 从 1012 到 1008 ms，P95 从 1695 到 4932 ms，总时长从 58.52 到 87.70 秒。此次虚拟机保持运行，内存与加载状态不同。没有足够对照将尾延迟变化归因于数据库。单题计时在读取整库后开始。重复问题的缓存结果不能代表首次生成。

错误仍为数学题误用检索、携宠问题引用无关登记规则。分数只适用于本次合成样本。限流为单进程，审计失败无自动补写，跨存储没有分布式事务。此版本用于个人学习和虚拟机面试演示，未验证长期生产负载。

## 备份

业务切换前快照 `~/nanobot-backups/20261223T040500Z`，旧版代码 `~/release-f6bef956/previous`，含独立题库的业务快照 `~/release-f6bef956/with-bank`。业务快照留在虚拟机。源码归档排除实际账号、业务数据、私钥、.env、虚拟机磁盘与 Windows 虚拟环境。恢复部署时需单独准备本机环境与 SSH 配置。
