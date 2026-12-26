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


def is_nested(claude: Claude, owner: state.Session | None) -> bool:
    """Whether the claude that owns the tab started this one, e.g. by running `claude -p`.

    A nested claude inherits the tab's id, so its events look like the owner's.
    """
    if owner is None or owner.claude_pid is None or claude.pid in (None, owner.claude_pid):
        return False
    return process.alive(owner.claude_pid) and process.is_ancestor(owner.claude_pid, claude.pid)


def handle(event: dict, env_value: str | None, now: float, claude: Claude = UNKNOWN) -> None:
    iterm_id = iterm_id_from_env(env_value)
    if iterm_id is None:
        return
    launcher.ensure_running()
    target = state.target_state(event)
    if target is None:
        return
    prev = store.read(iterm_id)
    if is_nested(claude, prev):
        return
    if target == state.DELETE:
        store.delete(iterm_id)
        return
    session = state.transition(prev, event, iterm_id, target, now)
    session = replace(
        session,
        claude_pid=claude.pid or session.claude_pid,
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
