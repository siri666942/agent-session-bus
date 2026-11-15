from __future__ import annotations

import asyncio
import ctypes
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from sessions import validate_id

ROOT = Path(__file__).resolve().parent
HELD_LOCKS: set[str] = set()
OUTPUT_LIMIT = 16 * 1024 * 1024
MCP_MODEL = "codex/gpt-6-luna"


class BusyError(RuntimeError):
    pass


class NativeLock:
    def __init__(self, key: str):
        namespace = str(Path.home()) + ":agent-session-bus:"
        self.name = hashlib.sha256((namespace + key).encode()).hexdigest()
        self.handle = None

    def __enter__(self):
        if self.name in HELD_LOCKS:
            raise BusyError("Session or concurrency slot is busy")
        if os.name == "nt":
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
            kernel.CreateMutexW.restype = wintypes.HANDLE
            kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel.WaitForSingleObject.restype = wintypes.DWORD
            kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.CreateMutexW(None, False, "Local\\AgentBus_" + self.name)
            if not handle:
                raise ctypes.WinError(ctypes.get_last_error())
            status = kernel.WaitForSingleObject(handle, 0)
            if status not in (0, 0x80):
                kernel.CloseHandle(handle)
                if status == 0x102:
                    raise BusyError("Session or concurrency slot is busy")
                raise ctypes.WinError(ctypes.get_last_error())
            self.handle = (kernel, handle)
        else:
            import fcntl
            directory = Path(tempfile.gettempdir()) / f"agent-bus-{os.getuid()}"
            directory.mkdir(mode=0o700, exist_ok=True)
            handle = (directory / self.name).open("a+b")
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.close()
                raise BusyError("Session or concurrency slot is busy") from None
            self.handle = handle
        HELD_LOCKS.add(self.name)
        return self

    def __exit__(self, *_):
        if os.name == "nt":
            kernel, handle = self.handle
            kernel.ReleaseMutex(handle)
            kernel.CloseHandle(handle)
        else:
            self.handle.close()
        HELD_LOCKS.discard(self.name)


def magpie_anthropic_base_url() -> str:
    codex_home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    config = tomllib.loads((codex_home / "config.toml").read_text(encoding="utf-8"))
    base_url = config.get("model_providers", {}).get("magpie", {}).get("base_url")
    if not isinstance(base_url, str) or not base_url.startswith(("http://", "https://")):
        raise RuntimeError("Codex Magpie provider must define an HTTP base_url")
    return base_url.removesuffix("/v1").rstrip("/")


def cli_command(agent: str) -> list[str]:
    override = os.environ.get(f"AGENT_BUS_{agent.upper()}_BIN")
    executable = shutil.which(override or agent)
    if not executable:
        raise FileNotFoundError(f"{agent} CLI not found on PATH")
    path = Path(executable)
    if os.name != "nt" or path.suffix.lower() == ".exe":
        return [str(path)]
    if agent == "codex":
        entry = path.parent / "node_modules/@openai/codex/bin/codex.js"
        node = shutil.which("node")
        if entry.is_file() and node:
            return [node, str(entry)]
    if agent == "opencode":
        entry = path.parent / "node_modules/opencode-ai/bin/opencode.exe"
        if entry.is_file():
            return [str(entry)]
    native = path.with_suffix(".exe")
    if native.is_file():
        return [str(native)]
    raise RuntimeError(f"Cannot safely launch {path}; set AGENT_BUS_{agent.upper()}_BIN to a native executable")


@dataclass
class ProcessResult:
    code: int
    stdout: str
    stderr: str


async def _read_pipe(stream: asyncio.StreamReader, on_line=None) -> bytes:
    output, pending = bytearray(), bytearray()
    while chunk := await stream.read(65536):
        output.extend(chunk)
        if len(output) > OUTPUT_LIMIT:
            raise RuntimeError("CLI output exceeded 16 MiB; reduce the task size")
        if on_line:
            pending.extend(chunk)
            while b"\n" in pending:
                line, _, rest = pending.partition(b"\n")
                pending = bytearray(rest)
                on_line(line.decode("utf-8", "replace"))
    if on_line and pending:
        on_line(pending.decode("utf-8", "replace"))
    return bytes(output)


class WindowsJob:
    def __init__(self):
        import win32job
        self.job_api = win32job
        self.handle = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(self.handle, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.handle, win32job.JobObjectExtendedLimitInformation, info)

    def attach(self, pid: int):
        import win32api
        process = win32api.OpenProcess(0x0100 | 0x0001, False, pid)
        try:
            self.job_api.AssignProcessToJobObject(self.handle, process)
        finally:
            process.Close()

    def close(self):
        if self.handle is not None:
            self.handle.Close()
            self.handle = None


