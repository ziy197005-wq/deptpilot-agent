"""Assemble a source-only Linux release. Never archive the local workspace or .env files."""
import ast
import io
import json
import re
import tarfile
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class RuntimeImports(ast.NodeTransformer):
    """Skip annotations guarded by TYPE_CHECKING, but retain runtime else branches."""

    def visit_If(self, node):
        if ast.unparse(node.test) in {"TYPE_CHECKING", "typing.TYPE_CHECKING"}:
            return node.orelse
        return self.generic_visit(node)


def runtime_sources():
    """Follow local imports, including package initializers and conditional imports."""
    modules = {}
    for path in (ROOT / "nanobot").rglob("*.py"):
        name = ".".join(path.relative_to(ROOT).with_suffix("").parts)
        modules[name.removesuffix(".__init__")] = path

    # HTTP entry, separate MCP process and the build hook. Add dynamic imports here.
    pending = ["nanobot.rag_api", "nanobot.rag_tools", "nanobot.build_info",
               "nanobot.providers.openai_compat_provider", "nanobot.agent.tools.mcp"]
    seen = set()
    while pending:
        name = pending.pop()
        if name in seen or name not in modules:
            continue
        seen.add(name)
        path = modules[name]
        yield path
        pending.append(name.rpartition(".")[0])
        parent = ".".join(path.parent.relative_to(ROOT).parts)
        tree = RuntimeImports().visit(ast.parse(path.read_bytes(), filename=str(path)))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                pending.extend(item.name for item in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = resolve_name("." * node.level + (node.module or ""), parent)
                pending.append(base)
                pending.extend(f"{base}.{item.name}" for item in node.names)


def package(output):
    files = [
        "pyproject.toml", "hatch_build.py", "LICENSE", "THIRD_PARTY_NOTICES.md", "README.md",
        "docs/README.md", "nanobot/assets/cl100k_base.tiktoken.gz", "nanobot/rag_session.js",
        "configs/local-rag.json", "configs/agent-runtime.json", "scripts/accept_knowledge.py",
        "scripts/vm_data.py", "scripts/vm_models.py", "deploy/vm.sh", "deploy/pg-lab.sh", "deploy/nanobot-rag.service",
        "scripts/eval_agent.py", "scripts/eval_bank.py",
        "scripts/package_vm.py", "scripts/archive_rag.py", "tests/agent/test_rag_reliability.py",
        "tests/agent/test_rag_vm.py", "tests/tools/test_knowledge_postgres.py",
    ]
    config = json.loads((ROOT / "configs/local-rag.json").read_bytes())
    if set(config.get("providers", {})) != {"ollama"} or set(config["providers"]["ollama"]) != {"apiBase"}:
        raise ValueError("部署包仅允许含 apiBase 的 Ollama 配置")
    paths = [ROOT / name for name in files]
    paths.extend((ROOT / "nanobot").glob("rag_*.html"))
    paths.extend(runtime_sources())
    output.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(output, "w:gz") as archive:
        for path in sorted(paths):
            if path.is_symlink() or path.resolve() != path or not path.is_file():
                raise ValueError(path)
            data = path.read_bytes()
            if path.name == "pyproject.toml":
                # The VM runs python -m nanobot.rag_api and does not ship the upstream CLI.
                data = re.sub(rb"(?ms)^\[project\.scripts\].*?(?=^\[)", b"", data)
            if path.suffix in {".sh", ".service"}:
                data = data.replace(b"\r\n", b"\n")
            entry = tarfile.TarInfo("nanobot/" + path.relative_to(ROOT).as_posix())
            entry.mode = 0o755 if path.suffix == ".sh" else 0o644
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))


if __name__ == "__main__":
    target = ROOT / "dist/nanobot-vm.tar.gz"
    package(target)
    print(target)
