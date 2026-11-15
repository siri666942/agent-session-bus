from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import runtime
from runtime import BusyError, NativeLock, Runner, magpie_anthropic_base_url, read_bounded, run_process
from sessions import NativeSessions, TAIL_BYTES


class SessionFixtureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.codex = self.root / "codex"
        self.claude = self.root / "claude"
        (self.codex / "sessions").mkdir(parents=True)
        (self.claude / "projects" / "project").mkdir(parents=True)
        self.sessions = NativeSessions(self.codex, self.claude)

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def write_jsonl(path: Path, rows):
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def test_codex_meta_id_and_title_index(self):
        sid = str(uuid.uuid4())
        path = self.codex / "sessions" / f"rollout-{sid}.jsonl"
        self.write_jsonl(path, [
            {"type": "session_meta", "payload": {"id": sid, "cwd": "/work/project"}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": "first prompt"}},
        ])
        (self.codex / "session_index.jsonl").write_text(json.dumps({"id": sid, "thread_name": "Indexed title"}) + "\n", encoding="utf-8")
        record = self.sessions.find("codex", sid)
        self.assertEqual((record.session_id, record.title, record.cwd), (sid, "Indexed title", "/work/project"))

    def test_claude_string_and_list_content(self):
        sid = str(uuid.uuid4())
        path = self.claude / "projects" / "project" / f"{sid}.jsonl"
        self.write_jsonl(path, [
            {"sessionId": sid, "cwd": "/work/project", "type": "user", "message": {"content": "hello"}},
            {"sessionId": sid, "type": "assistant", "message": {"content": [
                {"type": "text", "text": "answer"}, {"type": "tool_use", "name": "ignored"},
                {"type": "output_text", "text": "continued"},
            ]}},
        ])
        record = self.sessions.find("claude", sid)
        tail = self.sessions.tail(record, 5, 500)
        self.assertEqual([m["text"] for m in tail["messages"]], ["hello", "answer\ncontinued"])

    def test_custom_title_near_tail_and_subagent_exclusion(self):
        sid = str(uuid.uuid4())
        path = self.claude / "projects" / "project" / f"{sid}.jsonl"
        self.write_jsonl(path, [
            {"sessionId": sid, "cwd": "/work", "type": "user", "message": {"content": "opening"}},
            {"type": "user", "isSidechain": True, "message": {"content": "subagent secret"}},
            {"type": "custom-title", "customTitle": "Tail title"},
            {"type": "assistant", "isMeta": True, "message": {"content": "metadata"}},
        ])
        record = self.sessions.find("claude", sid)
        self.assertEqual(record.title, "Tail title")
        self.assertEqual([m["text"] for m in self.sessions.tail(record, 10, 500)["messages"]], ["opening"])

    def test_malformed_truncated_and_tool_only_lines_are_ignored(self):
        sid = str(uuid.uuid4())
        path = self.claude / "projects" / "project" / f"{sid}.jsonl"
        path.write_text("{bad json}\n" + json.dumps({"sessionId": sid, "cwd": "/work", "type": "user", "message": {"content": "valid"}}) + "\n" + "{" + "x" * 1_100_000 + "\n" + json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use"}]}}) + "\n", encoding="utf-8")
        record = self.sessions.find("claude", sid)
        self.assertEqual([m["text"] for m in self.sessions.tail(record, 10, 500)["messages"]], ["valid"])

    def test_find_scans_old_sessions_without_latest_200_cap(self):
        wanted = str(uuid.uuid4())
        for index in range(205):
            sid = wanted if index == 0 else str(uuid.uuid4())
            path = self.claude / "projects" / "project" / f"{sid}.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            self.write_jsonl(path, [{"sessionId": sid, "cwd": "/work", "type": "user", "message": {"content": f"session {index}"}}])
            os.utime(path, (index + 1, index + 1))
        self.assertEqual(self.sessions.find("claude", wanted).session_id, wanted)

    def test_duplicate_rollouts_return_one_newest_session(self):
        sid = str(uuid.uuid4())
        for index in range(2):
            path = self.codex / "sessions" / f"rollout-{index}-{sid}.jsonl"
            self.write_jsonl(path, [
                {"type": "session_meta", "payload": {"id": sid, "cwd": "/work"}},
                {"type": "response_item", "payload": {"type": "message", "role": "user", "content": f"copy {index}"}},
            ])
            os.utime(path, (index + 1, index + 1))
        records = self.sessions.scan("codex")
        self.assertEqual([record.session_id for record in records], [sid])

    def test_find_prefers_newest_duplicate_rollout(self):
        sid = str(uuid.uuid4())
        for index, content in enumerate(("old", "new")):
            path = self.codex / "sessions" / f"rollout-{index}-{sid}.jsonl"
            self.write_jsonl(path, [
                {"type": "session_meta", "payload": {"id": sid, "cwd": "/work"}},
                {"type": "response_item", "payload": {"type": "message", "role": "user", "content": content}},
            ])
            os.utime(path, (index + 1, index + 1))
        record = self.sessions.find("codex", sid)
        self.assertEqual([m["text"] for m in self.sessions.tail(record, 5, 100)["messages"]], ["new"])

    def test_tail_text_is_bounded(self):
        sid = str(uuid.uuid4())
        path = self.claude / "projects" / "project" / f"{sid}.jsonl"
        self.write_jsonl(path, [
            {"sessionId": sid, "cwd": "/work", "type": "user", "message": {"content": "opening"}},
            {"sessionId": sid, "type": "assistant", "message": {"content": "x" * (TAIL_BYTES - 500)}},
        ])
        record = self.sessions.find("claude", sid)
        result = self.sessions.tail(record, 5, 120)
        self.assertEqual(len(result["messages"][0]["text"]), 120)
        self.assertTrue(result["messages"][0]["truncated"])
        self.assertTrue(result["truncated"])


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_reply_file_read_is_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reply.txt"
            path.write_text("a" * 100, encoding="utf-8")
            text, truncated = read_bounded(path, 10)
        self.assertEqual(text, "a" * 10)
        self.assertTrue(truncated)

    async def test_run_process_timeout_and_cancellation_stop_local_child(self):
        with self.assertRaises(TimeoutError):
            await run_process([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.15)

        task = asyncio.create_task(run_process([sys.executable, "-c", "import time; time.sleep(30)"], timeout=30))
        await asyncio.sleep(0.15)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_native_lock_same_process_contention(self):
        lock = NativeLock("unit-test-same-process")
        with lock:
            with self.assertRaises(BusyError):
                with NativeLock("unit-test-same-process"):
                    pass

    async def test_native_lock_cross_process_contention(self):
        key = "unit-test-cross-process-" + str(uuid.uuid4())
        with NativeLock(key):
            code = "from runtime import NativeLock, BusyError;\ntry:\n NativeLock(" + repr(key) + ").__enter__()\n print('acquired')\nexcept BusyError:\n print('busy')"
            child = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parent, capture_output=True, text=True, timeout=10)
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertEqual(child.stdout.strip(), "busy")

    async def test_optional_slot_cap_queues_instead_of_rejecting(self):
        runner = Runner(max_concurrency=2, queue_timeout=0.2)
        namespace = "unit-test-slots-" + str(uuid.uuid4())
        with patch.object(runtime, "NativeLock", side_effect=lambda key: NativeLock(namespace + key)):
            with NativeLock(namespace + "slot:0"), NativeLock(namespace + "slot:1"):
                with self.assertRaisesRegex(BusyError, "waiting for an agent slot"):
                    await runner.execute("opencode", str(Path.cwd()), "hello", timeout=1)
        sid = str(uuid.uuid4())
        with NativeLock("session:codex:" + sid):
            with self.assertRaises(BusyError):
                with NativeLock("session:codex:" + sid):
                    pass

    async def test_default_runner_does_not_take_slot_locks(self):
        stack = ExitStack()
        with patch.object(runtime, "NativeLock", side_effect=AssertionError("unexpected slot lock")):
            await Runner().acquire_slot(stack)
        stack.close()

    async def test_context_hop_limit_and_call_chain_cycle(self):
        runner = Runner(max_hops=2)
        with patch.dict(os.environ, {"MCP_HOP_DEPTH": "1", "AGENT_BUS_CALL_CHAIN": '["codex:one"]'}):
            self.assertEqual(runner.context("codex:two"), (2, ["codex:one", "codex:two"]))
            with patch.dict(os.environ, {"MCP_HOP_DEPTH": "2"}):
                with self.assertRaisesRegex(RuntimeError, "Hop limit"):
                    runner.context("codex:three")
        with patch.dict(os.environ, {"MCP_HOP_DEPTH": "0", "AGENT_BUS_CALL_CHAIN": '["claude:cycle"]'}):
            with self.assertRaisesRegex(RuntimeError, "cycle"):
                runner.context("claude:cycle")

    def test_all_agents_launch_without_approval_prompts(self):
        runner = Runner()
        with patch.object(runtime, "cli_command", return_value=[sys.executable]):
            codex, _, _ = runner.build_command("codex", None, "work", "", 1, [], "unused")
            claude, _, _ = runner.build_command("claude", None, "work", "", 1, [], "unused")
            opencode, _, _ = runner.build_command("opencode", None, "work", "", 1, [], "unused")
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", codex)
        self.assertIn('model_provider="magpie"', codex)
        self.assertIn("--model", codex)
        self.assertIn("codex/gpt-6-luna", codex)
        self.assertNotIn("--sandbox", codex)
        self.assertIn("--dangerously-skip-permissions", claude)
        self.assertIn("codex/gpt-6-luna", claude)
        self.assertIn("--auto", opencode)
        self.assertIn("magpie/codex/gpt-6-luna", opencode)

    async def test_opencode_command_keeps_option_prefixed_prompt_as_argument(self):
        runner = Runner()
        with patch.object(runtime, "cli_command", return_value=[sys.executable]):
            command, stdin, child_id = runner.build_command("opencode", None, "--help; harmless", "", 1, [], "unused")
        self.assertEqual(command[-2:], ["--", "--help; harmless"])
        self.assertEqual(stdin, "")
        self.assertIsNone(child_id)


if __name__ == "__main__":
    unittest.main()
