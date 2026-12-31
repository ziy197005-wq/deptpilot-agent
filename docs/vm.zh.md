# VMware 本地部署与演示

本机已创建独立的 Nanobot-Lab。原有 node1 不参与运行。默认 2 vCPU、2 GiB 内存、24 GiB 动态磁盘、NAT，Ubuntu 24.04，Python 3.12，PostgreSQL 16 与 pgvector 使用虚拟机原生服务。镜像来自 [Ubuntu Noble 官方云镜像目录](https://cloud-images.ubuntu.com/noble/current/)，本次 OVA SHA256 为 `8245a6c648307366cec85a0df8bbdf68bb47c086e2996bd4aa3ce6ca8b8e49a3`。

## 日常使用

双击 `C:\Projects\deptpilot-agent\启动知识库.cmd`，等待浏览器打开登录页。沿用虚拟机账号和原有资料。启动时可用内存低于 3 GiB 会暂停。开机后可用内存不足 4 GiB 或本机缺少模型时，自动使用离线检索。已运行的虚拟机离线服务会被复用。启动器不安装模型，也不需要 Docker 或 FinalShell。

保留启动窗口，使用结束后回到该窗口按回车。启动器只退出本次拉起的 Ollama 和虚拟机。直接关闭窗口可能留下后台进程，双击 `C:\Projects\deptpilot-agent\关闭知识库.cmd` 可手动关闭专用虚拟机。若原本已有服务占用 8765，启动器检测到健康的 Nanobot 会直接打开对应登录页。

## 首次初始化与手动启动

1. 关闭占用 Windows 8765 端口的旧版本服务，保持 Docker Desktop 关闭。双击 `C:\Projects\deptpilot-agent\nanobot-vm\Start-Nanobot.cmd`，等待系统开机和 SSH 就绪。若 VMware 界面未显示这台机器，可以打开同目录的 `Nanobot-Lab.vmx`，保留原机身份。
2. 首次运行会要求为虚拟机的 `admin` 设置密码。输入两遍，10～128 个字符，不回显。虚拟机使用全新业务库，不会沿用 Windows 账号和资料。保留当前终端窗口，出现健康检查结果后在 Windows 打开 [登录页](http://127.0.0.1:8765/)。管理员访问 [/admin](http://127.0.0.1:8765/admin)，员工注册审核后进入 [/knowledge](http://127.0.0.1:8765/knowledge) 或 [/chat](http://127.0.0.1:8765/chat)。
3. 默认离线模式禁用生成、向量和重排。可导入一份 Markdown 制度，按关键词检索、切换账号并演示审批。`Start-Nanobot.cmd check` 运行独立的六步验收，临时数据不会出现在正式页面。
4. 使用结束双击同目录 `Stop-Nanobot.cmd` 正常关闭专用虚拟机。只关闭连接窗口不会关机。不要删除同目录的 VMX、VMDK、seed.iso 或 known_hosts，也不要分享虚拟磁盘与私钥。

## 使用 Windows 本地模型

先正常结束离线服务和连接。可以直接运行关机脚本，等关机完成后再启动模型模式。在 Windows 启动 Ollama，确认有 qwen3.5:2b 和 bge-m3:latest。保持 Docker Desktop 关闭。

```powershell
Set-Location C:\Projects\deptpilot-agent\nanobot-vm
.\Start-Nanobot.cmd model
```

模型模式使用前台进程。启动前请停止离线服务并关闭占用 8765 的 SSH 连接。保持窗口打开，结束时按 Ctrl+C。启动器依赖同一工作区下的 nanobot 仓库和 Windows Python 虚拟环境。

| 端口 | 方向与用途 |
|---|---|
| 8765 | Windows 浏览器访问 Ubuntu 服务 |
| 11434 | Ubuntu 通过 SSH 反向转发调用 Windows 上的 Ollama |
| 11435 | Ubuntu 通过 SSH 仅获取 Windows 当前可用内存 GiB 数值，Windows 端口随机分配 |
| 55432 | Ubuntu 内部的 PostgreSQL 与 pgvector，无需转发 |

仅在可信的专用虚拟机使用模型隧道。网页模型模式启动时要求主机至少有 4 GiB 可用内存。运行期间在生成与向量调用前检查可用内存，生成需要 3.5 GiB，向量需要 3 GiB。模型切换时最多等待 8 秒让前一个模型释放资源，等待过程只复查内存，不重复调用模型。隧道数据缺失或异常时暂停推理。入口内存不足时只检索原文，执行中途内存不足时可能暂停核实。这些检查不能保证单次推理中途的内存始终充足。

### 跨机独立验收

保持 Ollama 开启，结束其他模型隧道，在 Windows PowerShell 中执行以下命令。

```powershell
Set-Location C:\Projects\deptpilot-agent\nanobot-vm
.\Start-Nanobot.cmd check-model
```

验收无需网页密码，也不绑定 8765。它在虚拟机中使用临时工作区和随机员工密码，走进程内 FastAPI、真实 MCP、pgvector、BGE-M3 和 Qwen3.5:2B。两个部门各一份文档，关闭重排。测试前确认两个临时索引范围为空，结束时只清理这两个范围。进入业务流程后仍执行内存保护，跳过与降级均不能计入完整通过。

- 6 步业务检查涵盖注册、文档保存、权限隔离、删除和审计。
- 12 项联合检查由 4 次非空混合检索、5 次 pgvector 计数核对和 3 道模型问答组成。模型题要求真实检索且复用正确部门的向量，并检查原文引用或拒答。
- 新增、复用、移除依次期望为研发新增 1、财务新增 1、研发复用 1、研发删除后移除 1、财务继续复用 1。该结果不能代表大规模问答准确率或并发能力。

## FinalShell 和服务维护

请通过虚拟机控制台核对 SSH 主机指纹，并使用自己的网络地址与密钥。

Linux 端服务只监听 127.0.0.1:8765，数据库只监听本机 55432。通过启动脚本访问，直接访问虚拟机 IP 的 8765 端口不会打开网页。以下命令在虚拟机 shell 中按需执行。

```bash
cd ~/nanobot
bash deploy/vm.sh health
bash deploy/vm.sh check
pg_lsclusters
journalctl --user -u nanobot-rag.service -n 30 --no-pager
```

重置网页管理员密码需先停止应用，再运行 `bash deploy/vm.sh admin`。重新启动离线服务用 `bash deploy/vm.sh start`。模型模式需在对应窗口 Ctrl+C 停止。

## 停服备份与恢复

```bash
cd ~/nanobot
bash deploy/vm.sh stop
bash deploy/vm.sh backup
bash deploy/vm.sh start
```

备份是 `~/nanobot-backups/` 下的独立目录。包含默认部门和其他部门的知识文档、账号、审批、审计、个人会话和备注。备份副本会清除登录并撤销待处理删除申请。不含 .env.rag、模型文件或可重建的 pgvector 缓存。备份有敏感数据，妥善保管。恢复只写入不存在的新目录，先保留原数据。

```bash
cd ~/nanobot
bash deploy/vm.sh stop
# 先把下行改为实际备份路径，并确认备份存在
backup="$HOME/nanobot-backups/替换为实际时间戳"
test -f "$backup/workspace/.rag-state/access.sqlite3" &&
  mv -T "$HOME/nanobot-data" "$HOME/nanobot-data-before-$(date +%s)" &&
  bash deploy/vm.sh restore "$backup" &&
  bash deploy/vm.sh start
```

恢复后重新登录，按部门检查文档，并在模型模式下同步向量。恢复失败时保留原目录备份，确认目标不存在后将旧目录改回 nanobot-data。

## 重新打包与迁移

精简包保留知识库管理网页、Agent、Provider 和 MCP，省去上游通用 CLI 与独立 WebUI。仅支持这里的 RAG 部署流程。通过 Python 导入关系选择源码，动态导入需检查 scripts/package_vm.py 中的 pending 列表。依赖安装方式保持不变。

升级时先解压到空目录并验证，直接覆盖旧目录会留下旧模块，可能掩盖漏打包的问题。验证通过后停服，保留原代码目录用于回滚，将新代码放到 `~/nanobot`，在该位置重新执行安装。不要覆盖 `~/nanobot-data`，也无需重新初始化管理员。

Windows 仓库运行 `.\.venv\Scripts\python.exe -m scripts.package_vm` 生成 `dist\nanobot-vm.tar.gz`。按白名单收录源码、配置、部署脚本与验证用例。配置文件应只含可分发设置。部署前备份，使用 FinalShell 上传至 ubuntu 主目录，停止服务后解压到主目录。代码位于 `~/nanobot`，业务数据位于 `~/nanobot-data`，分开管理。新装 Ubuntu 24.04 需先安装 python3-venv、curl，执行 `bash deploy/vm.sh install`。`bash deploy/pg-lab.sh` 仅供全新且没有 PostgreSQL 集群的专用 Ubuntu 实例初始化，已部署机器不用重跑。服务依赖 systemd 用户会话，虚拟机关闭后下次用启动脚本拉起。

虚拟机上的独立复测需安装 pytest 和 pytest-asyncio。发布包不含数据库密码。升级时在虚拟机内将原部署的 `.env.rag` 复制到新目录根部并设置权限 600，避免 pgvector 测试因缺少配置而中断。独立目录测试时从新目录直接执行 Python 命令，`deploy/vm.sh` 会自动切回 `~/nanobot`。

```bash
cd ~/nanobot
TEST_LOCAL_PGVECTOR=1 .venv/bin/python -m pytest -q tests/tools/test_knowledge_postgres.py tests/agent/test_rag_vm.py
```
