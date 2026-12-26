"""Questions about running processes, by pid."""

from __future__ import annotations

import os


def alive(pid: int) -> bool:
    """Whether pid is a running process of yours."""
    try:
        os.kill(pid, 0)
    except OSError:  # gone, or another user's, so not a claude of yours
        return False
    return True


def is_ancestor(pid: int, of: int) -> bool:
    """Whether pid started the process `of`, directly or through others."""
    parents = _parents()
    seen = {of}  # processes can come and go while ps runs, so don't trust it to be a tree
    current = parents.get(of)
    while current is not None and current not in seen:
        if current == pid:
            return True
        seen.add(current)
        current = parents.get(current)
    return False


def _parents() -> dict[int, int]:
    """pid -> its parent's pid, for every process."""
    import subprocess  # here, not at the top: the hook runs on every tool use

    result = subprocess.run(
        ["/bin/ps", "-axo", "pid=,ppid="], capture_output=True, text=True, check=True
    )
    rows = (line.split() for line in result.stdout.splitlines())
    return {int(pid): int(parent) for pid, parent in rows}
