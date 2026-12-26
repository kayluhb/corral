import os
import shlex
import subprocess
from typing import ClassVar

import pytest

from corral import process, restore, store
from corral.state import IDLE, WORKING, Session


def mk(claude_id, cwd="/p/proj", prompt="", iterm_id=None):
    return Session(iterm_id or f"T-{claude_id}", claude_id, cwd, WORKING, 1.0, prompt)


def entry(cwd, last_seen, order=0, prompt="", window="W", tab="", folder=None):
    return {
        "cwd": cwd,
        "folder": cwd if folder is None else folder,
        "tab": tab,
        "last_prompt": prompt,
        "order": order,
        "window": window,
        "last_seen": last_seen,
    }


def test_record_stamps_live_sessions_in_order():
    live = [mk("a", "/p/x", "hi"), mk("b", "/p/y")]
    history = restore.record({}, live, now=100.0, windows={"T-a": "W1", "T-b": "W2"})
    assert history == {
        "a": entry("/p/x", 100.0, 0, "hi", "W1", "T-a"),
        "b": entry("/p/y", 100.0, 1, window="W2", tab="T-b"),
    }


def test_record_keeps_gone_sessions_and_skips_ones_without_claude_id():
    history = restore.record({"old": entry("/p/z", 50.0)}, [mk("")], now=100.0, windows={})
    assert history == {"old": entry("/p/z", 50.0)}


def test_record_forgets_sessions_older_than_a_week():
    week = 7 * 24 * 3600
    history = restore.record({"old": entry("/p/z", 1.0)}, [], 1.0 + week + 1, {})
    assert history == {}


def test_last_batch_is_what_stopped_together_most_recently():
    history = {
        "closed-earlier": entry("/p/a", 100.0, 0),
        "q2": entry("/p/c", 1000.0, 2),
        "q1": entry("/p/b", 995.0, 1),
        "still-running": entry("/p/d", 1000.0, 0),
    }
    batch = restore.last_batch(history, running={"still-running"})
    assert [claude_id for claude_id, _ in batch] == ["q1", "q2"]


def test_record_keeps_the_start_folder_apart_from_the_current_one():
    s = mk("a", "/p/x/pkg")
    s.start_folder = "/p/x"
    history = restore.record({}, [s], now=1.0, windows={})
    assert (history["a"]["cwd"], history["a"]["folder"]) == ("/p/x/pkg", "/p/x")


def test_last_batch_reopens_only_the_newest_session_of_a_tab():
    history = {
        "cleared": entry("/p/a", 990.0, tab="T"),
        "current": entry("/p/a", 1000.0, tab="T"),
        "neighbour": entry("/p/b", 1000.0, 1, tab="U"),
    }
    batch = restore.last_batch(history, running=set())
    assert [k for k, _ in batch] == ["current", "neighbour"]


def test_last_batch_skips_a_session_its_tab_has_moved_on_from():
    history = {
        "cleared": entry("/p/a", 990.0, tab="T"),
        "running": entry("/p/a", 1000.0, tab="T"),
    }
    assert restore.last_batch(history, running={"running"}) == []


def test_last_batch_keeps_entries_from_before_tabs_were_recorded():
    old = {"cwd": "/p", "last_prompt": "", "order": 0, "last_seen": 1.0}
    batch = restore.last_batch({"x": old, "y": {**old, "order": 1}}, running=set())
    assert [k for k, _ in batch] == ["x", "y"]


def test_last_batch_empty_when_nothing_to_restore():
    assert restore.last_batch({}, running=set()) == []
    assert restore.last_batch({"a": entry("/p/a", 1.0)}, running={"a"}) == []


def test_resume_command_quotes_paths():
    cmd = restore.resume_command("abc-123", "/p/my project")
    assert cmd == "cd '/p/my project' && claude --resume abc-123"


def test_tab_command_runs_resume_in_a_login_shell_then_stays_open():
    cmd = restore.tab_command("abc-123", "/p/my project", "/bin/zsh")
    assert shlex.split(cmd) == [
        "/bin/zsh",
        "-lic",
        "cd '/p/my project' && claude --resume abc-123; exec /bin/zsh -l",
    ]


