"""Start the project-local pgvector service without putting credentials in Git."""
import secrets
import subprocess
from pathlib import Path


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    env = root / ".env.rag"
    if not env.exists():
        with env.open("x", encoding="ascii") as f:
            f.write(f"NANOBOT_RAG_PASSWORD={secrets.token_hex(32)}\n")
        env.chmod(0o600)
    subprocess.run(["docker", "compose", "--env-file", ".env.rag", "-f", "compose.rag.yml",
                    "up", "-d", "--wait"], cwd=root, check=True)