async def _stop_tree(proc: asyncio.subprocess.Process) -> None:
    if os.name == "nt":
        if proc.returncode is None:
            killer = await asyncio.create_subprocess_exec(
                "taskkill.exe", "/PID", str(proc.pid), "/T", "/F",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    await proc.wait()


async def run_process(
    cmd: list[str], cwd: str | None = None, env: dict | None = None,
    input_text: str = "", timeout: float = 300, on_stdout_line=None,
) -> ProcessResult:
    options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    job = WindowsJob() if os.name == "nt" else None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **options,
        )
    except BaseException:
        if job:
            job.close()
        raise
    try:
        if job:
            job.attach(proc.pid)
    except BaseException:
        job.close()
        await _stop_tree(proc)
        raise

    async def feed():
        try:
            proc.stdin.write(input_text.encode("utf-8"))
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            proc.stdin.close()

    tasks = [asyncio.create_task(_read_pipe(proc.stdout, on_stdout_line)), asyncio.create_task(_read_pipe(proc.stderr)), asyncio.create_task(feed())]
    try:
        async with asyncio.timeout(timeout):
            stdout, stderr, _ = await asyncio.gather(*tasks)
            await proc.wait()
        return ProcessResult(proc.returncode, stdout.decode("utf-8", "replace").strip(), stderr.decode("utf-8", "replace").strip())
    except BaseException:
        if job:
            job.close()
        await asyncio.shield(_stop_tree(proc))
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    finally:
        if job:
            job.close()


def read_bounded(path: Path, limit: int = 24000) -> tuple[str, bool]:
    try:
        size = path.stat().st_size
        with path.open("rb") as stream:
            if size > limit * 4:
                stream.seek(-limit * 4, 2)
            text = stream.read().decode("utf-8", "replace")
    except FileNotFoundError:
        return "", False
    return text[-limit:], size > limit * 4 or len(text) > limit


def json_events(text: str) -> list[dict]:
    events = []
    for line in text.splitlines():
        try:
            event = json.loads(line)
            if isinstance(event, dict):
                events.append(event)
        except ValueError:
            continue
    return events