def test_resume_command_reads_a_folder_with_a_backslash_from_a_file(tmp_path, monkeypatch):
    # iTerm rewrites backslashes in a tab's command.
    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    cmd = restore.resume_command("abc-123", "/p/back\\slash")
    assert "\\" not in cmd and "slash" not in cmd
    [folder_file] = (tmp_path / "state").glob("text-*")
    assert folder_file.read_text() == "/p/back\\slash"
    quoted = shlex.quote(str(folder_file))
    assert cmd == f'cd "$(cat {quoted}; rm -f {quoted})" && claude --resume abc-123'


def test_read_once_expands_to_the_text_and_deletes_the_file(tmp_path, monkeypatch):
    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    path = restore.text_file("/p/back\\slash and space")
    word = restore.read_once(path)
    out = subprocess.run(["/bin/sh", "-c", f"printf %s {word}"], capture_output=True, text=True)
    assert out.stdout == "/p/back\\slash and space"
    assert not path.exists()


def test_history_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    assert restore.load() == {}
    restore.save({"a": entry("/p/x", 1.0)})
    assert restore.load() == {"a": entry("/p/x", 1.0)}


def test_load_tolerates_a_corrupt_file(tmp_path, monkeypatch):
    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    restore.save({})
    restore.history_path().write_text("not json")
    assert restore.load() == {}


def unreadable_copies():
    return sorted(restore.history_path().parent.glob(f"{restore.UNREADABLE_PREFIX}*"))


@pytest.mark.parametrize("body", ["not json", "[1]", "\udcff"])
def test_load_keeps_a_copy_of_an_unreadable_file(body, tmp_path, monkeypatch):
    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    restore.save({})
    raw = body.encode("utf-8", "surrogateescape")
    restore.history_path().write_bytes(raw)
    assert restore.load() == {}
    restore.save({"a": entry("/p/x", 1.0)})
    assert [p.read_bytes() for p in unreadable_copies()] == [raw]
    assert set(restore.load()) == {"a"}


@pytest.mark.parametrize(
    "bad",
    [7, {}, {**entry("/p", 1.0), "last_seen": "1"}, {**entry("/p", 1.0), "tab": 7}],
)
def test_load_keeps_good_entries_and_a_copy_when_some_are_bad(bad, tmp_path, monkeypatch):
    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    good = entry("/p/x", 1.0)
    restore.save({"good": good, "bad": bad})
    assert restore.load() == {"good": good}
    assert len(unreadable_copies()) == 1
    assert restore.load() == {"good": good}  # the good ones stay for the next reader


def test_load_keeps_only_the_newest_unreadable_copies(tmp_path, monkeypatch):
    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    restore.save({})
    bodies = [f"bad {n}" for n in range(restore.KEEP_UNREADABLE + 2)]
    for body in bodies:
        restore.history_path().write_text(body)
        restore.load()
    kept = [p.read_text() for p in unreadable_copies()]
    assert kept == bodies[-restore.KEEP_UNREADABLE :]


def test_save_reaches_the_disk_before_replacing_the_old_file(tmp_path, monkeypatch):
    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    steps = []
    fsync, replace = os.fsync, os.replace
    monkeypatch.setattr(restore.os, "fsync", lambda fd: (steps.append("fsync"), fsync(fd)))
    monkeypatch.setattr(
        restore.os, "replace", lambda a, b: (steps.append("replace"), replace(a, b))
    )
    restore.save({})
    assert steps == ["fsync", "replace"]


@pytest.mark.parametrize(
    ("pid", "alive", "running"),
    [(None, False, True), (42, True, True), (42, False, False)],
)
def test_running_ids_leaves_out_claudes_that_died(pid, alive, running, tmp_path, monkeypatch):
    # After a crash nothing removes the state files. None: recorded by an older corral.
    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    s = mk("a")
    s.claude_pid = pid
    store.write(s)
    monkeypatch.setattr(process, "alive", lambda _: alive)
    assert restore.running_ids() == ({"a"} if running else set())


