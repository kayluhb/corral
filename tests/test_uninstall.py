import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from corral import cli, doctor, iterm_setup, launcher, settings, store, uninstall

CORRAL = {"type": "command", "command": "/home/me/.local/bin/corral-hook", "timeout": 5}
MINE = {"type": "command", "command": "say done"}
CLOCK = {"class": "iTermStatusBarClockComponent", "configuration": {"knobs": {}}}
TAB_KEY = {"0x9-0x40000": {"Action": 32, "Text": ""}}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """Never touch the real home folder, daemon or iTerm."""
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("CORRAL_STATE_DIR", "CORRAL_CONFIG", "CLAUDE_SETTINGS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(launcher, "LOG", tmp_path / "corral.log")
    monkeypatch.setattr(uninstall.subprocess, "run", lambda *a, **kw: None)
    monkeypatch.setattr(doctor, "daemon_process", lambda: False)
    monkeypatch.setattr(iterm_setup, "remove", lambda: None)
    return tmp_path


def test_without_hooks_keeps_everything_else():
    data = {
        "model": "opus",
        "hooks": {
            "Stop": [{"hooks": [CORRAL]}, {"hooks": [MINE]}],
            "Notification": [{"matcher": "idle_prompt", "hooks": [CORRAL, MINE]}],
            "SessionEnd": [{"hooks": [CORRAL]}],
        },
    }
    assert uninstall.without_hooks(data) == {
        "model": "opus",
        "hooks": {
            "Stop": [{"hooks": [MINE]}],
            "Notification": [{"matcher": "idle_prompt", "hooks": [MINE]}],
        },
    }


def test_without_hooks_drops_an_emptied_hooks_key():
    assert uninstall.without_hooks({"hooks": {"Stop": [{"hooks": [CORRAL]}]}}) == {}


def test_remove_hooks_keeps_the_symlink_and_mode(home):
    real = home / "dotfiles.json"
    real.write_text(json.dumps({"name": "é", "hooks": {"Stop": [{"hooks": [CORRAL]}]}}))
    real.chmod(0o644)
    link = home / "settings.json"
    link.symlink_to(real)
    assert uninstall.remove_hooks(link)
    assert link.is_symlink()
    assert json.loads(real.read_text()) == {"name": "é"}
    assert real.stat().st_mode & 0o777 == 0o644


@pytest.mark.parametrize("text", ["not json", "[]", '{"hooks": {"Stop": ["x"]}}'])
def test_remove_hooks_leaves_a_malformed_file_alone(home, text):
    path = home / "settings.json"
    path.write_text(text)
    assert not uninstall.remove_hooks(path)
    assert path.read_text() == text


def test_remove_hooks_does_not_rewrite_a_file_without_corral(home):
    path = home / "settings.json"
    text = json.dumps({"hooks": {"Stop": [{"hooks": [MINE]}]}})
    path.write_text(text)
    assert uninstall.remove_hooks(path)
    assert path.read_text() == text


def test_remove_undoes_setup():
    layout = iterm_setup.add_component({"components": [CLOCK]})
    assert iterm_setup.remove_component(layout)["components"] == [CLOCK, iterm_setup.GIT_COMPONENT]
    keymap, _ = iterm_setup.add_bindings(TAB_KEY)
    assert iterm_setup.remove_bindings(keymap) == TAB_KEY


def test_remove_bindings_finds_a_moved_hotkey():
    moved = {"0x6b-0x100000": {"Action": 60, "Text": "corral_pick(session_id: id)"}}
    other = {"0x6c-0x100000": {"Action": 60, "Text": "my_function()"}}
    assert iterm_setup.remove_bindings({**moved, **other}) == other


class FakeProfile:
    name = "Default"

    def __init__(self, layout):
        self.layout, self.enabled = layout, True

    def _simple_get(self, key):
        return self.layout

    async def _async_simple_set(self, key, value):
        self.layout = value

    async def async_set_status_bar_enabled(self, value):
        self.enabled = value


def remove_from_iterm(monkeypatch, profiles, raw):
    saved = []

    async def query(connection, properties):
        return profiles

    async def get(connection, key):
        result = SimpleNamespace(get_preference_result=SimpleNamespace(json_value=raw))
        return SimpleNamespace(preferences_response=SimpleNamespace(results=[result]))

    async def put(connection, key, value):
        saved.append(json.loads(value))

    monkeypatch.setattr(iterm_setup.iterm2.PartialProfile, "async_query", query)
    monkeypatch.setattr(iterm_setup.rpc, "async_get_preference", get)
    monkeypatch.setattr(iterm_setup.rpc, "async_set_preference", put)
    asyncio.run(iterm_setup._remove(None))
    return saved


def test_iterm_removal_covers_every_profile(monkeypatch):
    only_corral = FakeProfile({"components": [iterm_setup.component_entry()]})
    with_clock = FakeProfile({"components": [CLOCK, iterm_setup.component_entry()]})
    no_layout = FakeProfile(None)
    keymap, _ = iterm_setup.add_bindings(TAB_KEY)
    profiles = [only_corral, with_clock, no_layout]
    assert remove_from_iterm(monkeypatch, profiles, json.dumps(keymap)) == [TAB_KEY]
    assert only_corral.layout["components"] == [] and not only_corral.enabled
    assert with_clock.layout["components"] == [CLOCK] and with_clock.enabled
    assert no_layout.layout is None and no_layout.enabled


def test_iterm_removal_does_not_save_an_unsaved_keymap(monkeypatch):
    assert remove_from_iterm(monkeypatch, [], "null") == []


def make_files():
    state, config = store.state_dir(), settings.path()
    (state / "restore").mkdir(parents=True)
    config.parent.mkdir(parents=True)
    config.write_text("{}")
    launcher.LOG.write_text("log")
    return state, config


def test_run_removes_files_and_is_safe_to_repeat():
    state, config = make_files()
    assert uninstall.run() == 0
    assert not state.exists() and not config.parent.exists() and not launcher.LOG.exists()
    assert uninstall.run() == 0


def test_a_custom_state_dir_is_left_alone(home, monkeypatch, capsys):
    monkeypatch.setenv("CORRAL_STATE_DIR", str(home / "custom"))
    (home / "custom").mkdir()
    assert uninstall.run() == 0
    assert (home / "custom").exists()
    assert "CORRAL_STATE_DIR" in capsys.readouterr().out


def test_run_finishes_the_other_steps_when_iterm_is_unreachable(monkeypatch, capsys):
    state, _ = make_files()
    monkeypatch.setattr(iterm_setup, "remove", lambda: sys.exit(1))
    assert uninstall.run() == 1
    assert not state.exists()
    assert "iTerm2: couldn't" in capsys.readouterr().out


def test_cli_reaches_uninstall(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["corral", "uninstall"])
    monkeypatch.setattr(uninstall, "run", lambda: 7)
    with pytest.raises(SystemExit) as exit:
        cli.main()
    assert exit.value.code == 7
