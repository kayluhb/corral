import json
import os
import subprocess
import sys
from dataclasses import replace

import pytest

from corral import hook, process, store
from corral.state import DONE, IDLE, WAITING, WORKING

ITERM = "w0t1p0:0F3A-99"


@pytest.fixture(autouse=True)
def tmp_state(tmp_path, monkeypatch):
    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    return tmp_path / "state"


def ev(name, **extra):
    return {"hook_event_name": name, "session_id": "c1", "cwd": "/x/proj", **extra}


def test_iterm_id_from_env():
    assert hook.iterm_id_from_env(ITERM) == "0F3A-99"
    assert hook.iterm_id_from_env("0F3A-99") == "0F3A-99"
    assert hook.iterm_id_from_env(None) is None
    assert hook.iterm_id_from_env("") is None
    assert hook.iterm_id_from_env("w0:../../etc") is None


def test_full_lifecycle():
    hook.handle(ev("SessionStart"), ITERM, 1.0)
    assert store.read("0F3A-99").state == IDLE
    hook.handle(ev("UserPromptSubmit", prompt="go"), ITERM, 2.0)
    assert store.read("0F3A-99").state == WORKING
    hook.handle(ev("Stop"), ITERM, 3.0)
    assert store.read("0F3A-99").state == DONE
    hook.handle(ev("SessionEnd"), ITERM, 4.0)
    assert store.read("0F3A-99") is None


def test_unchanged_state_does_not_rewrite(tmp_state):
    hook.handle(ev("UserPromptSubmit", prompt="go"), ITERM, 2.0)
    path = tmp_state / "0F3A-99.json"
    before = path.stat().st_mtime_ns
    os.utime(path, ns=(before - 10_000_000, before - 10_000_000))
    stamped = path.stat().st_mtime_ns
    hook.handle(ev("PostToolUse"), ITERM, 3.0)
    assert path.stat().st_mtime_ns == stamped


def test_no_iterm_env_is_noop(tmp_state):
    hook.handle(ev("SessionStart"), None, 1.0)
    assert not tmp_state.exists()


def test_ignored_event_is_noop(tmp_state):
    hook.handle(ev("PreCompact"), ITERM, 1.0)
    assert not tmp_state.exists()


def iterm_env(**extra):
    return {**os.environ, "TERM_PROGRAM": "iTerm.app", "ITERM_SESSION_ID": ITERM, **extra}


def run_hook(stdin, env):
    return subprocess.run(
        [sys.executable, "-m", "corral.hook"],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
    )


@pytest.mark.parametrize("stdin", ["", "not json", "[1,2]", "null"])
def test_main_survives_bad_stdin(stdin, tmp_state):
    r = run_hook(stdin, iterm_env())
    assert r.returncode == 0
    assert r.stdout == ""
    assert not tmp_state.exists()


def test_main_end_to_end(tmp_state):
    r = run_hook(json.dumps(ev("UserPromptSubmit", prompt="hello")), iterm_env())
    assert r.returncode == 0 and r.stdout == ""
    data = json.loads((tmp_state / "0F3A-99.json").read_text())
    assert data["state"] == WORKING and data["last_prompt"] == "hello"


def test_main_outside_iterm(tmp_state):
    env = {k: v for k, v in os.environ.items() if k != "ITERM_SESSION_ID"}
    r = run_hook(json.dumps(ev("SessionStart")), env)
    assert r.returncode == 0
    assert not tmp_state.exists()


@pytest.mark.parametrize("term_program", ["tmux", "vscode", ""])
def test_main_ignores_inherited_iterm_id_in_other_terminals(term_program, tmp_state):
    r = run_hook(json.dumps(ev("SessionStart")), iterm_env(TERM_PROGRAM=term_program))
    assert r.returncode == 0
    assert not tmp_state.exists()


def test_idle_prompt_clears_interrupted_working():
    hook.handle(ev("UserPromptSubmit", prompt="go"), ITERM, 1.0)
    hook.handle(ev("Notification", notification_type="idle_prompt"), ITERM, 70.0)
    assert store.read("0F3A-99").state == IDLE


def test_denied_permission_prompt_clears_waiting():
    hook.handle(ev("PermissionRequest"), ITERM, 1.0)
    denied = ev("Interrupt", source="user", reason="permission_denied", via="terminal")
    hook.handle(denied, ITERM, 2.0)
    assert store.read("0F3A-99").state == IDLE


def test_denied_subagent_permission_prompt_clears_waiting():
    hook.handle(ev("PermissionRequest", agent_id="sub1"), ITERM, 1.0)
    hook.handle(ev("Interrupt", source="user", reason="permission_denied"), ITERM, 2.0)
    assert store.read("0F3A-99").state == IDLE


