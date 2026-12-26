"""Claude Code hook: record this iTerm session's claude state. Always exits 0."""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import replace
from typing import NamedTuple

from corral import launcher, process, state, store


def iterm_id_from_env(value: str | None) -> str | None:
    if not value:
        return None
    iterm_id = value.rsplit(":", 1)[-1]
    return iterm_id if store.valid_id(iterm_id) else None


class Claude(NamedTuple):
    """The claude process that ran the hook."""

    pid: int | None = None
    start_folder: str = ""


UNKNOWN = Claude()  # an older Claude Code doesn't say which process ran the hook


def claude_from_env() -> Claude:
    pid = os.environ.get("CLAUDE_PID", "")
    valid = pid.isascii() and pid.isdigit() and int(pid) > 1
    return Claude(int(pid) if valid else None, os.environ.get("CLAUDE_PROJECT_DIR", ""))


def is_intruder(
    pid: int, owner: state.Session | None, processes: dict[int, process.Process]
) -> bool:
    """Whether another claude, still running, owns the tab.

    A claude that the owner runs, e.g. `claude -p` in a script, inherits the tab's id, so its
    events look like the owner's. It can outlive the script, so its parents don't always tell.
    """
    if owner is None or owner.claude_pid == pid or not process.claude_runs(owner, processes):
        return False
    # Unless the recorded owner is itself nested in this one, which got recorded late.
    return not process.is_ancestor(pid, owner.claude_pid, processes)


def handle(event: dict, env_value: str | None, now: float, claude: Claude = UNKNOWN) -> None:
    iterm_id = iterm_id_from_env(env_value)
    if iterm_id is None:
        return
    launcher.ensure_running()
    target = state.target_state(event)
    if target is None:
        return
    prev = store.read(iterm_id)
    started = prev.claude_started if prev else ""
    known = prev is not None and prev.claude_pid == claude.pid
    if claude.pid is not None and (not known or event["hook_event_name"] == "SessionStart"):
        processes = process.table()  # slow, so not on every call
        if is_intruder(claude.pid, prev, processes):
            return
        found = processes.get(claude.pid)
        started = found.started if found else ""
    if target == state.DELETE:
        store.delete(iterm_id)
        return
    session = state.transition(prev, event, iterm_id, target, now)
    session = replace(
        session,
        claude_pid=claude.pid or session.claude_pid,
        claude_started=started,
        start_folder=claude.start_folder or session.start_folder,
    )
    if session != prev:
        store.write(session)


def _iterm_session_env() -> str | None:
    # tmux panes and editors launched from iTerm inherit a stale ITERM_SESSION_ID.
    if os.environ.get("TERM_PROGRAM") != "iTerm.app":
        return None
    return os.environ.get("ITERM_SESSION_ID")


def main() -> None:
    try:
        event = json.loads(sys.stdin.read() or "null")
        if isinstance(event, dict):
            handle(event, _iterm_session_env(), time.time(), claude_from_env())
    except Exception:
        pass
    sys.exit(0)


if __name__ == "__main__":
    main()
