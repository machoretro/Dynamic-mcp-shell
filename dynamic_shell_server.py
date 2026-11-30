#!/usr/bin/env python3
"""
Dynamic Shell Server for MCP Python SDK 2.x.

Configuration is read at startup. Restart the server to apply changes.

Environment variables:
    MCP_DEFAULT_CWD                 Default working directory (default: home)
    QUICK_WAIT_SECONDS              Foreground response window (default: 2.5)
    MCP_COMMAND_TIMEOUT             Command timeout in seconds; 0 disables it (default: 0)
    MCP_OUTPUT_MAX_LINES            Default lines returned by get_process_output (default: 200)
    MCP_OUTPUT_MAX_CHARS            Maximum captured characters per output stream (default: 26214400)
    MCP_MAX_CONCURRENT_PROCESSES    Maximum simultaneous subprocesses (default: 8)
    MCP_PROCESS_HISTORY_LIMIT       Maximum completed process records retained (default: 500)
    MCP_ARCHIVE_RETENTION_DAYS      Delete session archives older than this; 0 disables expiry (default: 0)
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Annotated

from pydantic import Field
from mcp.server.mcpserver import MCPServer


SERVER = MCPServer("Dynamic Shell Server")

BASE_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = BASE_DIR / "plugins"
LOG_DIR = BASE_DIR / "logs"
ARCHIVE_DIR = BASE_DIR / "archives"
AUDIT_FILE = BASE_DIR / "audit.log"

PROCESS_STATES = {
    "starting",
    "running",
    "completed",
    "failed",
    "timed_out",
    "terminated",
    "error",
}

TERMINAL_STATES = {
    "completed",
    "failed",
    "timed_out",
    "terminated",
    "error",
}


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_float_env(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if not (value >= minimum and value < float("inf")):
        return default
    return value


def parse_int_env(name: str, default: int, *, minimum: int, maximum: int | None = None) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    if value < minimum or (maximum is not None and value > maximum):
        return default
    return value


@dataclass(frozen=True)
class RuntimeConfig:
    default_cwd: Path
    quick_wait_seconds: float
    command_timeout: float
    output_max_lines: int
    output_max_chars: int
    max_concurrent_processes: int
    process_history_limit: int
    archive_retention_days: int

    @classmethod
    def from_environment(cls) -> "RuntimeConfig":
        configured_cwd = Path(os.environ.get("MCP_DEFAULT_CWD", str(Path.home()))).expanduser()
        try:
            default_cwd = configured_cwd.resolve()
        except OSError:
            default_cwd = Path.home().resolve()
        if not default_cwd.is_dir():
            default_cwd = Path.home().resolve()
        
# --- Set Enviroment Defaults Here ---
        return cls(
            default_cwd=default_cwd,
            quick_wait_seconds=parse_float_env("QUICK_WAIT_SECONDS", 2.5),
            command_timeout=parse_float_env("MCP_COMMAND_TIMEOUT", 0),
            output_max_lines=parse_int_env("MCP_OUTPUT_MAX_LINES", 200, minimum=1, maximum=10000),
            output_max_chars=parse_int_env("MCP_OUTPUT_MAX_CHARS", 25 * 1024 * 1024, minimum=1024, maximum=250 * 1024 * 1024),
            max_concurrent_processes=parse_int_env("MCP_MAX_CONCURRENT_PROCESSES", 8, minimum=1, maximum=256),
            process_history_limit=parse_int_env("MCP_PROCESS_HISTORY_LIMIT", 500, minimum=1, maximum=100000),
            archive_retention_days=parse_int_env("MCP_ARCHIVE_RETENTION_DAYS", 0, minimum=0, maximum=36500),
        )


def archive_previous_session(retention_days: int) -> None:
    """Archive previous session logs and audit history before starting a clean session."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)

    previous_logs = [p for p in LOG_DIR.iterdir() if p.is_file()]
    archive_inputs: list[tuple[Path, str]] = [
        (path, f"logs/{path.name}") for path in previous_logs
    ]
    if AUDIT_FILE.is_file():
        archive_inputs.append((AUDIT_FILE, "audit.log"))

    if archive_inputs:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        archive_path = ARCHIVE_DIR / f"session-{stamp}.tar.gz"
        # Remove sources only after the archive has been written successfully.
        with tarfile.open(archive_path, mode="w:gz") as archive:
            for source_path, archive_name in archive_inputs:
                archive.add(source_path, arcname=archive_name)

        for source_path, _ in archive_inputs:
            source_path.unlink(missing_ok=True)

    if retention_days > 0:
        cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
        for archive_path in ARCHIVE_DIR.glob("session-*.tar.gz"):
            try:
                modified = datetime.fromtimestamp(archive_path.stat().st_mtime, timezone.utc)
                if modified < cutoff:
                    archive_path.unlink(missing_ok=True)
            except OSError:
                pass


