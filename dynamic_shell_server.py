#!/usr/bin/env python3
"""
Dynamic Shell Server for MCP Python SDK 2.x.

Environment variables:
    MCP_DEFAULT_CWD       Default working directory (default: home)
    QUICK_WAIT_SECONDS    Foreground response window (default: 2.5)
    MCP_OUTPUT_MAX_LINES  Default lines returned by get_process_output (default: 200)
    MCP_OUTPUT_MAX_CHARS  Maximum captured characters per output stream (default: 26214400)
    MCP_PTY_COLS          Default PTY / screen buffer width (default: 120)
    MCP_PTY_ROWS          Default PTY / screen buffer height (default: 40)
"""

from __future__ import annotations

import asyncio
import codecs
import importlib.util
import json
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import tarfile
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Callable

if os.name == "posix":
    import fcntl
    import pty
    import termios
else:
    fcntl = pty = termios = None  # type: ignore[assignment]

from mcp.server.mcpserver import MCPServer
from pydantic import Field

SERVER = MCPServer("Dynamic Shell Server")

BASE_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = BASE_DIR / "plugins"
LOG_DIR = BASE_DIR / "logs"
ARCHIVE_DIR = BASE_DIR / "archives"
AUDIT_FILE = BASE_DIR / "audit.log"

TERMINAL_STATES = {"completed", "failed", "terminated", "error"}
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_env(name: str, default: int | float, *, minimum: float = 0, maximum: float | None = None) -> Any:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        val = float(raw) if isinstance(default, float) else int(raw)
    except ValueError:
        return default
    if val < minimum or (maximum is not None and val > maximum) or val == float("inf"):
        return default
    return val


@dataclass(frozen=True)
class RuntimeConfig:
    default_cwd: Path
    quick_wait_seconds: float
    output_max_lines: int
    output_max_chars: int
    pty_cols: int
    pty_rows: int

    @classmethod
    def from_environment(cls) -> "RuntimeConfig":
        try:
            cwd = Path(os.environ.get("MCP_DEFAULT_CWD", str(Path.home()))).expanduser().resolve()
        except OSError:
            cwd = Path.home().resolve()
        if not cwd.is_dir():
            cwd = Path.home().resolve()

        return cls(
            default_cwd=cwd,
            quick_wait_seconds=parse_env("QUICK_WAIT_SECONDS", 2.5, minimum=0.0),
            output_max_lines=parse_env("MCP_OUTPUT_MAX_LINES", 200, minimum=1, maximum=10000),
            output_max_chars=parse_env("MCP_OUTPUT_MAX_CHARS", 25 * 1024 * 1024, minimum=1024, maximum=250 * 1024 * 1024),
            pty_cols=parse_env("MCP_PTY_COLS", 120, minimum=20, maximum=500),
            pty_rows=parse_env("MCP_PTY_ROWS", 40, minimum=5, maximum=200),
        )


def archive_previous_session() -> None:
    inputs = [(p, f"logs/{p.name}") for p in LOG_DIR.iterdir() if p.is_file()]
    if AUDIT_FILE.is_file():
        inputs.append((AUDIT_FILE, "audit.log"))
    if not inputs:
        return

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    with tarfile.open(ARCHIVE_DIR / f"session-{stamp}.tar.gz", mode="w:gz") as archive:
        for src, arcname in inputs:
            archive.add(src, arcname=arcname)
    for src, _ in inputs:
        src.unlink(missing_ok=True)


def audit(event: str, **fields: Any) -> None:
    with AUDIT_FILE.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"timestamp": timestamp(), "event": event, **fields}, ensure_ascii=False, default=str) + "\n")


for directory in (PLUGIN_DIR, LOG_DIR, ARCHIVE_DIR):
    directory.mkdir(parents=True, exist_ok=True)

CONFIG = RuntimeConfig.from_environment()
archive_previous_session()


