"""End a process geno started when that geno process is gone.

``geno`` enforces its children's timeouts, but a ``geno`` that is killed
cannot, and an orphan that loops would then run forever. The sandbox worker,
whose script cannot import this module, has its own copy of the request in
``sandbox._bind_lifetime_to_parent``.

Run as a script (POSIX only), ``_parent_death.py PARENT_PID COMMAND...``
becomes COMMAND with the same pid, bound to PARENT_PID. Its standard input
must be a pipe that only the parent writes to and closes once it has reaped
COMMAND, which itself reads ``/dev/null``.
"""

from __future__ import annotations

import os
import signal
import stat
import sys

_PR_SET_PDEATHSIG = 1


def end_with_parent(parent_pid: int) -> bool:
    """Ask the kernel to kill this process when its parent *parent_pid* ends.

    The parent's end is that of the thread that started this process, which
    therefore has to wait for it. The request survives ``exec``, except of a
    file for which :func:`_drops_the_request` is true. Returns ``False`` where
    there is none to make: only Linux has it.
    """
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes

        prctl = ctypes.CDLL(None).prctl
        if prctl(_PR_SET_PDEATHSIG, int(signal.SIGKILL), 0, 0, 0) != 0:
            return False
    except (ImportError, OSError, AttributeError):
        return False
    if os.getppid() != parent_pid:
        os._exit(1)  # The parent was gone before the request above.
    return True


def _drops_the_request(command: str) -> bool:
    """Whether the kernel clears the request when *command* is executed.

    It does for a set-user-ID or set-group-ID file and for one that has file
    capabilities, such as a ``node`` allowed to listen on a low port.
    """
    if not sys.platform.startswith("linux"):
        return False  # There was no request.
    for directory in os.get_exec_path():
        path = os.path.join(directory, command)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            if os.stat(path).st_mode & (stat.S_ISUID | stat.S_ISGID):
                return True
            try:
                return bool(os.getxattr(path, "security.capability"))
            except OSError:
                return False
    return False


def _kill_when_stdin_closes(pid: int) -> None:
    """Kill *pid*, this process's parent, if it is alive when stdin ends."""
    try:
        os.setsid()  # A Ctrl-C meant for the command must not end the watch.
        while os.read(0, 1):
            pass
        if os.getppid() == pid:
            os.kill(pid, signal.SIGKILL)
    finally:
        os._exit(0)


def _main() -> None:
    parent_pid, command = int(sys.argv[1]), sys.argv[2:]
    if not end_with_parent(parent_pid) or _drops_the_request(command[0]):
        pid = os.getpid()
        if os.fork() == 0:
            _kill_when_stdin_closes(pid)
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
    os.execvp(command[0], command)  # noqa: S606 - no shell, the caller's argv


if __name__ == "__main__":
    _main()
