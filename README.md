# Dynamic Shell Server for MCP Python SDK 2.x
Exposes shell commands as MCP tools, built on top of the [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) that provides safe subprocess management and process monitoring capabilities.

This is very loosely based on https://github.com/codelion/dynamic-shell-server, more so the readme than any of the code.
basically i tried to use that one and it really didn't work for what i wanted, so i made one that did in it's footprint.

## Quick Start

```bash
# Install dependencies
pip install -r requirements.txt

# Run the server (starts MCP server on default port)
python dynamic_shell_server.py
```

The server automatically loads plugins from the `plugins/` directory and starts listening for MCP connections.
this is where you add or disable shell commands to the tool list.

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `MCP_DEFAULT_CWD` | `$HOME` | Default working directory for commands |
| `QUICK_WAIT_SECONDS` | `2.5` | Foreground response window (seconds) before pushing to background |
| `MCP_COMMAND_TIMEOUT` | `0` | Command timeout in seconds; `0` disables it |
| `MCP_OUTPUT_MAX_LINES` | `200` | Default lines returned by `get_process_output()` |
| `MCP_OUTPUT_MAX_CHARS` | `26MB` | Maximum captured characters per output stream |
| `MCP_MAX_CONCURRENT_PROCESSES` | `8` | Maximum simultaneous subprocesses |
| `MCP_PROCESS_HISTORY_LIMIT` | `500` | Maximum completed process records retained |
| `MCP_ARCHIVE_RETENTION_DAYS` | `0` | Delete session archives older than this; `0` disables expiry |

### Setting Defaults

You can set default values in the code  `dynamic_shell_server.py`
under the tag "# --- Set Environment Defaults Here ---"

### Process Execution Flow

1. **Command Request**: When a tool is called (e.g., `shell_ls -la`), an audit event is logged.
2. **Process Start**: A new process is spawned with the specified arguments and working directory.
3. **Output Buffering**: stdout/stderr are captured up to `MCP_OUTPUT_MAX_CHARS` bytes each.
4. **Completion/Timeout**: The process runs until completion, failure, or timeout (if configured).
5. **Session Logging**: Each process gets a unique ID and is logged to `logs/<process_id>.log`.

### Output Truncation

- If output exceeds `MCP_OUTPUT_MAX_CHARS`, the record marks it as truncated but keeps what was captured.
- The `get_process_status()` tool reports truncation status in its response.

### Process Termination

Use `terminate_process(process_id)` to gracefully stop a running process and its children:

```python
# Graceful termination (SIGTERM) with 1.5s wait, then SIGKILL if needed
await runtime.terminate("process-id-here")
```

## Plugin System

Plugins are Python files in the `plugins/` directory that register additional commands. Each plugin must have a `register(server, runtime)` function:

```python
# plugins/my-plugin.py
from dynamic_shell_server import CommandSpec

def register(server, runtime):
    commands = [
        ("my_tool", "my_executable", "My custom tool description"),
    ]
    for name, executable, description in commands:
        runtime.register_command(
            server,
            CommandSpec(name, executable, description),
        )
```

### Logging

- **Per-process logs**: `logs/<process_id>.log` - Full stdout/stderr for each process
- **Audit log**: `audit.log` - JSON events for all commands (tool requests, starts, finishes)

### Archiving

Session archives are stored in the `archives/` directory. Archives older than `MCP_ARCHIVE_RETENTION_DAYS` are automatically deleted (if configured).

## MCP Integration

### Using with an MCP Client
"shell": {
      "command": "python3",
      "args": [
        "/path/to/dynamic-shell-server/dynamic_shell_server.py"
      ],
      "env": {
        "MCP_DEFAULT_CWD": "/your/working/directory/",
        "QUICK_WAIT_SECONDS": "3.0",
        "MCP_OUTPUT_MAX_LINES": "200"
      }

## Directory Structure

```
dynamic-shell-server/
├── dynamic_shell_server.py    # Main server implementation
├── requirements.txt            # Dependencies: mcp>=2.2
├── .gitignore                  # Git ignore patterns
├── plugins/                    # Plugin directory
│   ├── basic-commands.py       # Core shell utilities
│   └── developer.py            # Developer toolchain
├── logs/                       # Per-process log files
├── archives/                   # Session archives (auto-pruned)
└── audit.log                   # JSON audit trail
```

