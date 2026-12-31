"""Windows double-click entry for the existing Nanobot-Lab guest."""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from contextlib import ExitStack
from pathlib import Path
from urllib.request import build_opener, ProxyHandler

from scripts.vm_models import available_gib, memory_probe

WEB = "http://127.0.0.1:8765"
TAGS = "http://127.0.0.1:11434/api/tags"
HTTP = build_opener(ProxyHandler({}))


def probe(url):
    try:
        with HTTP.open(url, timeout=1) as response:
            data = json.loads(response.read(262144))
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def ready():
    data = probe(WEB + "/health")
    return data.get("status") == "running" and "offline" in data and "busy" in data


def show():
    print("知识库已就绪，登录地址", WEB + "/login")
    webbrowser.open(WEB + "/login")


def preflight():
    if ready():
        show()
        return 2
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", 8765)) == 0:
            raise SystemExit("8765 端口正被使用，请检查已打开的服务窗口。")
    free = available_gib() or 0
    print(f"当前可用内存 {free:.1f} GiB，正在准备虚拟机…")
    if free < 3:
        raise SystemExit("可用内存不足 3 GiB，请释放内存后重试。")
    return 0


def stop(process):
    if process.poll() is None:
        process.terminate()
        process.wait(timeout=8)


def models(stack):
    free = available_gib() or 0
    if free < 4:
        print(f"启动虚拟机后可用内存 {free:.1f} GiB，低于 4 GiB。")
        return False
    tags = probe(TAGS)
    if not tags:
        exe = shutil.which("ollama.exe")
        if not exe:
            print("未找到 Ollama。")
            return False
        print("正在启动本机 Ollama…")
        proc = subprocess.Popen([exe, "serve"], creationflags=subprocess.CREATE_NO_WINDOW,
                                env=dict(os.environ, OLLAMA_MAX_LOADED_MODELS="1",
                                         OLLAMA_NUM_PARALLEL="1", OLLAMA_HOST="127.0.0.1:11434"))
        stack.callback(stop, proc)
        for _ in range(30):
            tags = probe(TAGS)
            if tags or proc.poll() is not None:
                break
            time.sleep(.5)
    cfg = json.loads(Path("configs/local-rag.json").read_bytes())
    file = cfg["tools"]["file"]
    preset = cfg["agents"]["defaults"]["modelPreset"]
    required = {cfg["modelPresets"][preset]["model"], file["knowledgeEmbedding"],
                file["knowledgeReranker"]} - {""}
    missing = required - {m["name"] for m in tags.get("models", [])}
    if missing:
        print("本机模型未就绪，未自动下载", ", ".join(sorted(missing)))
        return False
    return (available_gib() or 0) >= 4


def run(mode, guest, hosts):
    ssh = ["ssh.exe", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
           "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={hosts}",
           "-o", "ConnectTimeout=8", "-o", "ExitOnForwardFailure=yes",
           "-o", "ServerAliveInterval=30", "-i", os.environ["KEY"]]
    target = f"ubuntu@{guest}"
    status = subprocess.call([*ssh, target, "systemctl --user is-active --quiet nanobot-rag"])
    if status not in (0, 3):
        raise SystemExit("无法确认虚拟机服务状态，请检查 SSH 连接。")
    with ExitStack() as stack:
        # Early health probes can reach the SSH tunnel before Uvicorn binds.
        args = [*ssh, "-q", "-L", "127.0.0.1:8765:127.0.0.1:8765"]
        if status == 0:
            print("复用虚拟机中已启动的服务。")
            args.extend(["-N", target])
        else:
            command = "cd ~/nanobot && "
            if models(stack):
                print("启动本地模型模式，首次问答需要加载模型。")
                port = stack.enter_context(memory_probe())
                args.extend(["-R", "127.0.0.1:11434:127.0.0.1:11434",
                             "-R", f"127.0.0.1:11435:127.0.0.1:{port}"])
                command += "NANOBOT_RAG_HOST_GUARD=1 exec bash deploy/vm.sh model"
            else:
                print("启动离线模式，可用关键词检索、知识库管理和审批。")
                command += ('export NANOBOT_RAG_DATA="$HOME/nanobot-data" NANOBOT_RAG_OFFLINE=1 '
                            '&& exec .venv/bin/python -m nanobot.rag_api')
            args.extend(["-tt", target, command])
        print("正在等待知识库服务就绪…")
        tunnel = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        stack.callback(stop, tunnel)
        for _ in range(90):
            if tunnel.poll() is not None:
                raise SystemExit("连接提前结束，请检查虚拟机服务或端口冲突。")
            if ready():
                break
            time.sleep(.5)
        else:
            raise SystemExit("等待知识库启动超时，请检查虚拟机和网络。")
        if mode == "smoke":
            print("健康检查", probe(WEB + "/health"))
            with HTTP.open(WEB + "/login", timeout=5) as response:
                print("登录页面", response.status)
            return
        show()
        action = "关闭本次启动的虚拟机" if os.getenv("LAB_STARTED") == "1" else "保留原有虚拟机"
        input(f"请保留此窗口。使用结束后按回车退出，{action}。")


if __name__ == "__main__":
    try:
        if sys.argv[1] == "preflight":
            sys.exit(preflight())
        run(*sys.argv[1:])
    except (KeyboardInterrupt, EOFError):
        print("正在退出…")
