import os
import subprocess
import sys

import pytest

from corral import process
from corral.state import WORKING, Session

STARTED = {1: "boot", 10: "t10"}


def mk(pid, started="t10"):
    return Session("A", "c", "/p", WORKING, 1.0, claude_pid=pid, claude_started=started)


def test_start_times_holds_what_runs_and_not_what_ended():
    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait()
    started = process.start_times()
    assert started[os.getpid()]
    assert child.pid not in started


def test_start_time_does_not_depend_on_time_zone_or_language(monkeypatch):
    before = process.start_times()[os.getpid()]
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    monkeypatch.setenv("LC_ALL", "fr_FR.UTF-8")
    assert process.start_times()[os.getpid()] == before


def test_start_times_raises_oserror_when_ps_fails(monkeypatch):
    def fail(*_, **__):
        raise subprocess.CalledProcessError(1, "ps", stderr="no luck\n")

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(OSError, match="ps failed: no luck"):
        process.start_times()


@pytest.mark.parametrize(
    ("pid", "started", "expected"),
    [
        (10, "t10", True),
        (10, "earlier", False),  # another process has the pid now
        (10, "", True),  # start time not recorded
        (99, "t10", False),
        (None, "", False),
    ],
)
def test_claude_runs(pid, started, expected):
    assert process.claude_runs(mk(pid, started), STARTED) is expected


def test_without_dead_claudes_keeps_unknown_ones(monkeypatch):
    monkeypatch.setattr(process, "start_times", lambda: STARTED)
    running, dead, unknown = mk(10), mk(99), mk(None, "")
    assert process.without_dead_claudes([running, dead, unknown]) == [running, unknown]


def test_without_dead_claudes_skips_ps_when_no_process_is_recorded(monkeypatch):
    monkeypatch.setattr(process, "start_times", lambda: pytest.fail("ran ps"))
    assert process.without_dead_claudes([mk(None, "")]) == [mk(None, "")]
    assert process.without_dead_claudes([]) == []
