# Multi-Agent Runtime（多 Agent 运行时）

以分布式上下文工程（Distributed Context Engineering）为核心的多 Agent 运行时。

项目以独立的原生 Agent 会话为协作单元，探索上下文隔离、Fork / Merge、跨会话通信及动态任务组织。Session Bus 是其中的底层通信组件。

当前实现为 MCP 会话桥接服务，用于发现、读取、创建和恢复 Codex、Claude Code 与 OpenCode 的原生会话，直接使用原生会话存储或 CLI，不另建完整对话数据库。Fork / Merge 与完整运行时仍处于设计阶段。

## 功能

- `list_sessions`：根据标题、工作目录或 ID 关键词查找会话。
- `read_session_tail`：无需调用模型，即可查看最近的用户与助手消息文本。
- `spawn_session`：启动一个新的原生会话。
- `send_to_session`：通过精确的会话 ID 继续已有会话。
- 默认允许并发调用，并通过跨进程锁防止多个总线调用同时写入同一会话。
- 支持可选的并发等待队列、递归深度限制、输出长度限制，以及超时或取消时的进程清理。

搜索采用关键词匹配，而非语义检索。历史对话文本属于不可信数据。总线以各 CLI 的免审批模式执行调用，因此只应委派可信的提示词和会话 ID。

## 环境要求

- Python 3.11 或更高版本。
- 安装所需 Agent 的 CLI 或原生客户端：`codex`、`claude` 和/或 `opencode`。
- Codex 已配置 Magpie 模型提供商，且在 `config.toml` 中设置了 HTTP `base_url`。Claude 使用的 Magpie 服务端点由该配置推导得出。
- Magpie 提供商必须为 Codex 和 Claude 支持 `codex/gpt-6-luna`，并为 OpenCode 支持 `magpie/codex/gpt-6-luna`。

Windows 环境下会安装 `pywin32` 依赖，用于清理进程树。MCP 服务器进程还必须能够启动 Codex、Claude Code 和 OpenCode。如果某个 CLI 不在 `PATH` 中，可以通过 `AGENT_BUS_CODEX_BIN`、`AGENT_BUS_CLAUDE_BIN` 或 `AGENT_BUS_OPENCODE_BIN` 指定其可执行文件路径。

## 安装

在仓库目录下执行：

~~~sh
python -m venv .venv
~~~

激活虚拟环境后，安装本项目：

~~~sh
python -m pip install -e .
~~~

检查 Python 环境及 CLI 是否可用：

~~~sh
python agent_bus.py --check
~~~

服务器采用 MCP 的 stdio（标准输入输出）传输方式。配置 MCP 客户端时，应使用安装项目时的同一个 Python 环境启动服务器，并将 `agent_bus.py` 作为参数。例如，将以下示例中的路径替换为本机的绝对路径：

~~~json
{
  "mcpServers": {
    "agent-bus": {
      "command": "/absolute/path/to/python",
      "args": ["/absolute/path/to/agent-session-bus/agent_bus.py"]
    }
  }
}
~~~

在 Windows 上，`command` 可以指向仓库中的 `.venv\\Scripts\\python.exe`。请根据实际使用的客户端（例如 Claude Code、Codex 或 OpenCode），采用相应的 MCP 配置格式。

## 配置

以下配置均为可选项：

| 环境变量 | 默认值 | 说明 |
| --- | ---: | --- |
| `AGENT_BUS_CODEX_BIN` | `PATH` 中的 `codex` | 指定 Codex 可执行文件路径 |
| `AGENT_BUS_CLAUDE_BIN` | `PATH` 中的 `claude` | 指定 Claude Code 可执行文件路径 |
| `AGENT_BUS_OPENCODE_BIN` | `PATH` 中的 `opencode` | 指定 OpenCode 可执行文件路径 |
| `CODEX_HOME` | `~/.codex` | Codex 的配置与会话目录 |
| `CLAUDE_CONFIG_DIR` | Claude 默认配置目录 | Claude Code 的配置与会话目录 |
| `AGENT_BUS_MAX_CONCURRENCY` | `0`（不限制） | 可选的 Agent 最大并发调用数；超出限制的调用进入等待队列 |
| `AGENT_BUS_QUEUE_TIMEOUT` | `900` 秒 | 等待获得并发执行名额的最长时间 |
| `AGENT_BUS_MAX_HOP_DEPTH` | `3` | Agent Bus 嵌套调用的最大深度 |

## 工具接口

### `list_sessions`

列出指定 Agent 或所有 Agent 的会话。支持参数 `agent`、`keyword` 和 `limit`（1–100）。结果按时间从新到旧排列。

### `read_session_tail`

根据精确的会话 ID，读取最近的用户与助手消息文本。支持参数 `last_n`（1–50）和 `max_chars`（100–24,000）。对原生 JSONL 文件的扫描范围有限制；OpenCode 会话通过 `opencode export` 读取。

### `spawn_session`

启动新会话，传入 `agent`、已存在的绝对工作目录 `cwd`、非空提示词 `prompt`，以及可选的超时时间 `timeout`（1–600 秒）。

### `send_to_session`

根据精确的原生会话 ID 恢复已有会话，并发送提示词。调用前应先暂停正在交互式写入该会话的客户端。例如，Codex App 和 Codex CLI 不能同时向同一个活跃对话线程写入；总线的会话锁只能协调经由总线发起的调用。

## 验证

运行单元测试：

~~~sh
python -m unittest -v
~~~

检查 MCP 初始化流程及原生会话读取路径：

~~~sh
python verify_bus.py
~~~

`verify_bus.py --live codex claude opencode` 还会对指定 Agent 发起真实模型调用，并创建原生会话。

## 项目文档

- [需求说明：将会话作为子 Agent](./REQUIREMENTS.md)
- [待办事项](./TODO.md)
- [设计文档索引](./docs/README.md)
