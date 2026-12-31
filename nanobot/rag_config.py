"""Shared RAG defaults. Only interactive entry points may load the local .env file."""
from pathlib import Path

from nanobot.agent.tools.context import ToolContext
from nanobot.config.schema import Config

ROOT = Path(__file__).resolve().parents[1]


def load_config() -> Config:
    return Config.model_validate_json((ROOT / "configs/local-rag.json").read_bytes())


def tool_context(config: Config) -> ToolContext:
    return ToolContext(config=config.tools, workspace=str(ROOT / config.agents.defaults.workspace))