def test_subagent_post_tool_use_keeps_main_session_waiting():
    hook.handle(ev("PermissionRequest"), ITERM, 1.0)
    hook.handle(ev("PostToolUse", agent_id="sub1"), ITERM, 2.0)
    assert store.read("0F3A-99").state == WAITING
    hook.handle(ev("PostToolUse"), ITERM, 3.0)  # you answered; the main agent's tool ran
    assert store.read("0F3A-99").state == WORKING


def test_subagent_clears_its_own_permission_prompt():
    hook.handle(ev("PermissionRequest", agent_id="sub1"), ITERM, 1.0)
    assert store.read("0F3A-99").state == WAITING
    hook.handle(ev("PostToolUse", agent_id="sub1"), ITERM, 2.0)  # you answered the subagent
    assert store.read("0F3A-99").state == WORKING


OWNER, CHILD, NEXT = 100, 200, 300
RUNNING = {OWNER: "t1", CHILD: "t2", NEXT: "t3"}


def claude(pid, interactive=True):
    return hook.Claude(pid, "/x/proj", interactive)


@pytest.fixture
def running(monkeypatch):
    processes = dict(RUNNING)
    monkeypatch.setattr(process, "start_times", lambda: processes)
    return processes


@pytest.mark.parametrize("owner_interactive", [True, False])
@pytest.mark.parametrize("source", ["startup", "resume"])
def test_claude_p_does_not_take_over_a_running_claudes_tab(source, owner_interactive, running):
    owner = claude(OWNER, owner_interactive)
    hook.handle(ev("UserPromptSubmit", prompt="go"), ITERM, 1.0, owner)
    before = store.read("0F3A-99")
    other, child = {"session_id": "other"}, claude(CHILD, interactive=False)
    hook.handle(ev("SessionStart", source=source) | other, ITERM, 2.0, child)
    hook.handle(ev("Stop") | other, ITERM, 3.0, child)
    hook.handle(ev("SessionEnd") | other, ITERM, 4.0, child)
    assert store.read("0F3A-99") == before


def test_interactive_claude_takes_the_tab_from_a_claude_p_left_behind(running):
    # The child outlives the claude that ran it, and claims the tab that one left.
    child = claude(CHILD, interactive=False)
    hook.handle(ev("SessionStart"), ITERM, 1.0, claude(OWNER))
    hook.handle(ev("SessionEnd"), ITERM, 2.0, claude(OWNER))
    hook.handle(ev("PostToolUse", session_id="child"), ITERM, 3.0, child)
    hook.handle(ev("SessionStart", session_id="next"), ITERM, 4.0, claude(NEXT))
    hook.handle(ev("SessionEnd", session_id="child"), ITERM, 5.0, child)
    s = store.read("0F3A-99")
    assert (s.claude_session_id, s.claude_pid, s.claude_started) == ("next", NEXT, "t3")


def test_claude_gets_its_tab_back_when_a_child_claims_it_during_clear(running):
    child = claude(CHILD, interactive=False)
    hook.handle(ev("SessionStart"), ITERM, 1.0, claude(OWNER))
    hook.handle(ev("SessionEnd", reason="clear"), ITERM, 2.0, claude(OWNER))
    hook.handle(ev("PostToolUse", session_id="child"), ITERM, 3.0, child)
    cleared = ev("SessionStart", session_id="c2", source="clear")
    hook.handle(cleared, ITERM, 4.0, claude(OWNER))
    assert store.read("0F3A-99").claude_session_id == "c2"


@pytest.mark.parametrize("reused_by", [None, "after the reboot"])
def test_claude_p_replaces_a_claude_that_died_without_session_end(reused_by, running):
    hook.handle(ev("SessionStart"), ITERM, 1.0, claude(OWNER))
    del running[OWNER]
    running.update({OWNER: reused_by} if reused_by else {})
    hook.handle(ev("SessionStart", session_id="c2"), ITERM, 2.0, claude(NEXT, interactive=False))
    s = store.read("0F3A-99")
    assert (s.claude_session_id, s.claude_pid, s.claude_started) == ("c2", NEXT, "t3")


def test_new_claude_with_a_dead_ones_pid_records_its_own_start(running):
    hook.handle(ev("SessionStart"), ITERM, 1.0, claude(OWNER))
    running[OWNER] = "after the reboot"
    hook.handle(ev("SessionStart"), ITERM, 2.0, claude(OWNER))
    assert store.read("0F3A-99").claude_started == "after the reboot"


