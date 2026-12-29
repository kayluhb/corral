"""Which recorded claudes are still running."""

from __future__ import annotations

from collections.abc import Iterable

from corral.state import Session


def start_times() -> dict[int, str]:
    """pid -> when it started, for everything running. Raises OSError if ps fails.

    The start time tells a process from a later one that got the same pid.
    """
    import subprocess  # here, not at the top: the hook runs on every tool use

    try:
        result = subprocess.run(
            ["/bin/ps", "-axo", "pid=,lstart="],
            capture_output=True,
            text=True,
            check=True,
            env={"TZ": "UTC", "LC_ALL": "C"},  # so a start time always reads the same
        )
    except subprocess.CalledProcessError as exc:
        raise OSError(f"ps failed: {exc.stderr.strip()}") from exc
    rows = (line.split(maxsplit=1) for line in result.stdout.splitlines())
    return {int(pid): started.strip() for pid, started in rows}


def claude_runs(session: Session, started: dict[int, str]) -> bool:
    """Whether the claude recorded for the session is among the processes in started."""
    if session.claude_pid not in started:
        return False
    return session.claude_started in ("", started[session.claude_pid])


def without_dead_claudes(sessions: Iterable[Session]) -> list[Session]:
    """Leave out sessions whose claude died without saying so, as in a crash.

    Keeps those with no recorded process: there is no way to tell.
    """
    sessions = list(sessions)
    if all(session.claude_pid is None for session in sessions):
        return sessions
    started = start_times()
    return [
        session
        for session in sessions
        if session.claude_pid is None or claude_runs(session, started)
    ]
