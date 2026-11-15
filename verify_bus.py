from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent


def unpack(result) -> dict:
    if result.isError:
        raise RuntimeError(str(result.content))
    if result.structuredContent is not None:
        return result.structuredContent
    return json.loads(result.content[0].text)


async def verify(live: list[str]):
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "agent_bus.py")], env=dict(os.environ))
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=130)) as client:
            await client.initialize()
            tools = await client.list_tools()
            assert {tool.name for tool in tools.tools} == {"list_sessions", "spawn_session", "send_to_session", "read_session_tail"}
            print("PASS: MCP initialize and four tool schemas", flush=True)
            for agent in ("codex", "claude", "opencode"):
                result = unpack(await client.call_tool("list_sessions", {"agent": agent, "limit": 2}))
                print(json.dumps({"check": "native_index", "agent": agent, "ok": result["ok"], "count": len(result["sessions"]), "warnings": result["warnings"]}, ensure_ascii=False), flush=True)
                if result["sessions"]:
                    sid = result["sessions"][0]["session_id"]
                    tail = unpack(await client.call_tool("read_session_tail", {"agent": agent, "session_id": sid, "last_n": 2, "max_chars": 300}))
                    assert tail["ok"], tail
                    assert sum(len(item["text"]) for item in tail["messages"]) <= 300
                    print(f"PASS: {agent} bounded native tail", flush=True)
            invalid = unpack(await client.call_tool("read_session_tail", {"agent": "codex", "session_id": "../../invalid"}))
            assert not invalid["ok"]
            print("PASS: invalid ID rejected", flush=True)
            failures = []
            for agent in live:
                marker = "BUS_" + uuid4().hex[:12]
                created = unpack(await client.call_tool("spawn_session", {
                    "agent": agent, "cwd": str(ROOT), "timeout": 90,
                    "prompt": f"Remember this session marker: {marker}. Reply exactly ACK. Do not use any tools or delegate.",
                }))
                if not created["ok"]:
                    failures.append({"agent": agent, "step": "spawn", "result": created})
                    print(json.dumps(failures[-1], ensure_ascii=False), flush=True)
                    continue
                sid = created["session_id"]
                resumed = unpack(await client.call_tool("send_to_session", {
                    "agent": agent, "session_id": sid, "timeout": 90,
                    "prompt": "What is the session marker I asked you to remember? Reply only with that marker. Do not use any tools or delegate.",
                }))
                if not resumed["ok"] or marker not in resumed["reply"]:
                    failures.append({"agent": agent, "step": "resume", "result": resumed})
                    print(json.dumps(failures[-1], ensure_ascii=False), flush=True)
                    continue
                tail = unpack(await client.call_tool("read_session_tail", {"agent": agent, "session_id": sid}))
                assert tail["ok"] and any(marker in message["text"] for message in tail["messages"]), tail
                print(json.dumps({"check": "live_spawn_resume_native_tail", "agent": agent, "ok": True, "session_id": sid}, ensure_ascii=False), flush=True)
            if failures:
                raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Verify MCP and native read paths. --live additionally makes two real model calls per selected agent and persists a tiny native session.")
    parser.add_argument("--live", choices=("codex", "claude", "opencode"), nargs="*", default=[])
    asyncio.run(verify(parser.parse_args().live))