class TerminalScreenBuffer:
    """Zero-dependency VT100/ANSI screen buffer emulator for interactive TTY sessions."""

    def __init__(self, cols: int = 120, rows: int = 40) -> None:
        self.cols = max(20, cols)
        self.rows = max(5, rows)
        self.grid = self._blank_grid()
        self.alt_grid = self._blank_grid()
        self.using_alt_screen = False
        self.cursor_row = self.cursor_col = 0
        self.saved_cursor = (0, 0)
        self.scroll_top = 0
        self.scroll_bottom = self.rows - 1
        self._state = "normal"
        self._buf = ""
        self.last_rendered_lines: list[str] = []

    def _blank_grid(self) -> list[list[str]]:
        return [[" "] * self.cols for _ in range(self.rows)]

    def _active_grid(self) -> list[list[str]]:
        return self.alt_grid if self.using_alt_screen else self.grid

    def _clamp_cursor(self) -> None:
        self.cursor_row = max(0, min(self.cursor_row, self.rows - 1))
        self.cursor_col = max(0, min(self.cursor_col, self.cols - 1))

    def _scroll(self, direction: int, count: int = 1) -> None:
        grid = self._active_grid()
        top, bottom = self.scroll_top, self.scroll_bottom
        for _ in range(max(1, count)):
            if top >= bottom:
                grid[top] = [" "] * self.cols
            elif direction < 0:
                del grid[top]
                grid.insert(bottom, [" "] * self.cols)
            else:
                del grid[bottom]
                grid.insert(top, [" "] * self.cols)

    def _newline(self) -> None:
        if self.cursor_row == self.scroll_bottom:
            self._scroll(-1, 1)
        elif self.cursor_row < self.rows - 1:
            self.cursor_row += 1

    def feed(self, text: str) -> None:
        for ch in text:
            if self._state == "normal":
                if ch == "\x1b":
                    self._state, self._buf = "esc", ""
                elif ch == "\r":
                    self.cursor_col = 0
                elif ch == "\n":
                    self._newline()
                elif ch == "\b":
                    self.cursor_col = max(0, self.cursor_col - 1)
                elif ch == "\t":
                    self.cursor_col = min(self.cols - 1, ((self.cursor_col // 8) + 1) * 8)
                elif ch >= " " or ord(ch) >= 128:
                    if self.cursor_col >= self.cols:
                        self.cursor_col = 0
                        self._newline()
                    self._active_grid()[self.cursor_row][self.cursor_col] = ch
                    self.cursor_col += 1
            elif self._state == "esc":
                if ch == "[":
                    self._state, self._buf = "csi", ""
                elif ch == "]":
                    self._state, self._buf = "osc", ""
                elif ch in "()*+":
                    self._state = "charset"
                else:
                    self._handle_esc(ch)
                    self._state = "normal"
            elif self._state == "charset":
                self._state = "normal"
            elif self._state == "osc":
                self._state = "normal" if ch == "\x07" else ("osc_esc" if ch == "\x1b" else "osc")
            elif self._state == "osc_esc":
                self._state = "normal" if ch == "\\" else "osc"
            elif self._state == "csi":
                if "@" <= ch <= "~":
                    self._handle_csi(self._buf, ch)
                    self._state, self._buf = "normal", ""
                else:
                    self._buf += ch
                    if len(self._buf) > 128:
                        self._state, self._buf = "normal", ""

    def _handle_esc(self, ch: str) -> None:
        if ch == "7":
            self.saved_cursor = (self.cursor_row, self.cursor_col)
        elif ch == "8":
            self.cursor_row, self.cursor_col = self.saved_cursor
            self._clamp_cursor()
        elif ch == "M":
            if self.cursor_row == self.scroll_top:
                self._scroll(1, 1)
            elif self.cursor_row > 0:
                self.cursor_row -= 1
        elif ch == "c":
            self.grid, self.alt_grid = self._blank_grid(), self._blank_grid()
            self.using_alt_screen = False
            self.cursor_row = self.cursor_col = self.scroll_top = 0
            self.scroll_bottom = self.rows - 1

    def _parse_params(self, raw: str, default: int = 1) -> list[int]:
        return [int(p) if p.isdigit() else default for p in raw.split(";")] if raw else [default]

    def _handle_csi(self, params_raw: str, final: str) -> None:
        private = params_raw.startswith("?")
        clean = params_raw[1:] if private else params_raw
        grid = self._active_grid()

        if private:
            modes = self._parse_params(clean, 0)
            if final in ("h", "l") and any(m in (47, 1047, 1049) for m in modes):
                if final == "h":
                    if 1049 in modes:
                        self.saved_cursor = (self.cursor_row, self.cursor_col)
                    self.using_alt_screen = True
                    self.alt_grid = self._blank_grid()
                    self.cursor_row = self.cursor_col = 0
                else:
                    self.using_alt_screen = False
                    if 1049 in modes:
                        self.cursor_row, self.cursor_col = self.saved_cursor
                        self._clamp_cursor()
            return

        n = max(1, self._parse_params(clean, 1)[0])
        if final == "A":
            self.cursor_row = max(self.scroll_top, self.cursor_row - n)
        elif final == "B":
            self.cursor_row = min(self.scroll_bottom, self.cursor_row + n)
        elif final == "C":
            self.cursor_col = min(self.cols - 1, self.cursor_col + n)
        elif final == "D":
            self.cursor_col = max(0, self.cursor_col - n)
        elif final == "E":
            self.cursor_row, self.cursor_col = min(self.rows - 1, self.cursor_row + n), 0
        elif final == "F":
            self.cursor_row, self.cursor_col = max(0, self.cursor_row - n), 0
        elif final == "G":
            self.cursor_col = max(0, min(self.cols - 1, self._parse_params(clean, 1)[0] - 1))
        elif final in ("H", "f"):
            parts = self._parse_params(clean, 1)
            self.cursor_row = max(0, min(self.rows - 1, parts[0] - 1))
            self.cursor_col = max(0, min(self.cols - 1, (parts[1] if len(parts) > 1 else 1) - 1))
        elif final == "d":
            self.cursor_row = max(0, min(self.rows - 1, self._parse_params(clean, 1)[0] - 1))
        elif final == "J":
            mode = self._parse_params(clean, 0)[0]
            if mode == 0:
                grid[self.cursor_row][self.cursor_col :] = [" "] * (self.cols - self.cursor_col)
                for r in range(self.cursor_row + 1, self.rows):
                    grid[r] = [" "] * self.cols
            elif mode == 1:
                for r in range(self.cursor_row):
                    grid[r] = [" "] * self.cols
                grid[self.cursor_row][: self.cursor_col + 1] = [" "] * (self.cursor_col + 1)
            elif mode in (2, 3):
                for r in range(self.rows):
                    grid[r] = [" "] * self.cols
        elif final == "K":
            mode = self._parse_params(clean, 0)[0]
            if mode == 0:
                grid[self.cursor_row][self.cursor_col :] = [" "] * (self.cols - self.cursor_col)
            elif mode == 1:
                grid[self.cursor_row][: self.cursor_col + 1] = [" "] * (self.cursor_col + 1)
            elif mode == 2:
                grid[self.cursor_row] = [" "] * self.cols
        elif final == "L":
            for _ in range(n):
                if self.cursor_row <= self.scroll_bottom:
                    del grid[self.scroll_bottom]
                    grid.insert(self.cursor_row, [" "] * self.cols)
        elif final == "M":
            for _ in range(n):
                if self.cursor_row <= self.scroll_bottom:
                    del grid[self.cursor_row]
                    grid.insert(self.scroll_bottom, [" "] * self.cols)
        elif final == "P":
            row = grid[self.cursor_row]
            del row[self.cursor_col : self.cursor_col + n]
            row.extend([" "] * (self.cols - len(row)))
        elif final == "@":
            row = grid[self.cursor_row]
            grid[self.cursor_row] = (row[: self.cursor_col] + [" "] * n + row[self.cursor_col :])[: self.cols]
        elif final == "X":
            end = min(self.cols, self.cursor_col + n)
            grid[self.cursor_row][self.cursor_col : end] = [" "] * (end - self.cursor_col)
        elif final == "S":
            self._scroll(-1, n)
        elif final == "T":
            self._scroll(1, n)
        elif final == "r":
            parts = self._parse_params(clean, 1)
            top = max(0, min(self.rows - 1, parts[0] - 1))
            bottom = max(0, min(self.rows - 1, (parts[1] if len(parts) > 1 else self.rows) - 1))
            if top < bottom:
                self.scroll_top, self.scroll_bottom, self.cursor_row, self.cursor_col = top, bottom, top, 0
        elif final == "s":
            self.saved_cursor = (self.cursor_row, self.cursor_col)
        elif final == "u":
            self.cursor_row, self.cursor_col = self.saved_cursor
            self._clamp_cursor()

    def render_lines(self) -> list[str]:
        lines = ["".join(row).rstrip() for row in self._active_grid()]
        while lines and not lines[-1]:
            lines.pop()
        return lines

    def render(self) -> str:
        return "\n".join(self.render_lines())

    def render_delta(self) -> str:
        current = self.render_lines()
        prev = self.last_rendered_lines
        changed = [
            f"L{idx + 1}: {current[idx] if idx < len(current) else ''}"
            for idx in range(max(len(current), len(prev)))
            if (current[idx] if idx < len(current) else "") != (prev[idx] if idx < len(prev) else "")
        ]
        self.last_rendered_lines = current
        return "\n".join(changed)


def detect_tty_state(record: "ProcessRecord") -> dict[str, Any]:
    info: dict[str, Any] = {
        "pty_attached": record.use_pty,
        "pty_size": f"{record.pty_cols}x{record.pty_rows}" if record.use_pty else None,
        "mode": "pipes",
        "likely_password_prompt": False,
        "likely_tui_raw_mode": False,
        "alt_screen": bool(record.screen_buffer and record.screen_buffer.using_alt_screen),
        "ansi_detected": record.ansi_detected,
        "wchan": None,
        "waiting_for_input": False,
        "partial_prompt": False,
    }

    if record.status == "running" and record.pid is not None:
        if os.name == "posix":
            try:
                info["wchan"] = Path(f"/proc/{record.pid}/wchan").read_text(errors="replace").strip() or None
            except OSError:
                pass
        if info["wchan"] in {"pipe_read", "n_tty_read", "wait_woken", "do_sys_poll", "ep_poll", "ep_wait", "poll_schedule_timeout"}:
            info["waiting_for_input"] = True
        if record.stdout and not record.stdout.endswith(("\n", "\r")):
            info["partial_prompt"] = True

    if record.use_pty:
        info["mode"] = "pty"
        if record.pty_master_fd is not None and termios is not None:
            try:
                lflag = termios.tcgetattr(record.pty_master_fd)[3]
                echo, canonical = bool(lflag & termios.ECHO), bool(lflag & termios.ICANON)
                info["likely_password_prompt"] = canonical and not echo
                info["likely_tui_raw_mode"] = not canonical
                base = "canonical" if canonical else "raw/cbreak"
                suffix = "+echo" if (canonical and echo) else (" (no-echo)" if not echo else "")
                info["mode"] = base + suffix
            except OSError:
                info["mode"] = "pty (closed)"
    return info


@dataclass(frozen=True)
class CommandSpec:
    tool_name: str
    executable: str
    description: str
    interactive: bool = False
    use_pty: bool | None = None


@dataclass
class ProcessRecord:
    process_id: str
    tool_name: str
    executable: str
    args: list[str]
    cwd: str
    requested_at: str
    interactive: bool = False
    use_pty: bool = False
    pty_cols: int = 120
    pty_rows: int = 40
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
    stdout_cursor: int = 0
    stderr_cursor: int = 0
    stdin_closed: bool = False
    ansi_detected: bool = False
    error: str | None = None
    termination_requested: bool = False
    process: asyncio.subprocess.Process | None = field(default=None, repr=False)
    task: asyncio.Task | None = field(default=None, repr=False)
    output_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    pty_master_fd: int | None = field(default=None, repr=False)
    screen_buffer: TerminalScreenBuffer | None = field(default=None, repr=False)


async def drain_stream(
    read_fn: Callable[[], Any],
    max_bytes: int,
    on_chunk: Callable[[str, int, bool], None],
) -> None:
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    retained = 0
    total_bytes = 0

    while True:
        chunk = await read_fn()
        if not chunk:
            tail = decoder.decode(b"", final=True)
            if tail:
                on_chunk(tail, 0, total_bytes > retained)
            break

        total_bytes += len(chunk)
        remaining = max_bytes - retained
        if remaining > 0:
            accepted = chunk[:remaining]
            retained += len(accepted)
            on_chunk(decoder.decode(accepted, final=False), len(chunk), total_bytes > retained)
        else:
            on_chunk("", len(chunk), True)


async def read_pty_stream(
    master_fd: int,
    max_bytes: int,
    on_chunk: Callable[[str, int, bool], None],
) -> None:
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes] = asyncio.Queue()

    def _on_readable() -> None:
        while True:
            try:
                chunk = os.read(master_fd, 64 * 1024)
            except BlockingIOError:
                return
            except OSError:
                chunk = b""
            queue.put_nowait(chunk)
            if not chunk:
                loop.remove_reader(master_fd)
                return

    loop.add_reader(master_fd, _on_readable)
    try:
        await drain_stream(queue.get, max_bytes, on_chunk)
    finally:
        try:
            loop.remove_reader(master_fd)
        except Exception:
            pass


async def terminate_process_tree(process: asyncio.subprocess.Process, grace_seconds: float = 1.5) -> bool:
    if os.name == "posix":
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

    def register_command(self, server: MCPServer, spec: CommandSpec) -> None:
        if spec.tool_name in self.specs:
            raise ValueError(f"Duplicate MCP tool name: {spec.tool_name}")
        self.specs[spec.tool_name] = spec

        async def command_tool(
            args: Annotated[list[str], Field(default_factory=list, description="Arguments passed directly to the executable.")],
            cwd: Annotated[str | None, Field(default=None, description="Optional working directory path.")] = None,
            interactive: Annotated[bool, Field(default=False, description="Enable interactive stdin/PTY input.")] = False,
            use_pty: Annotated[bool | None, Field(default=None, description="Force PTY (True) or pipes (False).")] = None,
        ) -> str:
            return await self.execute(spec, args or [], cwd, interactive=interactive, use_pty=use_pty)

        command_tool.__name__ = spec.tool_name
        command_tool.__doc__ = f"{spec.description}\nArguments are passed directly without shell expansion."
        server.tool(name=spec.tool_name, description=spec.description)(command_tool)

    async def execute(
        self,
        spec: CommandSpec,
        args: list[str],
        cwd: str | None,
        *,
        interactive: bool = False,
        use_pty: bool | None = None,
    ) -> str:
        audit("command_requested", tool=spec.tool_name, executable=spec.executable, args=args, cwd=cwd, interactive=interactive, use_pty=use_pty)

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

        effective_interactive = interactive or spec.interactive or (use_pty is True)
        pty_enabled = (
            os.name == "posix"
            and pty is not None
            and (use_pty if use_pty is not None else (spec.use_pty if spec.use_pty is not None else effective_interactive))
        )

        process_id = str(uuid.uuid4())
        record = ProcessRecord(
            process_id=process_id,
            tool_name=spec.tool_name,
            executable=executable,
            args=list(args),
            cwd=str(working_dir),
            requested_at=timestamp(),
            interactive=effective_interactive,
            use_pty=pty_enabled,
            pty_cols=self.config.pty_cols,
            pty_rows=self.config.pty_rows,
            log_file=LOG_DIR / f"{process_id}.log",
            screen_buffer=TerminalScreenBuffer(self.config.pty_cols, self.config.pty_rows) if pty_enabled else None,
        )
        self.processes[process_id] = record

        task = asyncio.create_task(self._run_process(record))
        record.task = task
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

        if self.config.quick_wait_seconds > 0:
            await asyncio.wait({task}, timeout=self.config.quick_wait_seconds)

        if record.status in TERMINAL_STATES:
            stdout_text = record.screen_buffer.render() if record.screen_buffer else record.stdout
            return (
                f"Command finished ({record.status}; exit code: {record.returncode})\n"
                f"Process ID: {record.process_id}\n"
                f"=== STDOUT ===\n{stdout_text[:4000]}\n"
                f"=== STDERR ===\n{record.stderr[:2000]}"
            )

        if effective_interactive:
            mode_label = f"PTY ({record.pty_cols}x{record.pty_rows})" if pty_enabled else "stdin pipe"
            extra = ", or get_process_screen(process_id) for the emulated terminal screen." if pty_enabled else "."
            return (
                f"Interactive process is running in the background ({mode_label}).\n"
                f"Process ID: {process_id}\n"
                f"Command: {executable} {' '.join(args)}\n"
                f"Working Directory: {working_dir}\n"
                f"Use post_to_process(process_id, input_text) to send input, get_process_output_delta(process_id) for new output{extra}"
            )

        return (
            "Process is running in the background.\n"
            f"Process ID: {process_id}\n"
            f"Command: {executable} {' '.join(args)}\n"
            f"Working Directory: {working_dir}\n"
            "Use get_process_status(process_id), get_process_output(process_id), or get_process_output_delta(process_id) to check progress."
        )

    async def _run_process(self, record: ProcessRecord) -> None:
        slave_fd: int | None = None
        try:
            creation_options: dict[str, Any] = {"cwd": record.cwd}
            if record.use_pty and os.name == "posix" and pty is not None:
                master_fd, slave_fd = pty.openpty()
                if fcntl is not None and termios is not None:
                    fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct.pack("HHHH", record.pty_rows, record.pty_cols, 0, 0))
                os.set_blocking(master_fd, False)
                record.pty_master_fd = master_fd

                def _setup_ctty() -> None:
                    os.setsid()
                    if fcntl is not None and termios is not None and slave_fd is not None:
                        fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)

                creation_options.update({
                    "stdin": slave_fd,
                    "stdout": slave_fd,
                    "stderr": slave_fd,
                    "preexec_fn": _setup_ctty,
                    "env": {
                        **os.environ,
                        "TERM": os.environ.get("TERM", "xterm-256color"),
                        "COLUMNS": str(record.pty_cols),
                        "LINES": str(record.pty_rows),
                    },
                })
            else:
                creation_options.update({
                    "stdin": asyncio.subprocess.PIPE if record.interactive else asyncio.subprocess.DEVNULL,
                    "stdout": asyncio.subprocess.PIPE,
                    "stderr": asyncio.subprocess.PIPE,
                })
                if os.name == "posix":
                    creation_options["start_new_session"] = True
                else:
                    creation_options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

            proc = await asyncio.create_subprocess_exec(record.executable, *record.args, **creation_options)
            if slave_fd is not None:
                os.close(slave_fd)
                slave_fd = None

            record.process = proc
            record.pid = proc.pid
            record.started_at = timestamp()
            record.status = "running"
            start_monotonic = asyncio.get_running_loop().time()
            audit("process_started", process_id=record.process_id, pid=record.pid, tool=record.tool_name, interactive=record.interactive, use_pty=record.use_pty)
        except Exception as exc:
            for fd in (slave_fd, record.pty_master_fd):
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            record.pty_master_fd = None
            record.status = "error"
            record.error = str(exc)
            record.completed_at = timestamp()
            audit("process_error", process_id=record.process_id, error=str(exc))
            self._write_process_log(record)
            record.output_event.set()
            return

        def on_stdout(text: str, byte_count: int, truncated: bool) -> None:
            record.stdout_bytes += byte_count
            record.stdout_truncated |= truncated
            if text:
                if not record.ansi_detected and ANSI_ESCAPE_RE.search(text):
                    record.ansi_detected = True
                record.stdout += text
                if record.screen_buffer is not None:
                    record.screen_buffer.feed(text)
            if byte_count or text:
                record.output_event.set()

        def on_stderr(text: str, byte_count: int, truncated: bool) -> None:
            record.stderr_bytes += byte_count
            record.stderr_truncated |= truncated
            if text:
                record.stderr += text
            if byte_count or text:
                record.output_event.set()

        if record.use_pty and record.pty_master_fd is not None:
            stream_tasks = [asyncio.create_task(read_pty_stream(record.pty_master_fd, self.config.output_max_chars, on_stdout))]
        else:
            assert proc.stdout is not None and proc.stderr is not None
            stream_tasks = [
                asyncio.create_task(drain_stream(lambda: proc.stdout.read(64 * 1024), self.config.output_max_chars, on_stdout)),
                asyncio.create_task(drain_stream(lambda: proc.stderr.read(64 * 1024), self.config.output_max_chars, on_stderr)),
            ]

        try:
            await proc.wait()
            record.returncode = proc.returncode
            record.status = "terminated" if record.termination_requested else ("completed" if proc.returncode == 0 else "failed")
        except Exception as exc:
            record.status = "error"
            record.error = str(exc)
            await terminate_process_tree(proc)
            audit("process_error", process_id=record.process_id, error=str(exc))

        try:
            await asyncio.gather(*stream_tasks)
        except Exception as exc:
            record.error = record.error or f"Output collection failed: {exc}"
            if record.status != "terminated":
                record.status = "error"
        finally:
            if record.pty_master_fd is not None:
                try:
                    os.close(record.pty_master_fd)
                except OSError:
                    pass
                record.pty_master_fd = None

        if record.termination_requested:
            record.status = "terminated"
        if record.returncode is None:
            record.returncode = proc.returncode
        record.completed_at = timestamp()
        record.duration_seconds = round(asyncio.get_running_loop().time() - start_monotonic, 3)
        self._write_process_log(record)
        record.output_event.set()
        audit("process_finished", process_id=record.process_id, status=record.status, returncode=record.returncode, duration_seconds=record.duration_seconds, stdout_bytes=record.stdout_bytes, stderr_bytes=record.stderr_bytes)

    def _write_process_log(self, record: ProcessRecord) -> None:
        if not record.log_file:
            return
        stdout = record.stdout + ("\n[TRUNCATED: stdout capture limit reached]\n" if record.stdout_truncated else "")
        stderr = record.stderr + ("\n[TRUNCATED: stderr capture limit reached]\n" if record.stderr_truncated else "")
        record.log_file.write_text(
            f"=== PROCESS ===\n"
            f"Process ID: {record.process_id}\nPID: {record.pid}\nTool: {record.tool_name}\n"
            f"Executable: {record.executable}\nArguments: {json.dumps(record.args, ensure_ascii=False)}\n"
            f"Working directory: {record.cwd}\nInteractive: {record.interactive}\nPTY: {record.use_pty}\n"
            f"Requested at: {record.requested_at}\nStarted at: {record.started_at}\nCompleted at: {record.completed_at}\n"
            f"Duration seconds: {record.duration_seconds}\nStatus: {record.status}\nExit code: {record.returncode}\n"
            f"Error: {record.error or 'None'}\n"
            f"=== STDOUT ({record.stdout_bytes} bytes) ===\n{stdout}\n"
            f"=== STDERR ({record.stderr_bytes} bytes) ===\n{stderr}\n",
            encoding="utf-8",
        )

    async def terminate(self, process_id: str) -> str:
        record = self.processes.get(process_id)
        if record is None:
            return f"Process not found in this server session: {process_id}"
        proc = record.process
        if record.status in TERMINAL_STATES and proc is None:
            return f"Process {process_id} is already {record.status}."
        record.termination_requested = True
        if proc is None:
            record.status = "terminated"
            record.completed_at = timestamp()
            self._write_process_log(record)
            record.output_event.set()
            return f"Process {process_id} will not be started."

        audit("process_termination_requested", process_id=process_id, pid=proc.pid)
        tree_found = await terminate_process_tree(proc)
        if tree_found:
            record.status = "terminated"
            record.completed_at = record.completed_at or timestamp()
            self._write_process_log(record)
            record.output_event.set()
            audit("process_tree_terminated", process_id=process_id, pid=proc.pid)

        if record.task is not None and record.task is not asyncio.current_task():
            try:
                await asyncio.wait_for(asyncio.shield(record.task), timeout=15)
            except asyncio.TimeoutError:
                pass

        return (
            f"Process {process_id} and its child processes have been terminated."
            if tree_found
            else f"No running process tree remained for {process_id}; current status: {record.status}."
        )

    def status(self, process_id: str) -> str:
        record = self.processes.get(process_id)
        if record is None:
            return f"Process not found in this server session: {process_id}"

        duration = record.duration_seconds
        if duration is None and record.started_at:
            duration = round((datetime.now(timezone.utc) - datetime.fromisoformat(record.started_at)).total_seconds(), 3)

        tty = detect_tty_state(record)
        tty_parts = [f"TTY: {'active' if tty['pty_attached'] else 'none'}", f"mode: {tty['mode']}"]
        if tty["pty_size"]:
            tty_parts.append(f"size: {tty['pty_size']}")
        if tty["likely_password_prompt"]:
            tty_parts.append("hint: password/no-echo prompt detected")
        elif tty["likely_tui_raw_mode"]:
            tty_parts.append("hint: raw/TUI keystroke mode")
        if tty["waiting_for_input"]:
            tty_parts.append(f"input-wait: detected ({tty['wchan']})")
        elif tty["partial_prompt"]:
            tty_parts.append("input-wait: partial prompt")
        if tty["ansi_detected"]:
            tty_parts.append("ansi: yes")
        if tty["alt_screen"]:
            tty_parts.append("alt-screen: active")

        preview = record.screen_buffer.render() if record.screen_buffer else record.stdout
        return (
            f"Process ID: {record.process_id}\nPID: {record.pid}\nTool: {record.tool_name}\n"
            f"Executable: {record.executable}\nArguments: {json.dumps(record.args, ensure_ascii=False)}\n"
            f"Working directory: {record.cwd}\nInteractive: {record.interactive}\n"
            f"{' | '.join(tty_parts)}\nStatus: {record.status}\n"
            f"Requested at: {record.requested_at}\nStarted at: {record.started_at}\nCompleted at: {record.completed_at}\n"
            f"Duration seconds: {duration}\nExit code: {record.returncode}\n"
            f"stdout: {record.stdout_bytes} bytes{' (truncated)' if record.stdout_truncated else ''}\n"
            f"stderr: {record.stderr_bytes} bytes{' (truncated)' if record.stderr_truncated else ''}\n"
            f"Error: {record.error or 'None'}\nSTDOUT preview:\n{preview[:2000]}\nSTDERR preview:\n{record.stderr[:2000]}"
        )

    def output(self, process_id: str, max_lines: int | None = None) -> str:
        record = self.processes.get(process_id)
        if record is None:
            return f"Process not found in this server session: {process_id}"

        limit = self.config.output_max_lines if max_lines is None else max(1, min(int(max_lines), 10000))
        if record.log_file and record.log_file.exists():
            try:
                with record.log_file.open("r", encoding="utf-8", errors="replace") as stream:
                    return "".join(deque(stream, maxlen=limit)).rstrip("\n")
            except OSError as exc:
                return f"Unable to read process log: {exc}"

        if record.stdout or record.stderr:
            return (
                "=== STDOUT (live) ===\n" + "\n".join(deque(record.stdout.splitlines(), maxlen=limit)) + "\n"
                "=== STDERR (live) ===\n" + "\n".join(deque(record.stderr.splitlines(), maxlen=limit))
            ).rstrip("\n")
        return "Process log is not available yet."

    def screen(self, process_id: str) -> str:
        record = self.processes.get(process_id)
        if record is None:
            return f"Process not found in this server session: {process_id}"
        if record.screen_buffer is None:
            return f"Process {process_id} is not using a PTY screen buffer. Use get_process_output_delta(process_id) instead."
        tty = detect_tty_state(record)
        return (
            f"Status: {record.status} | mode: {tty['mode']} | size: {record.pty_cols}x{record.pty_rows} | "
            f"cursor: ({record.screen_buffer.cursor_row + 1}, {record.screen_buffer.cursor_col + 1}) | "
            f"alt-screen: {'active' if tty['alt_screen'] else 'inactive'}\n"
            f"=== SCREEN ===\n{record.screen_buffer.render()}"
        )

    def output_delta(self, process_id: str, max_chars: int = 8000) -> str:
        record = self.processes.get(process_id)
        if record is None:
            return f"Process not found in this server session: {process_id}"

        limit = max(256, min(int(max_chars), 100000))
        raw_stdout = record.stdout[record.stdout_cursor : record.stdout_cursor + limit]
        new_stderr = record.stderr[record.stderr_cursor : record.stderr_cursor + limit]
        record.stdout_cursor += len(raw_stdout)
        record.stderr_cursor += len(new_stderr)

        more_stdout = len(record.stdout) - record.stdout_cursor
        more_stderr = len(record.stderr) - record.stderr_cursor
        more_note = f"\n[Unread remaining — stdout: {more_stdout} chars, stderr: {more_stderr} chars]" if (more_stdout or more_stderr) else ""
        status_line = f"Status: {record.status}" + (f" (exit code: {record.returncode})" if record.returncode is not None else "")

        if record.screen_buffer is not None:
            tty = detect_tty_state(record)
            return (
                f"{status_line} | tty: {tty['mode']}\n"
                f"=== SCREEN DELTA ===\n{record.screen_buffer.render_delta() or '(no screen changes)'}\n"
                f"=== RAW STREAM DELTA ({len(raw_stdout)} chars) ===\n{ANSI_ESCAPE_RE.sub('', raw_stdout)}"
                f"{more_note}"
            )
        return f"{status_line}\n=== STDOUT DELTA ({len(raw_stdout)} chars) ===\n{raw_stdout}\n=== STDERR DELTA ({len(new_stderr)} chars) ===\n{new_stderr}{more_note}"

    async def wait_and_output_delta(self, process_id: str, wait_seconds: float = 0.0, max_chars: int = 8000) -> str:
        record = self.processes.get(process_id)
        if record is None:
            return f"Process not found in this server session: {process_id}"

        has_unread = record.stdout_cursor < len(record.stdout) or record.stderr_cursor < len(record.stderr)
        clamped_wait = max(0.0, min(float(wait_seconds), 10.0))
        if clamped_wait > 0 and not has_unread and record.status not in TERMINAL_STATES:
            record.output_event.clear()
            try:
                await asyncio.wait_for(record.output_event.wait(), timeout=clamped_wait)
            except asyncio.TimeoutError:
                pass
        return self.output_delta(process_id, max_chars=max_chars)

    async def post_input(self, process_id: str, input_text: str = "", append_newline: bool = True, eof: bool = False, wait_seconds: float = 0.25) -> str:
        record = self.processes.get(process_id)
        if record is None:
            return f"Process not found in this server session: {process_id}"
        if record.status in TERMINAL_STATES:
            return f"Process {process_id} has already finished ({record.status})."
        if not record.interactive:
            return f"Process {process_id} was not started with interactive=True."
        if record.stdin_closed:
            return f"Process {process_id} stdin is already closed."

        newline = "\r" if record.use_pty else "\n"
        payload = input_text
        if append_newline:
            if payload and not payload.endswith(("\n", "\r")):
                payload += newline
            elif payload == "" and not eof:
                payload = newline

        record.output_event.clear()
        if record.use_pty:
            if record.pty_master_fd is None:
                return f"Process {process_id} PTY is not ready yet."
            try:
                if payload:
                    os.write(record.pty_master_fd, payload.encode("utf-8"))
                if eof:
                    os.write(record.pty_master_fd, b"\x04")
                    record.stdin_closed = True
            except OSError as exc:
                return f"Failed to write to process {process_id} PTY: {exc}"
        else:
            if record.process is None or record.process.stdin is None:
                return f"Process {process_id} stdin is not ready yet."
            try:
                if payload:
                    record.process.stdin.write(payload.encode("utf-8"))
                    await record.process.stdin.drain()
                if eof:
                    record.process.stdin.close()
                    record.stdin_closed = True
            except (BrokenPipeError, ConnectionResetError) as exc:
                return f"Failed to write to process {process_id} stdin (pipe closed): {exc}"

        audit("process_input_sent", process_id=process_id, bytes=len(payload), eof=eof, use_pty=record.use_pty)
        return await self.wait_and_output_delta(process_id, wait_seconds=wait_seconds)

    def list_processes(self) -> str:
        if not self.processes:
            return "No processes have been started in this server session."
        return "\n\n".join(
            f"{r.process_id} | PID {r.pid or '-'} | {r.status} | "
            f"{'pty | ' if r.use_pty else ('interactive | ' if r.interactive else '')}"
            f"{r.tool_name} | {r.executable} {' '.join(r.args)}"
            for r in self.processes.values()
        )


