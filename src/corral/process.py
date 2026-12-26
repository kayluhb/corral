"""Questions about running processes, and the claudes among them."""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

from corral.state import Session


class Process(NamedTuple):
    parent: int
    started: str  # with the pid, tells a process from a later one that got the same pid


def table() -> dict[int, Process]:
    """pid -> process, for everything running."""
    import subprocess  # here, not at the top: the hook runs on every tool use

    result = subprocess.run(
        ["/bin/ps", "-axo", "pid=,ppid=,lstart="],
        capture_output=True,
        text=True,
        check=True,
        env={"TZ": "UTC", "LC_ALL": "C"},  # so a start time always reads the same
    )
    rows = (line.split(maxsplit=2) for line in result.stdout.splitlines())
    return {int(pid): Process(int(parent), started.strip()) for pid, parent, started in rows}


def is_ancestor(pid: int, of: int, processes: dict[int, Process]) -> bool:
    """Whether pid started the process `of`, directly or through others."""
    seen = set()  # processes can come and go while ps runs, so don't trust it to be a tree
    current = processes.get(of)
    while current is not None and current.parent not in seen:
        if current.parent == pid:
            return True
        seen.add(current.parent)
        current = processes.get(current.parent)
    return False


def claude_runs(session: Session, processes: dict[int, Process]) -> bool:
    """Whether the claude recorded for the session is still running."""
    found = processes.get(session.claude_pid) if session.claude_pid is not None else None
    return found is not None and session.claude_started in ("", found.started)


def without_dead_claudes(sessions: Iterable[Session]) -> list[Session]:
    """Leave out sessions whose claude died without saying so, as in a crash.

    Keeps those with no recorded process: there is no way to tell.
    """
    sessions = list(sessions)
    if all(session.claude_pid is None for session in sessions):
        return sessions
    processes = table()
    return [s for s in sessions if s.claude_pid is None or claude_runs(s, processes)]