def audit(event: str, **fields: Any) -> None:
    record = {"timestamp": timestamp(), "event": event, **fields}
    with AUDIT_FILE.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


for directory in (PLUGIN_DIR, LOG_DIR, ARCHIVE_DIR):
    directory.mkdir(parents=True, exist_ok=True)

CONFIG = RuntimeConfig.from_environment()
archive_previous_session(CONFIG.archive_retention_days)


@dataclass(frozen=True)
class CommandSpec:
    tool_name: str
    executable: str
    description: str
    timeout_seconds: float | None = None


@dataclass
class ProcessRecord:
    process_id: str
    tool_name: str
    executable: str
    args: list[str]
    cwd: str
    requested_at: str
    log_file: Path | None = None
    status: str = "starting"
    pid: int | None = None
    started_at: str | None = None
    completed_at: str | None = None
    duration_seconds: float | None = None
    returncode: int | None = None
    stdout: str = ""
    stderr: str = ""
    stdout_bytes: int = 0
    stderr_bytes: int = 0
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    error: str | None = None
    termination_requested: bool = False
    process: asyncio.subprocess.Process | None = field(default=None, repr=False)
    task: asyncio.Task | None = field(default=None, repr=False)
    control_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


async def read_bounded_stream(
    stream: asyncio.StreamReader,
    max_bytes: int,
) -> tuple[bytes, int]:
    """Drain a pipe completely while retaining no more than max_bytes in memory."""
    retained = bytearray()
    total_bytes = 0

    while True:
        chunk = await stream.read(64 * 1024)
        if not chunk:
            break
        total_bytes += len(chunk)
        remaining = max_bytes - len(retained)
        if remaining > 0:
            retained.extend(chunk[:remaining])

    return bytes(retained), total_bytes


async def terminate_process_tree(
    process: asyncio.subprocess.Process,
    *,
    grace_seconds: float = 1.5,
) -> bool:
    """Attempt to terminate the process tree; return whether a tree was found."""
    if os.name == "posix":
        # The process-group ID remains usable after its original leader exits,
        # which lets us terminate descendants that inherited its output pipes.
        try:
            os.killpg(process.pid, signal.SIGTERM)
            found_group = True
        except ProcessLookupError:
            found_group = False

        if found_group:
            await asyncio.sleep(grace_seconds)
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    else:
        # taskkill /T targets descendants as well as the original process.
        found_group = False
        try:
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/PID", str(process.pid), "/T", "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(killer.wait(), timeout=10)
            found_group = killer.returncode == 0
        except (FileNotFoundError, asyncio.TimeoutError):
            if process.returncode is None:
                try:
                    process.kill()
                    found_group = True
                except ProcessLookupError:
                    pass

    if process.returncode is None:
        try:
            await asyncio.wait_for(process.wait(), timeout=10)
        except asyncio.TimeoutError:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
    return found_group


