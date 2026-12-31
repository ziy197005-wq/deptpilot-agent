"""Isolated single-model app shared by policy and workflow checks."""
from contextlib import contextmanager
from tempfile import TemporaryDirectory

from nanobot.rag_api import AgentSettings, create_app
from nanobot.rag_config import load_config


@contextmanager
def policy_lab(*, offline=False, **settings):
    cfg = load_config()
    preset = cfg.model_presets[cfg.agents.defaults.model_preset]
    if not offline and (preset.provider != "ollama" or
                        cfg.providers.ollama.api_base != "http://127.0.0.1:11434/v1"):
        raise ValueError("验收仅允许使用本机 Ollama")
    cfg.tools.file.knowledge_embedding = cfg.tools.file.knowledge_reranker = ""
    cfg.tools.file.knowledge_memory_guard = True
    with TemporaryDirectory() as root:
        cfg.agents.defaults.workspace = root
        options = AgentSettings(tool_transport="direct", max_query_rewrites=0, **settings)
        yield create_app(cfg, options, offline=offline), preset.model