class Runner:
    def __init__(self, max_concurrency: int = 0, max_hops: int = 3, queue_timeout: float = 900):
        self.max_concurrency = max_concurrency
        self.max_hops = max_hops
        self.queue_timeout = queue_timeout

    async def acquire_slot(self, stack: ExitStack) -> None:
        if self.max_concurrency <= 0:
            return
        deadline = time.monotonic() + self.queue_timeout
        delay = 0.05
        while True:
            for slot in range(self.max_concurrency):
                try:
                    stack.enter_context(NativeLock(f"slot:{slot}"))
                    return
                except BusyError:
                    continue
            if time.monotonic() >= deadline:
                raise BusyError(f"Timed out after {self.queue_timeout:.0f}s waiting for an agent slot")
            await asyncio.sleep(delay)
            delay = min(delay * 2, 0.5)

    def context(self, target: str | None = None) -> tuple[int, list[str]]:
        depth = int(os.environ.get("MCP_HOP_DEPTH", "0"))
        chain = json.loads(os.environ.get("AGENT_BUS_CALL_CHAIN", "[]"))
        if depth < 0 or not isinstance(chain, list) or not all(isinstance(x, str) for x in chain):
            raise ValueError("Invalid recursion environment")
        if depth >= self.max_hops:
            raise RuntimeError(f"Hop limit reached ({depth}/{self.max_hops})")
        if target and target in chain:
            raise RuntimeError(f"Recursive call cycle blocked: {target}")
        return depth + 1, chain + ([target] if target else [])

    def child_bus(self, depth: int, chain: list[str]) -> dict:
        env = {
            "MCP_HOP_DEPTH": str(depth),
            "AGENT_BUS_CALL_CHAIN": json.dumps(chain),
            "AGENT_BUS_MAX_CONCURRENCY": str(self.max_concurrency),
            "AGENT_BUS_MAX_HOP_DEPTH": str(self.max_hops),
        }
        return {"command": sys.executable, "args": [str(ROOT / "agent_bus.py")], "env": env}

    def build_command(
        self, agent: str, session_id: str | None, prompt: str, model: str,
        depth: int, chain: list[str], out_path: str,
    ) -> tuple[list[str], str, str | None]:
        cmd = cli_command(agent)
        child_id = session_id
        if agent == "claude" and not child_id:
            child_id = str(uuid4())
            chain = chain + [f"claude:{child_id}"]
        bus = self.child_bus(depth, chain)
        if agent == "codex":
            model = MCP_MODEL
            cmd += ["exec", "--dangerously-bypass-approvals-and-sandbox", "-c", 'model_provider="magpie"']
            for key, value in bus.items():
                if key == "env":
                    for env_key, env_value in value.items():
                        cmd += ["-c", f"mcp_servers.agent-bus.env.{env_key}={json.dumps(env_value)}"]
                else:
                    cmd += ["-c", f"mcp_servers.agent-bus.{key}={json.dumps(value)}"]
            if session_id:
                cmd += ["resume", session_id]
            cmd += ["--skip-git-repo-check", "--json", "--output-last-message", out_path]
            if model:
                cmd += ["--model", model]
            cmd += ["-"]
            return cmd, prompt, child_id
        if agent == "claude":
            model = MCP_MODEL
            cmd += ["--print", "--output-format", "json", "--dangerously-skip-permissions"]
            cmd += ["--mcp-config", json.dumps({"mcpServers": {"agent-bus": bus}})]
            if session_id:
                cmd += ["--resume", session_id]
            else:
                cmd += ["--session-id", child_id]
            if model:
                cmd += ["--model", model]
            return cmd, prompt, child_id
        model = "magpie/" + MCP_MODEL
        cmd += ["run", "--format", "json", "--auto"]
        if session_id:
            cmd += ["--session", session_id]
        if model:
            cmd += ["--model", model]
        if len(prompt.encode("utf-8")) > 16000:
            raise ValueError("OpenCode command prompt exceeds 16000 bytes")
        cmd += ["--", prompt]
        return cmd, "", child_id

    async def execute(
        self, agent: str, cwd: str, prompt: str, session_id: str | None = None,
        model: str = "", timeout: int = 300,
    ) -> dict:
        directory = Path(cwd).expanduser()
        if not directory.is_absolute() or not directory.is_dir():
            raise ValueError("cwd must be an existing absolute directory")
        if session_id:
            validate_id(agent, session_id)
        if not prompt.strip() or len(prompt) > 200000:
            raise ValueError("prompt must contain 1..200000 characters")
        if not 1 <= timeout <= 600:
            raise ValueError("Invalid timeout (1..600 seconds)")
        target = f"{agent}:{session_id}" if session_id else None
        depth, chain = self.context(target)
        with ExitStack() as locks:
            if target:
                locks.enter_context(NativeLock("session:" + target))
            await self.acquire_slot(locks)
            with tempfile.TemporaryDirectory(prefix="agent-bus-result-") as temporary:
                out_path = str(Path(temporary) / "reply.txt")
                cmd, stdin, child_id = self.build_command(agent, session_id, prompt, model, depth, chain, out_path)
                if not session_id and child_id:
                    locks.enter_context(NativeLock(f"session:{agent}:{child_id}"))

                def observe_session(line: str):
                    nonlocal child_id
                    try:
                        event = json.loads(line)
                    except ValueError:
                        return
                    if not isinstance(event, dict):
                        return
                    sid = event.get("thread_id") if event.get("type") == "thread.started" else event.get("sessionID")
                    if sid and not child_id:
                        validate_id(agent, sid)
                        locks.enter_context(NativeLock(f"session:{agent}:{sid}"))
                        child_id = sid

                env = os.environ.copy()
                env.update(self.child_bus(depth, chain)["env"])
                env.pop("CLAUDECODE", None)
                env["PYTHONIOENCODING"] = "utf-8"
                if agent == "claude":
                    env["ANTHROPIC_BASE_URL"] = magpie_anthropic_base_url()
                if agent == "opencode":
                    bus = self.child_bus(depth, chain)
                    env["OPENCODE_CONFIG_CONTENT"] = json.dumps({
                        "mcp": {"agent-bus": {"type": "local", "command": [bus["command"], *bus["args"]], "environment": bus["env"]}},
                    })
                try:
                    result = await run_process(cmd, str(directory), env, stdin, timeout, observe_session)
                except TimeoutError:
                    return {"ok": False, "agent": agent, "session_id": child_id, "error": "timeout", "detail": f"Stopped child after {timeout}s; inspect native session history before retrying"}
                events = json_events(result.stdout)
                reply, errors = "", []
                if agent == "codex":
                    for event in events:
                        if event.get("type") == "thread.started":
                            child_id = event.get("thread_id") or child_id
                        if event.get("type") in ("error", "turn.failed"):
                            errors.append(event)
                    reply, reply_truncated = read_bounded(Path(out_path))
                    reply = reply.strip()
                elif agent == "claude":
                    try:
                        data = json.loads(result.stdout)
                    except ValueError:
                        data = {}
                    if isinstance(data, dict):
                        child_id = data.get("session_id") or child_id
                        reply = str(data.get("result", ""))
                        if data.get("is_error"):
                            errors.append(data.get("errors") or reply or data.get("subtype"))
                    if not data:
                        errors.append("Invalid JSON output from Claude Code")
                else:
                    parts = []
                    for event in events:
                        child_id = event.get("sessionID") or child_id
                        part = event.get("part", {})
                        if event.get("type") == "text" and part.get("text"):
                            parts.append(part["text"])
                        if event.get("type") == "error":
                            errors.append(event)
                    reply = "\n".join(parts)
                ok = result.code == 0 and not errors and bool(child_id) and bool(reply)
                if agent != "codex":
                    reply_truncated = len(reply) > 24000
                return {
                    "ok": ok, "agent": agent, "session_id": child_id,
                    "cwd": str(directory), "reply": reply[-24000:],
                    "reply_truncated": reply_truncated, "exit_code": result.code,
                    **({"error": "cli_failed", "detail": errors or result.stderr[-6000:] or result.stdout[-6000:] or "CLI returned no reply or session ID"} if not ok else {}),
                }