runtime = ShellRuntime(CONFIG)
sys.modules.setdefault("dynamic_shell_server", sys.modules[__name__])

for plugin_path in sorted(PLUGIN_DIR.glob("*.py")):
    if plugin_path.name.startswith("_"):
        continue
    spec = importlib.util.spec_from_file_location(f"dynamic_shell_plugin_{plugin_path.stem}", plugin_path)
    if spec and spec.loader:
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
            if callable(register := getattr(module, "register", None)):
                register(SERVER, runtime)
        except Exception as exc:
            raise RuntimeError(f"Failed to load plugin {plugin_path}: {exc}") from exc


@SERVER.tool()
async def get_process_status(process_id: str) -> str:
    """Get complete process state, TTY detection, execution metadata, and output previews."""
    return runtime.status(process_id)


@SERVER.tool()
async def get_process_output(process_id: str, max_lines: int | None = None) -> str:
    """Read the process log, optionally limiting the number of returned lines."""
    return runtime.output(process_id, max_lines)


@SERVER.tool()
async def get_process_output_delta(process_id: str, wait_seconds: float = 0.0, max_chars: int = 8000) -> str:
    """Return only stdout/stderr (or screen buffer) changes since the previous delta read."""
    return await runtime.wait_and_output_delta(process_id, wait_seconds=wait_seconds, max_chars=max_chars)


@SERVER.tool()
async def get_process_screen(process_id: str) -> str:
    """Render the current emulated terminal screen buffer for a PTY process."""
    return runtime.screen(process_id)


@SERVER.tool()
async def post_to_process(process_id: str, input_text: str = "", append_newline: bool = True, eof: bool = False, wait_seconds: float = 0.25) -> str:
    """Send input to a running interactive process (pipe or PTY) and return new output."""
    return await runtime.post_input(process_id, input_text=input_text, append_newline=append_newline, eof=eof, wait_seconds=wait_seconds)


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