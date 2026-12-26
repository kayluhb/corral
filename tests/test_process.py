import os
import subprocess
import sys

import pytest

from corral import process
from corral.process import Process
from corral.state import WORKING, Session

PROCESSES = {1: Process(0, "boot"), 10: Process(1, "t10"), 20: Process(10, "t20")}


def mk(pid, started="t10"):
    return Session("A", "c", "/p", WORKING, 1.0, claude_pid=pid, claude_started=started)


def test_table_holds_this_process_and_its_parent():
    processes = process.table()
    assert processes[os.getpid()].parent == os.getppid()
    assert processes[os.getpid()].started


def test_table_leaves_out_a_process_that_ended():
    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait()
    assert child.pid not in process.table()


def test_start_time_does_not_depend_on_time_zone_or_language(monkeypatch):
    before = process.table()[os.getpid()]
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    monkeypatch.setenv("LC_ALL", "fr_FR.UTF-8")
    assert process.table()[os.getpid()] == before


@pytest.mark.parametrize(
    ("pid", "of", "expected"),
    [(10, 20, True), (1, 20, True), (20, 10, False), (20, 20, False), (10, 99, False)],
)
def test_is_ancestor(pid, of, expected):
    assert process.is_ancestor(pid, of, PROCESSES) is expected


def test_is_ancestor_stops_at_a_loop():
    loop = {2: Process(3, ""), 3: Process(2, "")}
    assert not process.is_ancestor(9, 2, loop)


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
    assert process.claude_runs(mk(pid, started), PROCESSES) is expected


def test_without_dead_claudes_keeps_unknown_ones(monkeypatch):
    monkeypatch.setattr(process, "table", lambda: PROCESSES)
    running, dead, unknown = mk(10), mk(99), mk(None, "")
    assert process.without_dead_claudes([running, dead, unknown]) == [running, unknown]