class ShellRuntime:
    def __init__(self, config: RuntimeConfig) -> None:
        self.config = config
        self.specs: dict[str, CommandSpec] = {}
        self.processes: dict[str, ProcessRecord] = {}
        self.tasks: set[asyncio.Task] = set()
        self.semaphore = asyncio.Semaphore(config.max_concurrent_processes)

    def register_command(self, server: MCPServer, spec: CommandSpec) -> None:
        if spec.tool_name in self.specs:
            raise ValueError(f"Duplicate MCP tool name: {spec.tool_name}")
        self.specs[spec.tool_name] = spec

        async def command_tool(
            args: Annotated[
                list[str],
                Field(
                    default_factory=list,
                    description="List of command-line arguments passed directly to the executable.",
                ),
            ],
            cwd: Annotated[
                str | None,
                Field(default=None, description="Optional working directory path."),
            ] = None,
        ) -> str:
            """Run this specific executable with an argument list (never through a shell)."""
            return await self.execute(spec, args or [], cwd)

        command_tool.__name__ = spec.tool_name
        command_tool.__doc__ = (
            f"{spec.description}\n"
            "Arguments are passed directly to the executable without shell expansion."
        )
        server.tool(name=spec.tool_name, description=spec.description)(command_tool)

    def _prune_process_history(self) -> None:
        terminal = [
            record for record in self.processes.values()
            if record.status in TERMINAL_STATES
        ]
        excess = len(self.processes) - self.config.process_history_limit
        if excess <= 0:
            return

        terminal.sort(key=lambda record: record.completed_at or record.requested_at)
        for record in terminal[:excess]:
            self.processes.pop(record.process_id, None)
            # Keep the log on disk; it will be included in the next session archive.
            audit("process_history_pruned", process_id=record.process_id)

    async def execute(self, spec: CommandSpec, args: list[str], cwd: str | None) -> str:
        audit(
            "command_requested",
            tool=spec.tool_name,
            executable=spec.executable,
            args=args,
            cwd=cwd,
        )

        executable = shutil.which(spec.executable)
        if executable is None:
            audit("command_rejected", tool=spec.tool_name, reason="executable_not_found")
            return f"ERROR: executable not found on PATH: {spec.executable}"

        try:
            working_dir = Path(cwd).expanduser().resolve() if cwd else self.config.default_cwd
        except (OSError, RuntimeError) as exc:
            return f"ERROR: Invalid working directory: {exc}"

        if not working_dir.is_dir():
            return f"ERROR: Working directory is not a valid directory: {working_dir}"

        process_id = str(uuid.uuid4())
        record = ProcessRecord(
            process_id=process_id,
            tool_name=spec.tool_name,
            executable=executable,
            args=list(args),
            cwd=str(working_dir),
            requested_at=timestamp(),
            log_file=LOG_DIR / f"{process_id}.log",
        )
        self.processes[process_id] = record
        self._prune_process_history()

        task = asyncio.create_task(self._run_process(record, spec.timeout_seconds))
        record.task = task
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

        if self.config.quick_wait_seconds > 0:
            await asyncio.wait({task}, timeout=self.config.quick_wait_seconds)

        if record.status in TERMINAL_STATES:
            return self._format_quick_result(record)

        return (
            "Process is running or queued in the background.\n"
            f"Process ID: {process_id}\n"
            f"Command: {executable} {' '.join(args)}\n"
            f"Working Directory: {working_dir}\n"
            "Use get_process_status(process_id) or get_process_output(process_id) to check progress."
        )

    async def _run_process(
        self,
        record: ProcessRecord,
        command_timeout: float | None,
    ) -> None:
        async with self.semaphore:
            # Serialize process creation against terminate_process so a queued
            # command cannot slip through after a termination request.
            async with record.control_lock:
                if record.termination_requested:
                    record.status = "terminated"
                    record.completed_at = timestamp()
                    self._write_process_log(record)
                    audit("process_terminated_before_start", process_id=record.process_id)
                    return

                try:
                    creation_options: dict[str, Any] = {
                        "cwd": record.cwd,
                        "stdout": asyncio.subprocess.PIPE,
                        "stderr": asyncio.subprocess.PIPE,
                    }
                    if os.name == "posix":
                        creation_options["start_new_session"] = True
                    else:
                        creation_options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

                    proc = await asyncio.create_subprocess_exec(
                        record.executable,
                        *record.args,
                        **creation_options,
                    )
                    record.process = proc
                    record.pid = proc.pid
                    record.started_at = timestamp()
                    record.status = "running"
                    start_monotonic = asyncio.get_running_loop().time()
                    audit(
                        "process_started",
                        process_id=record.process_id,
                        pid=record.pid,
                        tool=record.tool_name,
                    )
                except Exception as exc:
                    record.status = "error"
                    record.error = str(exc)
                    record.completed_at = timestamp()
                    audit("process_error", process_id=record.process_id, error=str(exc))
                    self._write_process_log(record)
                    return

            assert record.process is not None
            proc = record.process
            stdout_task = asyncio.create_task(
                read_bounded_stream(proc.stdout, self.config.output_max_chars)
            )
            stderr_task = asyncio.create_task(
                read_bounded_stream(proc.stderr, self.config.output_max_chars)
            )

            timeout = (
                command_timeout
                if command_timeout is not None
                else self.config.command_timeout
            )

            try:
                if timeout <= 0:
                    await proc.wait()
                else:
                    await asyncio.wait_for(proc.wait(), timeout=timeout)

                if record.termination_requested:
                    record.status = "terminated"
                else:
                    record.returncode = proc.returncode
                    record.status = "completed" if proc.returncode == 0 else "failed"

            except asyncio.TimeoutError:
                record.status = "timed_out"
                record.returncode = -1
                record.error = f"Command timed out after {timeout} seconds."
                await terminate_process_tree(proc)
                audit(
                    "process_timed_out",
                    process_id=record.process_id,
                    timeout_seconds=timeout,
                )

            except Exception as exc:
                record.status = "error"
                record.error = str(exc)
                await terminate_process_tree(proc)
                audit("process_error", process_id=record.process_id, error=str(exc))

            try:
                (stdout_data, stdout_total), (stderr_data, stderr_total) = await asyncio.gather(
                    stdout_task, stderr_task
                )
                record.stdout = stdout_data.decode("utf-8", errors="replace")
                record.stderr = stderr_data.decode("utf-8", errors="replace")
                record.stdout_bytes = stdout_total
                record.stderr_bytes = stderr_total
                record.stdout_truncated = stdout_total > len(stdout_data)
                record.stderr_truncated = stderr_total > len(stderr_data)
            except Exception as exc:
                record.error = record.error or f"Output collection failed: {exc}"
                if record.status not in ("timed_out", "terminated"):
                    record.status = "error"

            if record.termination_requested:
                record.status = "terminated"
            record.returncode = proc.returncode if record.returncode is None else record.returncode
            record.completed_at = timestamp()
            record.duration_seconds = round(
                asyncio.get_running_loop().time() - start_monotonic, 3
            )
            self._write_process_log(record)

            audit(
                "process_finished",
                process_id=record.process_id,
                status=record.status,
                returncode=record.returncode,
                duration_seconds=record.duration_seconds,
                stdout_bytes=record.stdout_bytes,
                stderr_bytes=record.stderr_bytes,
            )

    def _write_process_log(self, record: ProcessRecord) -> None:
        if not record.log_file:
            return
        stdout = record.stdout
        stderr = record.stderr
        if record.stdout_truncated:
            stdout += "\n[TRUNCATED: stdout capture limit reached]\n"
        if record.stderr_truncated:
            stderr += "\n[TRUNCATED: stderr capture limit reached]\n"

        record.log_file.write_text(
            f"=== PROCESS ===\n"
            f"Process ID: {record.process_id}\n"
            f"PID: {record.pid}\n"
            f"Tool: {record.tool_name}\n"
            f"Executable: {record.executable}\n"
            f"Arguments: {json.dumps(record.args, ensure_ascii=False)}\n"
            f"Working directory: {record.cwd}\n"
            f"Requested at: {record.requested_at}\n"
            f"Started at: {record.started_at}\n"
            f"Completed at: {record.completed_at}\n"
            f"Duration seconds: {record.duration_seconds}\n"
            f"Status: {record.status}\n"
            f"Exit code: {record.returncode}\n"
            f"Error: {record.error or 'None'}\n"
            f"=== STDOUT ({record.stdout_bytes} bytes) ===\n{stdout}\n"
            f"=== STDERR ({record.stderr_bytes} bytes) ===\n{stderr}\n",
            encoding="utf-8",
        )

    @staticmethod
    def _format_quick_result(record: ProcessRecord) -> str:
        return (
            f"Command finished ({record.status}; exit code: {record.returncode})\n"
            f"Process ID: {record.process_id}\n"
            f"=== STDOUT ===\n{record.stdout[:4000]}\n"
            f"=== STDERR ===\n{record.stderr[:2000]}"
        )

    async def terminate(self, process_id: str) -> str:
        record = self.processes.get(process_id)
        if record is None:
            return f"Process not found in this server session: {process_id}"

        async with record.control_lock:
            proc = record.process
            if record.status in TERMINAL_STATES and proc is None:
                return f"Process {process_id} is already {record.status}."
            if proc is None:
                # The task may be waiting for a concurrency slot. It will observe
                # this flag and mark itself terminated without starting a process.
                record.termination_requested = True
                record.status = "terminated"
                record.completed_at = timestamp()
                self._write_process_log(record)
                audit("process_terminated_before_start", process_id=process_id)
                return f"Process {process_id} was queued and will not be started."
            record.termination_requested = True

        audit("process_termination_requested", process_id=process_id, pid=proc.pid)
        tree_found = await terminate_process_tree(proc)
        if tree_found and record.status != "timed_out":
            record.status = "terminated"
            record.completed_at = record.completed_at or timestamp()
            self._write_process_log(record)
            audit("process_tree_terminated", process_id=process_id, pid=proc.pid)

        if record.task is not None and record.task is not asyncio.current_task():
            try:
                await asyncio.wait_for(asyncio.shield(record.task), timeout=15)
            except asyncio.TimeoutError:
                pass

        if tree_found:
            return f"Process {process_id} and its child processes have been terminated."
        return f"No running process tree remained for {process_id}; current status: {record.status}."

    def status(self, process_id: str) -> str:
        record = self.processes.get(process_id)
        if record is None:
            return f"Process not found in this server session: {process_id}"

        if record.started_at and record.completed_at:
            duration = record.duration_seconds
        elif record.started_at:
            duration = round(
                (datetime.now(timezone.utc) - datetime.fromisoformat(record.started_at)).total_seconds(),
                3,
            )
        else:
            duration = None

        return (
            f"Process ID: {record.process_id}\n"
            f"PID: {record.pid}\n"
            f"Tool: {record.tool_name}\n"
            f"Executable: {record.executable}\n"
            f"Arguments: {json.dumps(record.args, ensure_ascii=False)}\n"
            f"Working directory: {record.cwd}\n"
            f"Status: {record.status}\n"
            f"Requested at: {record.requested_at}\n"
            f"Started at: {record.started_at}\n"
            f"Completed at: {record.completed_at}\n"
            f"Duration seconds: {duration}\n"
            f"Exit code: {record.returncode}\n"
            f"stdout: {record.stdout_bytes} bytes"
            f"{' (truncated)' if record.stdout_truncated else ''}\n"
            f"stderr: {record.stderr_bytes} bytes"
            f"{' (truncated)' if record.stderr_truncated else ''}\n"
            f"Error: {record.error or 'None'}\n"
            f"STDOUT preview:\n{record.stdout[:2000]}\n"
            f"STDERR preview:\n{record.stderr[:2000]}"
        )

    def output(self, process_id: str, max_lines: int | None = None) -> str:
        record = self.processes.get(process_id)
        if record is None:
            return f"Process not found in this server session: {process_id}"
        if not record.log_file or not record.log_file.exists():
            return "Process log is not available yet."

        line_limit = (
            self.config.output_max_lines
            if max_lines is None
            else max(1, min(int(max_lines), 10000))
        )
        try:
            with record.log_file.open("r", encoding="utf-8", errors="replace") as stream:
                lines = deque(stream, maxlen=line_limit)
            return "".join(lines).rstrip("\n")
        except OSError as exc:
            return f"Unable to read process log: {exc}"

    def list_processes(self) -> str:
        if not self.processes:
            return "No processes have been started in this server session."
        return "\n\n".join(
            f"{record.process_id} | PID {record.pid or '-'} | {record.status} | "
            f"{record.tool_name} | {record.executable} {' '.join(record.args)}"
            for record in self.processes.values()
        )


