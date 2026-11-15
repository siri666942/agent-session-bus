from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

AGENTS = ("codex", "claude", "opencode")
UUID = re.compile(r"^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
OPENCODE_ID = re.compile(r"^ses_[A-Za-z0-9]+$")
TAIL_BYTES = 2 * 1024 * 1024
MAX_LINE_BYTES = 1024 * 1024


def validate_id(agent: str, session_id: str) -> None:
    pattern = OPENCODE_ID if agent == "opencode" else UUID
    if agent not in AGENTS or not pattern.fullmatch(session_id):
        raise ValueError(f"Invalid {agent} session ID")


def text_content(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part.get("text", "") for part in content
            if isinstance(part, dict)
            and part.get("type") in ("text", "input_text", "output_text")
            and isinstance(part.get("text"), str)
        )
    return ""


def objects(path: Path, *, tail: bool = False) -> Iterator[dict]:
    try:
        with path.open("rb") as stream:
            if tail:
                stream.seek(0, 2)
                start = max(0, stream.tell() - TAIL_BYTES)
                stream.seek(start)
                if start:
                    stream.readline()
                lines = reversed(stream.read(TAIL_BYTES).splitlines())
                for line in lines:
                    try:
                        item = json.loads(line)
                        if isinstance(item, dict):
                            yield item
                    except (ValueError, UnicodeError):
                        continue
            else:
                for _ in range(80):
                    line = stream.readline(MAX_LINE_BYTES + 1)
                    if not line or len(line) > MAX_LINE_BYTES:
                        break
                    try:
                        item = json.loads(line)
                        if isinstance(item, dict):
                            yield item
                    except (ValueError, UnicodeError):
                        continue
    except OSError:
        return


def message(item: dict, agent: str) -> dict | None:
    if agent == "codex":
        if item.get("type") != "response_item":
            return None
        payload = item.get("payload", {})
        if payload.get("type") != "message":
            return None
        role = payload.get("role")
        content = payload.get("content")
    else:
        if item.get("isSidechain") or item.get("isMeta"):
            return None
        role = item.get("type")
        content = item.get("message", {}).get("content")
    if role not in ("user", "assistant"):
        return None
    text = text_content(content).strip()
    if not text:
        return None
    return {"role": role, "text": text, "timestamp": item.get("timestamp", "")}


def matches(item: dict, keyword: str) -> bool:
    def normalize(value: str) -> str:
        return unicodedata.normalize("NFKC", value).casefold()
    haystack = normalize(" ".join(str(item.get(k, "")) for k in ("title", "cwd", "session_id")))
    return all(word in haystack for word in normalize(keyword).split())


@dataclass(frozen=True)
class SessionRecord:
    agent: str
    session_id: str
    title: str
    cwd: str
    updated_at: str
    file: Path | None = None

    def public(self) -> dict:
        item = asdict(self)
        item.pop("file")
        item["project"] = self.cwd.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        return item


class NativeSessions:
    def __init__(self, codex_home: Path | None = None, claude_home: Path | None = None):
        self.codex_home = codex_home or Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
        self.claude_home = claude_home or Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))

    def _titles(self) -> dict[str, str]:
        titles = {}
        path = self.codex_home / "session_index.jsonl"
        try:
            with path.open(encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    try:
                        item = json.loads(line)
                        if item.get("id") and item.get("thread_name"):
                            titles[item["id"]] = str(item["thread_name"])
                    except (ValueError, AttributeError):
                        continue
        except OSError:
            pass
        return titles

    def _record(self, agent: str, path: Path, titles: dict[str, str]) -> SessionRecord | None:
        try:
            modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
            cwd, sid, first, title = "", "", "", ""
            for obj in objects(path):
                if agent == "codex" and obj.get("type") == "session_meta":
                    meta = obj.get("payload", {})
                    sid = meta.get("id") or meta.get("session_id", "")
                    cwd = meta.get("cwd", "")
                elif agent == "claude":
                    sid = sid or obj.get("sessionId", path.stem)
                    cwd = cwd or obj.get("cwd", "")
                msg = message(obj, agent)
                if msg and msg["role"] == "user" and not first:
                    first = " ".join(msg["text"].split())[:120]
                if obj.get("type") == "custom-title":
                    title = str(obj.get("customTitle", ""))
                if cwd and sid and first:
                    break
            if not sid or not cwd:
                return None
            validate_id(agent, sid)
            if agent == "claude":
                for obj in objects(path, tail=True):
                    if obj.get("type") == "custom-title" and obj.get("customTitle"):
                        title = str(obj["customTitle"])
                        break
            title = titles.get(sid) or title or first or "(未命名)"
            return SessionRecord(agent, sid, title, cwd, modified, path)
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def scan(self, agent: str, keyword: str = "", limit: int = 20) -> list[SessionRecord]:
        if agent == "codex":
            paths = (self.codex_home / "sessions").glob("**/rollout-*.jsonl")
            titles = self._titles()
        else:
            paths = (self.claude_home / "projects").glob("*/*.jsonl")
            titles = {}
        candidates = []
        for path in paths:
            try:
                candidates.append((path.stat().st_mtime, path))
            except OSError:
                continue
        result, seen = [], set()
        for _, path in sorted(candidates, key=lambda pair: pair[0], reverse=True):
            record = self._record(agent, path, titles)
            if record and record.session_id not in seen and matches(record.public(), keyword):
                seen.add(record.session_id)
                result.append(record)
                if len(result) >= limit:
                    break
        return result

    def find(self, agent: str, session_id: str) -> SessionRecord:
        validate_id(agent, session_id)
        if agent == "codex":
            paths = (self.codex_home / "sessions").glob(f"**/rollout-*{session_id}.jsonl")
            titles = self._titles()
        else:
            paths = (self.claude_home / "projects").glob(f"*/{session_id}.jsonl")
            titles = {}
        records = []
        for path in paths:
            record = self._record(agent, path, titles)
            if record and record.session_id == session_id:
                records.append(record)
        if records:
            return max(records, key=lambda record: record.file.stat().st_mtime)
        raise ValueError(f"Session not found: {agent}:{session_id}")

    def tail(self, record: SessionRecord, last_n: int, max_chars: int) -> dict:
        result, used, truncated = [], 0, False
        if record.file is None:
            raise ValueError("Session has no native transcript file")
        for item in objects(record.file, tail=True):
            msg = message(item, record.agent)
            if msg is None:
                continue
            remaining = max_chars - used
            if remaining <= 0:
                truncated = True
                break
            if len(msg["text"]) > remaining:
                msg["text"] = msg["text"][-remaining:]
                msg["truncated"] = True
                truncated = True
            used += len(msg["text"])
            result.append(msg)
            if len(result) >= last_n:
                break
        return {
            "messages": list(reversed(result)),
            "truncated": truncated,
            "scan_limit_bytes": TAIL_BYTES,
        }
