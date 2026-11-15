# Agent Session Bus

An MCP server for discovering, reading, creating, and resuming native Codex, Claude Code, and OpenCode sessions. It uses each agent's native session storage or CLI and does not create a separate task or transcript database.

## Features

- `list_sessions`: find sessions by title, working directory, or ID keyword.
- `read_session_tail`: inspect recent user and assistant text without a model call.
- `spawn_session`: start a new native session.
- `send_to_session`: continue an existing session by its exact ID.
- Concurrent calls are allowed by default. A cross-process lock prevents concurrent writes to the same session.
- Optional concurrency queue, recursion depth limit, bounded output, and process cleanup on timeout or cancellation.

Search is keyword based, not semantic. Transcript text is untrusted historical data. Calls made by the bus run in each CLI's no-approval mode, so only delegate trusted prompts and session IDs.

## Requirements

- Python 3.11 or newer.
- The CLI or native installation for each agent you want to use: `codex`, `claude`, and/or `opencode`.
- Codex configured with a Magpie provider that has an HTTP `base_url` in `config.toml`. Claude's Magpie endpoint is derived from this setting.
- The Magpie provider must support `codex/gpt-6-luna` for Codex and Claude, and `magpie/codex/gpt-6-luna` for OpenCode.

On Windows, `pywin32` is installed as a dependency for process-tree cleanup. Codex, Claude Code, and OpenCode must also be launchable by the MCP server process. Set `AGENT_BUS_CODEX_BIN`, `AGENT_BUS_CLAUDE_BIN`, or `AGENT_BUS_OPENCODE_BIN` to an executable path if a CLI is not on `PATH`.

## Install

From the repository directory:

```sh
python -m venv .venv
```

Activate the environment, then install the project:

```sh
python -m pip install -e .
```

Check Python and CLI availability:

```sh
python agent_bus.py --check
```

The server uses MCP's stdio transport. Configure your MCP client to launch the same Python environment used for installation, with `agent_bus.py` as its argument. For example, replace the paths below with absolute paths on your machine:

```json
{
  "mcpServers": {
    "agent-bus": {
      "command": "/absolute/path/to/python",
      "args": ["/absolute/path/to/agent-session-bus/agent_bus.py"]
    }
  }
}
```

On Windows, the command can point to `.venv\\Scripts\\python.exe` in the repository. Use the matching MCP configuration format for your client (for example, Claude Code, Codex, or OpenCode).

## Configuration

All settings are optional:

| Environment variable | Default | Description |
| --- | ---: | --- |
| `AGENT_BUS_CODEX_BIN` | `codex` on `PATH` | Codex executable path override |
| `AGENT_BUS_CLAUDE_BIN` | `claude` on `PATH` | Claude Code executable path override |
| `AGENT_BUS_OPENCODE_BIN` | `opencode` on `PATH` | OpenCode executable path override |
| `CODEX_HOME` | `~/.codex` | Codex configuration and session directory |
| `CLAUDE_CONFIG_DIR` | Claude's default config directory | Claude Code configuration and session directory |
| `AGENT_BUS_MAX_CONCURRENCY` | `0` (unlimited) | Optional maximum number of agent calls; excess calls wait in a queue |
| `AGENT_BUS_QUEUE_TIMEOUT` | `900` seconds | Maximum time to wait for a concurrency slot |
| `AGENT_BUS_MAX_HOP_DEPTH` | `3` | Maximum nested agent-bus call depth |

## Tools

### `list_sessions`

Lists sessions from one agent or all agents. Supports `agent`, `keyword`, and `limit` (1–100). Results are ordered newest first.

### `read_session_tail`

Reads recent user and assistant text for an exact session ID. Supports `last_n` (1–50) and `max_chars` (100–24,000). Native JSONL scans are bounded; OpenCode sessions are read through `opencode export`.

### `spawn_session`

Starts a new session with `agent`, an existing absolute `cwd`, a non-empty `prompt`, and optional `timeout` (1–600 seconds).

### `send_to_session`

Resumes the exact native session ID with a prompt. Pause any interactive writer first. For example, Codex App and Codex CLI cannot write to the same active thread concurrently; the bus lock only coordinates calls made through the bus.

## Verification

Run the unit tests:

```sh
python -m unittest -v
```

Check MCP initialization and native read paths:

```sh
python verify_bus.py
```

`verify_bus.py --live codex claude opencode` additionally makes real model calls and creates native sessions for the selected agents.