runtime = ShellRuntime(CONFIG)
sys.modules.setdefault("dynamic_shell_server", sys.modules[__name__])


def load_plugins() -> None:
    plugin_files = sorted(PLUGIN_DIR.glob("*.py"))
    for plugin_path in plugin_files:
        if plugin_path.name.startswith("_"):
            continue
        module_name = f"dynamic_shell_plugin_{plugin_path.stem}"
        spec = importlib.util.spec_from_file_location(module_name, plugin_path)
        if spec is None or spec.loader is None:
            continue
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
            register = getattr(module, "register", None)
            if callable(register):
                register(SERVER, runtime)
        except Exception as exc:
            raise RuntimeError(f"Failed to load plugin {plugin_path}: {exc}") from exc


load_plugins()


@SERVER.tool()
async def get_process_status(process_id: str) -> str:
    """Get complete process state, execution metadata, and output previews."""
    return runtime.status(process_id)


@SERVER.tool()
async def get_process_output(
    process_id: str,
    max_lines: int | None = None,
) -> str:
    """Read the process log, optionally limiting the number of returned lines."""
    return runtime.output(process_id, max_lines)


@SERVER.tool()
async def list_all_processes() -> str:
    """List processes started during this server session."""
    return runtime.list_processes()


@SERVER.tool()
async def terminate_process(process_id: str) -> str:
    """Terminate a process and its entire child-process tree."""
    return await runtime.terminate(process_id)


if __name__ == "__main__":
    SERVER.run()
