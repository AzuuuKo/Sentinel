"""Interactive Linux PTY terminal session manager & command execution helper."""

from __future__ import annotations

import asyncio
import fcntl
import os
import pty
import shutil
import signal
import struct
import subprocess
import termios
from typing import Callable


def default_shell() -> str:
    shell = os.environ.get("SHELL", "")
    if shell and os.path.isfile(shell) and os.access(shell, os.X_OK):
        return shell
    for candidate in ("/bin/bash", "/usr/bin/bash", "/bin/sh"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return "/bin/sh"


class PtySession:
    """Manages an interactive pseudo-terminal child shell asynchronously."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        on_output: Callable[[bytes], None],
        on_exit: Callable[[int], None],
        cols: int = 100,
        rows: int = 30,
        cwd: str | None = None,
        command: list[str] | None = None,
    ) -> None:
        self._loop = loop
        self._on_output = on_output
        self._on_exit = on_exit
        self._cols = max(20, min(400, cols))
        self._rows = max(5, min(200, rows))
        self._cwd = cwd if (cwd and os.path.isdir(cwd)) else os.path.expanduser("~")
        self._command = command
        self.master_fd: int | None = None
        self.pid: int | None = None
        self.closed = False
        self.shell_name = command[0] if command else default_shell()

    def start(self) -> None:
        master_fd, slave_fd = pty.openpty()

        # Apply initial window size
        winsize = struct.pack("HHHH", self._rows, self._cols, 0, 0)
        fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, winsize)

        env = os.environ.copy()
        env["TERM"] = "xterm-256color"
        env["COLORTERM"] = "truecolor"
        env["COLUMNS"] = str(self._cols)
        env["LINES"] = str(self._rows)
        env.setdefault("LANG", "C.UTF-8")

        cmd = self._command if self._command else [self.shell_name]

        def _preexec() -> None:
            os.setsid()
            fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)

        proc = subprocess.Popen(
            cmd,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            cwd=self._cwd,
            env=env,
            preexec_fn=_preexec,
            close_fds=True,
        )
        os.close(slave_fd)

        # Make master_fd non-blocking
        flags = fcntl.fcntl(master_fd, fcntl.F_GETFL)
        fcntl.fcntl(master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

        self.master_fd = master_fd
        self.pid = proc.pid
        self._proc = proc
        self._loop.add_reader(master_fd, self._handle_read)

    def _handle_read(self) -> None:
        if self.master_fd is None or self.closed:
            return
        try:
            data = os.read(self.master_fd, 8192)
            if not data:
                self._finish()
                return
            self._on_output(data)
        except BlockingIOError:
            return
        except OSError:
            self._finish()

    def write(self, data: bytes) -> None:
        if self.master_fd is None or self.closed:
            return
        try:
            os.write(self.master_fd, data)
        except OSError:
            self._finish()

    def resize(self, cols: int, rows: int) -> None:
        self._cols = max(20, min(400, cols))
        self._rows = max(5, min(200, rows))
        if self.master_fd is None or self.closed:
            return
        try:
            winsize = struct.pack("HHHH", self._rows, self._cols, 0, 0)
            fcntl.ioctl(self.master_fd, termios.TIOCSWINSZ, winsize)
            if self.pid:
                os.killpg(os.getpgid(self.pid), signal.SIGWINCH)
        except OSError:
            pass

    def _finish(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self.master_fd is not None:
            try:
                self._loop.remove_reader(self.master_fd)
            except Exception:
                pass
            try:
                os.close(self.master_fd)
            except OSError:
                pass
            self.master_fd = None

        code = 0
        if hasattr(self, "_proc"):
            try:
                code = self._proc.poll()
                if code is None:
                    self._proc.terminate()
                    code = self._proc.wait(timeout=1)
            except Exception:
                code = -1
        self._on_exit(code if code is not None else 0)

    def close(self) -> None:
        if self.closed:
            return
        if self.pid:
            try:
                os.killpg(os.getpgid(self.pid), signal.SIGHUP)
            except OSError:
                pass
        self._finish()


async def run_one_shot_command(
    command: str,
    cwd: str | None = None,
    timeout: float = 20.0,
) -> dict[str, object]:
    """Execute a single shell command asynchronously and return output + exit code."""
    work_dir = cwd if (cwd and os.path.isdir(cwd)) else os.path.expanduser("~")
    shell = shutil.which("bash") or "/bin/sh"
    env = os.environ.copy()
    env["TERM"] = "xterm-256color"
    proc = await asyncio.create_subprocess_exec(
        shell, "-lc", command,
        cwd=work_dir,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return {
            "ok": True,
            "exit_code": proc.returncode,
            "stdout": stdout.decode("utf-8", errors="replace"),
            "stderr": stderr.decode("utf-8", errors="replace"),
            "cwd": work_dir,
        }
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return {
            "ok": False,
            "exit_code": 124,
            "stdout": "",
            "stderr": f"Command timed out after {timeout:.0f}s",
            "cwd": work_dir,
        }
