"""Exercise the real tool registry without a model, keys, or user configuration."""

import asyncio
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from nanobot.agent.tools.context import ToolContext
from nanobot.agent.tools.knowledge import KnowledgeSearchTool
from nanobot.agent.tools.loader import ToolLoader
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.config.schema import ToolsConfig


async def main():
    with TemporaryDirectory() as workspace:
        docs = Path(workspace) / "knowledge"
        docs.mkdir()
        (docs / "policy.md").write_text(
            "# 示例公司制度\n差旅报销期限为出差结束后七天。\n年假申请需提前三天提交。",
            encoding="utf-8",
        )
        config = ToolsConfig()
        config.file.knowledge_search = True
        registry = ToolRegistry()
        ctx = ToolContext(config=config, workspace=workspace)
        ToolLoader(test_classes=[KnowledgeSearchTool]).load(ctx, registry)
        query = " ".join(sys.argv[1:]) or "差旅报销期限"
        result = await registry.execute("knowledge_search", {"query": query})
        if getattr(result, "is_error", False):
            raise RuntimeError(result)
        print(result)


if __name__ == "__main__":
    asyncio.run(main())
