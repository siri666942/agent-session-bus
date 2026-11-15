# Session as a Subagent

**Multi-agent collaboration through MCP, using existing sessions as subagents.**

## Product idea

Build one local MCP interface that lets common coding agents discover, inspect, create, and message native sessions belonging to Codex, Claude Code, OpenCode, and potentially other agents such as Pi and DSH.

The unit of collaboration is an existing session, not only a newly created subagent with an empty context. Each session keeps its own history and working context. Agents communicate by calling the shared MCP tools, and those calls become part of the participating sessions' native conversation histories. The user should not need to maintain a separate inbox, message board, or agent chat room.

## Why this is useful

A local agent tool can fail even while the work and other agents remain available. For example, Codex reported an error because its `run command` tool was broken. A separate MCP path to native agent sessions can reconnect the work: another working session can inspect the affected session, continue it, or ask another agent for help through the common interface.

This also makes agent collaboration practical when the user already has many sessions open. Instead of manually sending the same request to each one, the user can ask a coordinator session to discover and message a group of existing sessions. Each session can then report what it did, retain the context it already had, and leave the exchange in its own history.

## Core problem

Today, an agent can often start its own subagent, but that usually means creating a fresh context. The user needs a way for agents to communicate with sessions that already contain relevant project context. There is also no convenient, consistent way to inspect or address sessions across several different agent products.

A single session may be visible through an app or CLI while it runs, but starting another writer against that same session can conflict with the active writer. Reading a session and writing to it while busy are different operations and need separate behavior.

## User scenarios

### Recover when an agent tool breaks

A coding agent cannot use one of its local tools, such as a broken command-running tool. The user can route a request through the MCP bus to another native session or agent that can still work, inspect the original session's history, and help continue the task without moving the conversation into a separate inbox.

### Ask a supervisor to check for drift

One agent is doing a longer task. A second agent reads the first session's recent native transcript and assesses whether it is still following the goal. The supervisor can then report its findings or send a correction to the working session.

The read-and-assess part is supported by session-tail inspection. Sending a correction while the target is actively writing is a separate capability: it needs either queued delivery after the current turn or a supported live-intervention mechanism.

### Collect reports from many existing sessions

The user has opened around ten coding sessions and wants each to write a short report describing what it accomplished. Rather than manually finding and messaging every session, a coordinator can list sessions, select the intended IDs, and fan out a request to each one. Replies remain in the corresponding native session histories and can be collected by the coordinator.

The coordinator must use exact session IDs and should report partial failures clearly. Similar-looking titles are not enough to identify a target safely.

### Delegate across agent products

A Codex session may have little reason to call another Codex session when Codex's own subagent feature is sufficient for that task. Cross-agent calls can add value when Codex needs Claude Code, OpenCode, Pi, DSH, or another agent's tools, model behavior, or existing context. Calling an existing Codex session can still be useful when that session holds context or is already doing related work.

The shared interface should make agent-to-agent delegation possible without requiring every agent product to implement a bespoke integration with every other product.

### Inspect the same work in the native app or CLI

The user wants sessions created or resumed through the bus to remain ordinary native sessions that can be inspected in the corresponding app or CLI. The user specifically wants to confirm whether turns sent with `codex exec` appear in Codex App and CLI like normal conversation turns. This should be verified against the native clients; it is an expectation to validate, not an assumed guarantee.

## Goals

- Provide a unified MCP interface for common operations across supported coding agents.
- Discover native sessions and let users target them by exact session ID.
- Read recent native conversation text without making an extra model call.
- Start new native sessions and resume existing ones through their supported CLI or native interface.
- Preserve each session's existing context and native conversation history.
- Allow a coordinator agent to message multiple selected existing sessions and gather their responses.
- Support read-only supervision separately from writing to a session.
- Make cross-agent collaboration straightforward while keeping each agent's native identity and session storage.
- Keep setup local and avoid requiring a separately maintained inbox or collaboration database for ordinary communication.

## Design principles

- **Sessions are the collaboration units.** Existing context is valuable; delegation should not always start from an empty session.
- **Native history is the record.** Messages and replies should appear in the histories of the sessions that participated, subject to each CLI's behavior.
- **One MCP surface, agent-specific adapters.** The tools should have consistent semantics while each integration uses that agent's native session format and supported commands.
- **Reading is not writing.** A supervisor should be able to inspect a running session without acquiring its writer or disturbing the active task.
- **Busy sessions need explicit delivery semantics.** Do not attempt a second concurrent resume as a substitute for messaging a running session.
- **Fan-out is a first-class workflow.** A coordinator should be able to message a chosen set of existing sessions and track which responses succeeded.
- **Use native capabilities where possible.** For example, use supported CLI operations such as `codex exec` instead of building a parallel agent runtime without need.

## Current scope and follow-up work

The current bus provides session listing, native transcript-tail reading, new-session spawning, and exact-ID session resumption for Codex, Claude Code, and OpenCode. It uses MCP stdio and keeps no separate task or transcript database. Calls are unlimited by default; an optional concurrency cap queues calls waiting for a global slot. A per-session lock prevents overlapping writes made through the bus.

The current per-session lock does not queue a message for a busy session, and it cannot insert a message into an already-running turn. Follow-up work should address these separately:

1. **Queued messages:** accept a message immediately, assign it an ID, deliver it when the active turn finishes, and expose its status and result. Decide whether pending messages must survive a server restart and how to do so without undermining the no-external-inbox goal.
2. **Live intervention:** investigate whether each supported CLI can steer or interrupt an active turn. Define consistent behavior and communicate when a specific agent does not support it.
3. **Fan-out and collection:** provide or validate a workflow for sending the same request to many exact session IDs and collecting successes, failures, and replies.
4. **Native-client visibility:** verify that sessions and turns created or resumed through the bus are visible and usable in each agent's app and CLI, especially Codex App versus `codex exec`.
5. **Agent coverage:** assess integration effort and session semantics for Pi, DSH, and additional agents before adding them.

## Out of scope

- Replacing each agent's native session store with a new conversation database.
- Requiring users to maintain a separate inbox or agent chat room for normal delegation.
- Treating transcript keyword search as semantic understanding.
- Assuming that all agent products support the same live-intervention controls.
