"""Open the dedicated lab tunnel and send only available host GiB to its memory guard."""
import argparse
import socketserver
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path

from nanobot.agent.tools._local_memory import available_gib


class MemoryProbe(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.sendall(f"{available_gib() or 0:.4f}\n".encode("ascii"))


@contextmanager
def memory_probe():
    with socketserver.TCPServer(("127.0.0.1", 0), MemoryProbe) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server.server_address[1]
        finally:
            server.shutdown()
            worker.join()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["model", "check-model"])
    parser.add_argument("guest")
    parser.add_argument("known_hosts", type=Path)
    args = parser.parse_args()
    free = available_gib() or 0
    print(f"Windows 可用内存 {free:.2f} GiB", flush=True)
    if args.mode == "model" and free < 4:
        raise SystemExit("可用内存不足 4 GiB，请改用离线模式。")
    command = ["ssh.exe", "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
               "-o", f"UserKnownHostsFile={args.known_hosts}", "-o", "ExitOnForwardFailure=yes",
               "-o", "ServerAliveInterval=30", "-i", str(Path.home() / ".ssh/nanobot_vm_ed25519"),
               "-R", "127.0.0.1:11434:127.0.0.1:11434"]
    if args.mode == "model":
        command.extend(["-t", "-L", "127.0.0.1:8765:127.0.0.1:8765"])
    with memory_probe() as port:
        command.extend(["-R", f"127.0.0.1:11435:127.0.0.1:{port}", f"ubuntu@{args.guest}",
                        f"cd ~/nanobot && NANOBOT_RAG_HOST_GUARD=1 bash deploy/vm.sh {args.mode}"])
        return subprocess.call(command)


if __name__ == "__main__":
    raise SystemExit(main())