def test_restore_reopens_sessions_left_over_from_a_crash(tmp_path, monkeypatch):
    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    restore.save({"a": entry("/p/a", 100.0)})
    s = mk("a")
    s.claude_pid = 42
    store.write(s)
    monkeypatch.setattr(process, "alive", lambda _: False)
    monkeypatch.setattr("builtins.input", lambda *_: "y")
    opened = []
    monkeypatch.setattr(restore, "open_windows", opened.append)
    assert restore.run() == 0
    assert [[k for k, _ in w] for w in opened[0]] == [["a"]]


def test_restore_says_nothing_to_restore_when_a_tab_moved_on(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    restore.save({"old": entry("/p", 90.0, tab="T"), "now": entry("/p", 100.0, tab="T")})
    store.write(mk("now"))
    monkeypatch.setattr("builtins.input", lambda *_: (_ for _ in ()).throw(AssertionError))
    assert restore.run() == 0
    assert "Nothing to restore." in capsys.readouterr().out


def test_idle_sessions_count_as_open():
    s = mk("a")
    s.state = IDLE
    assert "a" in restore.record({}, [s], now=1.0, windows={})


def test_by_window_keeps_windows_apart_in_tab_order():
    chosen = [
        ("b2", entry("/p", 1.0, 3, window="B")),
        ("a1", entry("/p", 1.0, 0, window="A")),
        ("b1", entry("/p", 1.0, 2, window="B")),
        ("a2", entry("/p", 1.0, 1, window="A")),
    ]
    windows = restore.by_window(chosen)
    assert [[k for k, _ in w] for w in windows] == [["a1", "a2"], ["b1", "b2"]]


def test_by_window_puts_entries_from_before_windows_were_recorded_together():
    old = {"cwd": "/p", "last_prompt": "", "order": 0, "last_seen": 1.0}
    windows = restore.by_window([("x", old), ("y", {**old, "order": 1})])
    assert [[k for k, _ in w] for w in windows] == [["x", "y"]]


def test_by_window_puts_unknown_windows_with_old_entries():
    old = {"cwd": "/p", "last_prompt": "", "order": 0, "last_seen": 1.0}
    chosen = [("x", old), ("y", entry("/p", 1.0, 1, window="")), ("z", entry("/p", 1.0, 2))]
    windows = restore.by_window(chosen)
    assert [[k for k, _ in w] for w in windows] == [["x", "y"], ["z"]]


def test_stopped_newest_first_skips_running_and_week_old_sessions():
    week = 7 * 24 * 3600
    history = {
        "older": entry("/p", 500.0),
        "newer": entry("/p", 900.0),
        "running": entry("/p", 1000.0),
        "ancient": entry("/p", 1000.0 - week - 1),
    }
    stopped = restore.stopped_newest_first(history, {"running"}, now=1000.0)
    assert [k for k, _ in stopped] == ["newer", "older"]


def test_format_line_is_tab_delimited_with_id_first():
    line = restore.format_line("abc", entry("/p/corral", 40.0, prompt="fix\tthe\nbug"), now=160.0)
    assert line.split("\t")[0] == "abc"
    assert line.count("\t") == 1 and "\n" not in line
    assert "corral" in line and "2m" in line and "fix the bug" in line


def test_parse_choices_keeps_only_known_ids():
    history = {"a": entry("/p/a", 1.0), "b": entry("/p/b", 1.0)}
    chosen = restore.parse_choices("b\tjunk\nnope\tjunk\na\tjunk\n", history)
    assert [k for k, _ in chosen] == ["b", "a"]


def test_pick_opens_what_you_choose_without_asking(tmp_path, monkeypatch):
    from corral import pick

    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    now = restore.time.time()
    restore.save({"a": entry("/p/a", now - 60, window="A"), "b": entry("/p/b", now, 1, window="B")})
    monkeypatch.setattr(pick, "_fzf", lambda: "fzf")
    calls = fake_fzf(monkeypatch, returncode=0, stdout="b\tb ...\n")
    monkeypatch.setattr("builtins.input", lambda *_: (_ for _ in ()).throw(AssertionError))
    opened = []
    monkeypatch.setattr(restore, "open_windows", opened.append)
    assert restore.run(choose_from_history=True) == 0
    assert [[k for k, _ in w] for w in opened[0]] == [["b"]]
    argv, offered = calls[0]
    assert "--multi" in argv
    assert [line.split("\t")[0] for line in offered.splitlines()] == ["b", "a"]


def fake_fzf(monkeypatch, returncode, stdout):
    calls = []

    def run(argv, input, **_):
        calls.append((argv, input))
        return type("Result", (), {"returncode": returncode, "stdout": stdout})()

    monkeypatch.setattr(restore.subprocess, "run", run)
    return calls


def test_pick_cancelled_opens_nothing(tmp_path, monkeypatch):
    from corral import pick

    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    restore.save({"a": entry("/p/a", restore.time.time())})
    monkeypatch.setattr(pick, "_fzf", lambda: "fzf")
    fake_fzf(monkeypatch, returncode=130, stdout="")
    opened = []
    monkeypatch.setattr(restore, "open_windows", opened.append)
    assert restore.run(choose_from_history=True) == 0
    assert opened == []


def test_pick_with_only_week_old_history_skips_fzf(tmp_path, monkeypatch, capsys):
    from corral import pick

    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    restore.save({"a": entry("/p/a", restore.time.time() - restore.KEEP_SECONDS - 1)})
    monkeypatch.setattr(pick, "_fzf", lambda: "fzf")
    calls = fake_fzf(monkeypatch, returncode=0, stdout="")
    assert restore.run(choose_from_history=True) == 0
    assert calls == []
    assert "Nothing to restore." in capsys.readouterr().out


def test_pick_without_fzf_fails(tmp_path, monkeypatch, capsys):
    from corral import pick

    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    restore.save({"a": entry("/p/a", restore.time.time())})
    monkeypatch.setattr(pick, "_fzf", lambda: None)
    assert restore.run(choose_from_history=True) == 1
    assert "fzf not found" in capsys.readouterr().out


def test_restore_opens_one_window_per_old_window(tmp_path, monkeypatch):
    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    restore.save(
        {"a": entry("/p/a", 100.0, 0, window="A"), "b": entry("/p/b", 100.0, 1, window="B")}
    )
    monkeypatch.setattr("builtins.input", lambda *_: "y")
    opened = []
    monkeypatch.setattr(restore, "open_windows", opened.append)
    assert restore.run() == 0
    assert [[k for k, _ in w] for w in opened[0]] == [["a"], ["b"]]


def test_restore_says_so_when_iterm_is_unreachable(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    restore.save({"a": entry("/p/a", 100.0)})
    monkeypatch.setattr("builtins.input", lambda *_: "y")

    def refuse(windows):
        raise SystemExit(1)  # what iterm2.run_until_complete does on ConnectionRefusedError

    monkeypatch.setattr(restore, "open_windows", refuse)
    assert restore.run() == 1
    assert "couldn't reach iTerm" in capsys.readouterr().out


def test_restore_says_how_far_it_got_when_iterm_fails_partway(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CORRAL_STATE_DIR", str(tmp_path / "state"))
    restore.save(
        {"a": entry("/p/a", 100.0, 0, window="A"), "b": entry("/p/b", 100.0, 1, window="B")}
    )
    monkeypatch.setattr("builtins.input", lambda *_: "y")

    def fail_after_one(windows):
        raise restore.PartialRestore(1, 1) from OSError("connection lost")

    monkeypatch.setattr(restore, "open_windows", fail_after_one)
    assert restore.run() == 1
    out = capsys.readouterr().out
    assert "reopened 1 of 2 sessions (1 of 2 windows), then iTerm failed: connection lost" in out
    assert "couldn't reach iTerm" not in out


TWO_WINDOWS = [
    [("a1", entry("/p", 1.0)), ("a2", entry("/p", 1.0, 1))],
    [("b1", entry("/p", 1.0, 2))],
]


class FakeSession:
    """Holds the profile values set on it; raises error instead when given one."""

    def __init__(self, error=None):
        self.error = error
        self.values = {}

    async def async_set_profile_properties(self, profile):
        if self.error:
            raise self.error
        self.values.update(profile.values)


class FakeTab:
    opened: ClassVar[dict] = {}  # by command

    def __init__(self, command):
        self.current_session = FakeSession()
        FakeTab.opened[command] = self


CLEARED = {"Custom Command": '"No"', "Command": '""'}


def fake_iterm2(monkeypatch, fail_on=None):
    """Record what open_windows asks iTerm for; raise OSError when asked for fail_on."""
    import asyncio
    import sys
    import types

    import iterm2 as real

    calls = []

    def call(kind, command):
        if command == fail_on:
            raise OSError("connection lost")
        calls.append((kind, command))

    class Window:
        @staticmethod
        async def async_create(connection, command):
            call("window", command)
            window = Window()
            window.current_tab = FakeTab(command)
            return window

        async def async_create_tab(self, command):
            call("tab", command)
            return FakeTab(command)

    async def async_get_app(connection):
        pass

    def run_until_complete(main):
        try:
            asyncio.run(main(None))
        except Exception:  # what iterm2 does with an exception from main
            sys.exit(1)

    iterm2 = types.SimpleNamespace(
        Window=Window,
        async_get_app=async_get_app,
        run_until_complete=run_until_complete,
        LocalWriteOnlyProfile=real.LocalWriteOnlyProfile,
        Profile=real.Profile,
        RPCException=real.RPCException,
    )
    monkeypatch.setitem(sys.modules, "iterm2", iterm2)
    monkeypatch.setattr(restore, "tab_command", lambda claude_id, cwd, shell: claude_id)
    return calls


def test_open_windows_starts_each_window_then_adds_its_tabs(monkeypatch):
    calls = fake_iterm2(monkeypatch)
    restore.open_windows(TWO_WINDOWS)
    assert calls == [("window", "a1"), ("tab", "a2"), ("window", "b1")]


def test_open_windows_reopens_in_the_start_folder(monkeypatch):
    fake_iterm2(monkeypatch)
    folders = []

    def tab_command(claude_id, folder, shell):
        folders.append(folder)
        return claude_id

    monkeypatch.setattr(restore, "tab_command", tab_command)
    old = {"cwd": "/p/old", "last_prompt": "", "order": 1, "last_seen": 1.0}
    restore.open_windows([[("a", entry("/p/x/pkg", 1.0, folder="/p/x")), ("b", old)]])
    assert folders == ["/p/x", "/p/old"]


def test_open_windows_spaces_out_the_sessions(monkeypatch):
    import asyncio

    calls = fake_iterm2(monkeypatch)

    async def sleep(seconds):
        calls.append(("sleep", seconds))

    monkeypatch.setattr(asyncio, "sleep", sleep)
    restore.open_windows(TWO_WINDOWS)
    gap = ("sleep", restore.START_GAP)
    assert calls == [("window", "a1"), gap, ("tab", "a2"), gap, ("window", "b1")]


def test_open_windows_leaves_no_command_for_new_tabs_to_copy(monkeypatch):
    # iTerm's New Tab with Current Profile would run it again: a second claude, same session.
    monkeypatch.setattr(FakeTab, "opened", {})
    fake_iterm2(monkeypatch)
    restore.open_windows(TWO_WINDOWS)
    values = {command: tab.current_session.values for command, tab in FakeTab.opened.items()}
    assert values == {"a1": CLEARED, "a2": CLEARED, "b1": CLEARED}


def test_forget_command_ignores_a_tab_that_already_closed():
    import asyncio

    import iterm2

    asyncio.run(restore.forget_command(None))
    asyncio.run(restore.forget_command(FakeTab("x")))
    closed = FakeTab("y")
    closed.current_session = FakeSession(iterm2.RPCException("SESSION_NOT_FOUND"))
    asyncio.run(restore.forget_command(closed))


def test_open_windows_counts_what_opened_before_iterm_failed(monkeypatch):
    fake_iterm2(monkeypatch, fail_on="b1")
    with pytest.raises(restore.PartialRestore) as failed:
        restore.open_windows(TWO_WINDOWS)
    assert (failed.value.sessions, failed.value.windows) == (2, 1)
    assert str(failed.value.__cause__) == "connection lost"


def test_open_windows_exits_like_iterm2_when_nothing_opened(monkeypatch):
    fake_iterm2(monkeypatch, fail_on="a1")
    with pytest.raises(SystemExit):  # so run says it couldn't reach iTerm
        restore.open_windows(TWO_WINDOWS)
