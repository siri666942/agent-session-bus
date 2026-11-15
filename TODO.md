# TODO

## Supervise and steer active agent sessions

The bus can already read a session tail, so a second agent can inspect another agent's work. It cannot currently send to a session while that session has an active writer; starting another resume can fail with Codex's active-writer conflict.

### Queue messages for a busy session

- Let a caller enqueue a message and return immediately with a queue item ID, so a supervising agent does not have to wait for the target agent's current turn to finish.
- Deliver queued messages to the target session in FIFO order when its active turn ends.
- Provide a way to inspect queued, running, completed, and failed items and retrieve their results.
- Decide whether the queue must survive server restarts and how it fits the project's no-external-task-database design.

### Intervene in a running turn

- Investigate whether Codex, Claude Code, and OpenCode each expose a supported way to steer or interrupt an active session.
- Define a separate operation for sending an immediate instruction to a running turn, with clear behavior for agents that do not support it.
- Do not launch a second concurrent resume as an intervention mechanism; the session may have a single active writer.

### Before implementation

Use `newsession` to delegate investigation and implementation to another conversation. Have it first report the supported live-control mechanisms and limitations for each CLI, then propose shared tool semantics for queued delivery and immediate intervention.