def test_missing_start_time_is_filled_in_by_the_next_event(running):
    # Recorded by the corral version that saved only the pid.
    hook.handle(ev("UserPromptSubmit", prompt="go"), ITERM, 1.0, claude(OWNER))
    store.write(replace(store.read("0F3A-99"), claude_started=""))
    hook.handle(ev("PostToolUse"), ITERM, 2.0, claude(OWNER))
    assert store.read("0F3A-99").claude_started == "t1"


def test_session_is_recorded_when_ps_fails(monkeypatch):
    def fail():
        raise OSError("ps failed")

    monkeypatch.setattr(process, "start_times", fail)
    hook.handle(ev("SessionStart"), ITERM, 1.0, claude(OWNER))
    s = store.read("0F3A-99")
    assert (s.claude_pid, s.claude_started) == (OWNER, "")


@pytest.mark.parametrize("source", ["clear", "resume", "compact"])
def test_same_claude_can_change_session(source, running):
    hook.handle(ev("SessionStart"), ITERM, 1.0, claude(OWNER))
    change = ev("SessionStart", source=source, session_id="c2")
    hook.handle(change, ITERM, 2.0, claude(OWNER))
    assert store.read("0F3A-99").claude_session_id == "c2"


def test_start_folder_stays_when_claude_changes_folder():
    hook.handle(ev("SessionStart"), ITERM, 1.0, claude(OWNER))
    hook.handle(ev("PostToolUse") | {"cwd": "/x/proj/pkg"}, ITERM, 2.0, claude(OWNER))
    s = store.read("0F3A-99")
    assert (s.cwd, s.start_folder) == ("/x/proj/pkg", "/x/proj")


@pytest.mark.parametrize("value", ["", "abc", "-1", "0", "1"])
def test_claude_from_env_ignores_a_bad_pid(value, monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", value)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/x/proj")
    claude = hook.claude_from_env()
    assert (claude.pid, claude.start_folder) == (None, "/x/proj")


@pytest.mark.parametrize(
    ("entrypoint", "interactive"), [("cli", True), ("sdk-cli", False), ("", False)]
)
def test_claude_from_env_tells_interactive_from_claude_p(entrypoint, interactive, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", entrypoint)
    assert hook.claude_from_env().interactive is interactive


def test_claude_from_env_without_claudes_variables(monkeypatch):
    monkeypatch.delenv("CLAUDE_PID", raising=False)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    assert hook.claude_from_env() == hook.Claude(None, "")


def test_main_records_the_claude_that_ran_it(tmp_state):
    env = iterm_env(CLAUDE_PID="4242", CLAUDE_PROJECT_DIR="/x/start")
    run_hook(json.dumps(ev("SessionStart")), env)
    s = store.read("0F3A-99")
    assert (s.claude_pid, s.start_folder) == (4242, "/x/start")


def run_hook_from_a_child(event):
    """Run the hook as a claude that this process started would."""
    script = 'export CLAUDE_PID=$$ CLAUDE_CODE_ENTRYPOINT=sdk-cli; "$0" -m corral.hook; true'
    argv = ["/bin/sh", "-c", script, sys.executable]
    subprocess.run(argv, input=json.dumps(event), text=True, env=iterm_env(), check=True)


def test_main_records_a_claude_in_a_tab_nobody_owns():
    run_hook_from_a_child(ev("SessionStart", session_id="child"))
    s = store.read("0F3A-99")
    assert s.claude_session_id == "child"
    assert s.claude_started


def test_main_ignores_a_claude_started_by_the_tabs_own():
    run_hook(json.dumps(ev("SessionStart")), iterm_env(CLAUDE_PID=str(os.getpid())))
    before = store.read("0F3A-99")
    run_hook_from_a_child(ev("SessionStart", session_id="child"))
    assert before.claude_session_id == "c1"
    assert store.read("0F3A-99") == before


def test_unchanged_call_skips_modules_only_some_calls_need():
    # The hook runs on every tool use; these imports cost ~7ms and only matter when
    # the daemon must start (subprocess) or the state changes (tempfile).
    # Listing processes needs subprocess too, so the same claude must not cause it.
    me = hook.Claude(os.getpid())
    hook.handle(ev("UserPromptSubmit", prompt="go"), ITERM, 2.0, me)
    code = (
        "import sys; from corral import hook, launcher\n"
        "launcher.running()\n"
        f"hook.handle({ev('PostToolUse')!r}, {ITERM!r}, 3.0, hook.{me!r})\n"
        "print(sorted({'subprocess', 'tempfile'} & set(sys.modules)))"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert r.stdout.strip() == "[]"
