"""Native chat models in nanobot's AgentRunner, with two read-only tools."""

import argparse
import asyncio
import json

from dotenv import load_dotenv

from nanobot.providers.rag_chat import AgentSettings, RagChat
from nanobot.agent.rag_memory import LocalMemory
from nanobot.agent.rag_runtime import ROOT, LocalProvider, run
from nanobot.rag_tools import business_tools
from nanobot.rag_config import load_config, tool_context
from nanobot.agent.tools._local_memory import room_for_model
from nanobot.agent.tools.knowledge import KnowledgeSearchTool
from nanobot.config.schema import Config as Config


async def main():
    parser = argparse.ArgumentParser(description="本地 Agent。指定 --session 后保存会话。")
    parser.add_argument("question", nargs="*")
    parser.add_argument("--session")
    parser.add_argument("--profile")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--remember", nargs=2, metavar=("名称", "内容"))
    action.add_argument("--forget", metavar="名称")
    action.add_argument("--list-tools", action="store_true")
    action.add_argument("--memories", action="store_true")
    action.add_argument("--recall", metavar="检索词")
    action.add_argument("--clear-session", action="store_true")
    args = parser.parse_args()
    load_dotenv(ROOT / ".env.rag", interpolate=False)
    config = load_config()
    settings = AgentSettings.load(ROOT)
    ctx = tool_context(config)
    preset = config.model_presets[config.agents.defaults.model_preset]
    question = " ".join(args.question) or "新员工领电脑该找哪个部门？该部门分机是多少？"
    if args.list_tools:
        async with business_tools(ctx, settings) as tools:
            print(settings.tool_transport, tools.tool_names)
        return
    memory = None
    if args.clear_session and not args.session:
        parser.error("--clear-session 需要指定 --session")
    if args.profile or args.session or args.remember or args.forget is not None or args.memories or args.recall:
        memory = LocalMemory(ROOT / config.agents.defaults.workspace, args.profile or "default", args.session)
        if args.recall:
            embed = None
            if config.tools.file.knowledge_embedding and KnowledgeSearchTool.enabled(ctx):
                embed = KnowledgeSearchTool.create(ctx)._embed
            notes, mode = await memory.recall(args.recall, settings, embed)
            print(mode, json.dumps(notes, ensure_ascii=False))
            return
        if args.memories:
            print(json.dumps(memory.notes(), ensure_ascii=False, indent=2))
            return
        if args.clear_session:
            print("会话已清除。" if memory.clear_session() else "会话不存在。")
            return
        try:
            if args.remember:
                memory.update(*args.remember)
                print("已保存本地记忆。")
                return
            if args.forget is not None:
                print("已移除记忆。" if memory.update(args.forget, None) else "记忆不存在。")
                return
        except ValueError as exc:
            parser.error(str(exc))
        if preset.provider != "ollama":
            parser.error("为避免发送个人历史，云端模式不启用本地记忆。")
    guard = config.tools.file.knowledge_memory_guard and preset.provider == "ollama"
    if guard and not room_for_model():
        if __package__:
            from scripts.local_rag import main as retrieve
        else:
            from local_rag import main as retrieve

        print("可用内存低于 3.5 GiB，暂停自主工具选择，仅检索资料。")
        if memory is not None:
            notes, _ = await memory.recall(question, settings)
            for note in notes:
                print("相关个人备注（非制度依据）", note)
        return await retrieve(question, retrieve_only=True)
    chat = RagChat(config, settings)
    provider = LocalProvider(chat, guard=guard)
    result = await run(question, config, provider, memory)
    if stats := provider.context_stats:
        print(f"历史估算 {stats['before']} → {stats['after']} tokens，记忆 {stats['notes']} 条"
              f"（{stats['mode']}），合计 {stats['used']}/{stats['budget']} tokens")
    if result.error:
        raise RuntimeError(result.error)
    for msg in result.messages:
        for call in msg.get("tool_calls") or []:
            fn = call["function"]
            print(fn["name"], fn["arguments"])
    print(result.final_content)


if __name__ == "__main__":
    asyncio.run(main())
