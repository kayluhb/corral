import os
import subprocess
import sys

import pytest

from corral import process


@pytest.fixture
def dead_pid():
    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait()
    return child.pid


def test_alive(dead_pid):
    assert process.alive(os.getpid())
    assert not process.alive(dead_pid)


def test_another_users_process_is_not_our_claude():
    assert not process.alive(1)


def test_is_ancestor(dead_pid):
    assert process.is_ancestor(os.getppid(), os.getpid())
    assert not process.is_ancestor(os.getpid(), os.getppid())
    assert not process.is_ancestor(os.getpid(), os.getpid())
    assert not process.is_ancestor(os.getpid(), dead_pid)


def test_is_ancestor_through_a_shell():
    code = (
        "import os, subprocess, sys\n"
        "from corral import process\n"
        "print(process.is_ancestor(int(sys.argv[1]), os.getpid()))"
    )
    script = '"$0" -c "$1" "$2"; true'
    argv = ["/bin/sh", "-c", script, sys.executable, code, str(os.getpid())]
    r = subprocess.run(argv, capture_output=True, text=True, check=True)
    assert r.stdout.strip() == "True"
