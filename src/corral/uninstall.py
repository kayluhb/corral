"""`corral uninstall`: undo what install.sh set up, except the uv tool itself.

Safe to run again: each step only removes what is still there.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from corral import doctor, launcher, settings, store

DAEMON_EXIT_SECONDS = 5.0


def _is_corral(hook: dict) -> bool:
    return hook.get("command", "").endswith("corral-hook")


def without_hooks(data: dict) -> dict:
    """The Claude settings without corral's hooks. Drops only what that leaves empty."""
    before = data.get("hooks", {})
    hooks = {}
    for event, entries in before.items():
        kept = []
        for entry in entries:
            others = [hook for hook in entry["hooks"] if not _is_corral(hook)]
            if others or not entry["hooks"]:
                kept.append({**entry, "hooks": others})
        if kept or not entries:
            hooks[event] = kept
    result = {**data, "hooks": hooks}
    if not hooks and before:
        del result["hooks"]
    return result if hooks != before else data


def remove_hooks(path: Path) -> bool:
    try:
        data = json.loads(path.read_text())
        cleaned = without_hooks(data)
    except FileNotFoundError:
        print(f"hooks: no {path}")
        return True
    except (OSError, ValueError, AttributeError, KeyError, TypeError):  # hand-edited oddities
        print(f"hooks: can't read {path}; remove the corral-hook entries yourself")
        return False
    if cleaned == data:
        print(f"hooks: none in {path}")
        return True
    target = path.resolve()  # keep a symlink into a dotfiles folder
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(cleaned, indent=2, ensure_ascii=False) + "\n")
        shutil.copymode(target, tmp)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    print(f"hooks: removed from {path}")
    return True


def clean_iterm() -> bool:
    try:
        from corral import iterm_setup

        iterm_setup.remove()
    except (Exception, SystemExit):  # iterm2 exits when it can't connect or the script fails
        print("iTerm2: couldn't change its settings; remove the corral status bar item and")
        print("  hotkeys yourself, or run `corral uninstall` again from an iTerm2 tab")
        return False
    return True


def stop_daemon() -> bool:
    subprocess.run(["pkill", "-f", "corral.cli daemon"], capture_output=True)
    deadline = time.monotonic() + DAEMON_EXIT_SECONDS
    while doctor.daemon_process():
        if time.monotonic() > deadline:
            print("daemon: still running; stop it with pkill -9 -f 'corral.cli daemon'")
            return False
        time.sleep(0.1)
    print("daemon: stopped")
    return True


def remove_files() -> bool:
    if os.environ.get("CORRAL_STATE_DIR"):  # could be a folder that holds other things
        print(f"files: left {store.state_dir()} (CORRAL_STATE_DIR); delete it yourself")
    else:
        shutil.rmtree(store.state_dir(), ignore_errors=True)
    config = settings.path()
    config.unlink(missing_ok=True)
    if not os.environ.get("CORRAL_CONFIG"):
        try:
            config.parent.rmdir()
        except OSError:  # missing, or holds something that isn't corral's
            pass
    launcher.LOG.unlink(missing_ok=True)
    print("files: removed corral's own files")
    return True


def run() -> int:
    claude_settings = doctor.settings_path()
    # Hooks first and files last: a hook event starts the daemon and writes state.
    steps: tuple[Callable[[], bool], ...] = (
        lambda: remove_hooks(claude_settings),
        clean_iterm,
        stop_daemon,
        remove_files,
    )
    ok = all([step() for step in steps])  # a list, so one failure doesn't skip the rest
    print()
    backup = claude_settings.with_name(claude_settings.name + ".corral-bak")
    if backup.exists():
        print(f"Kept {backup}, your Claude settings from before corral.")
    print("Kept uv, fzf, iTerm2's Python API setting and the git status bar item.")
    print("To finish, run: uv tool uninstall corral")
    print("Then restart running claude sessions, so they drop the hooks.")
    return 0 if ok else 1
