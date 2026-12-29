"""iTerm2 AutoLaunch daemon: status bar, tab colours, notifications, hotkey RPCs."""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import shlex
import subprocess
import tempfile
import time
from dataclasses import replace
from pathlib import Path

import iterm2

from corral import control, launcher, popover, process, restore, settings, state, store

POLL_SECONDS = 0.5
PICK_TIMEOUT = 600
TICK_TIMEOUT = 10  # an iTerm reply lost to a dropped connection must not hang the daemon
SUBMIT_DELAY = 0.1  # seconds between a sent prompt's paste and its Enter, so claude takes both
ITERM_ERROR = "error"  # iTerm's status when an API error ended the turn; corral has no such state
CORRAL_BIN = os.environ.get("CORRAL_BIN", os.path.expanduser("~/.local/bin/corral"))
COLORS = {
    state.WAITING: iterm2.Color(230, 60, 60),
    state.DONE: iterm2.Color(80, 200, 120),
}
# The tab's colour from before corral painted it, as JSON. iTerm keeps it with the session, so it
# outlives the daemon and goes away with the tab.
OWN_COLOUR = "user.corralOwnColour"
USE_OSC9 = True  # iTerm's own notification (tied to the tab); False falls back to osascript
CURRENT_SESSION = iterm2.Reference("id")  # RPC arg bound to the invoking session
# Interpolated by iTerm, so the rest of the title keeps following the session as usual.
TAB_TITLE = "{icon} \\(currentSession.presentationName)"


def rgb(colour: iterm2.Color) -> tuple[int, int, int]:
    return round(colour.red), round(colour.green), round(colour.blue)


ALERT_KEYS = {rgb(colour): key for key, colour in COLORS.items()}


async def shown_colour(session: iterm2.Session) -> iterm2.Color | None:
    """The colour the tab shows now; None if it has none."""
    profile = await session.async_get_profile()
    return profile.tab_color if profile.use_tab_color else None


async def save_own_colour(session: iterm2.Session, colour: iterm2.Color | None) -> None:
    value = json.dumps(colour.get_dict()) if colour else None
    await session.async_set_variable(OWN_COLOUR, value)


async def load_own_colour(session: iterm2.Session) -> iterm2.Color | None:
    value = await session.async_get_variable(OWN_COLOUR)
    if not value:
        return None
    colour = iterm2.Color()
    colour.from_dict(json.loads(value))
    return colour


class Daemon:
    def __init__(self, app: iterm2.App) -> None:
        self.app = app
        self.active_id: str | None = None
        self.known: dict[str, str] = {}  # iterm_id -> last seen state
        self.iterm_status: dict[str, str] = {}  # iterm_id -> last status iTerm reported
        self.painted: dict[str, str | None] = {}  # iterm_id -> colour key applied
        self.adopted = False  # whether alert colours from an earlier daemon were looked for
        self.titled: dict[str, str] = {}  # tab_id -> title applied ("" = iTerm's default)
        self.summary = state.summary([])
        self.sessions: list[state.Session] = []
        self.tabs: dict[str, int] = {}
        self.settings = settings.load()
        self.history: dict | None = None  # for `corral restore`; None until the file is read
        self.history_saved = 0.0
        self.terminations: dict[str, asyncio.Future] = {}
        self.lock = asyncio.Lock()
        self.app_active = True  # started by a claude hook, so iTerm is almost surely frontmost
        self.tasks: list[asyncio.Task] = []
        self.version = control.version()  # the code this daemon runs, for `corral doctor`

    def live_sessions(self) -> list[state.Session]:
        return [s for s in store.load_all() if self.app.get_session_by_id(s.iterm_id)]

    def prune_dead(self) -> None:
        for s in store.load_all():
            if not self.app.get_session_by_id(s.iterm_id):
                store.delete(s.iterm_id)

    async def tick(self) -> None:
        async with self.lock:
            await self._tick()

    def current_session_id(self) -> str | None:
        """The session you're looking at, or None when iTerm isn't the frontmost app."""
        if not self.app_active:
            return None
        window = self.app.current_window
        tab = window.current_tab if window else None
        session = tab.current_session if tab else None
        return session.session_id if session else None

    async def _tick(self) -> None:
        self.settings = settings.load()  # small file; re-read so `corral settings` applies live
        self.active_id = self.current_session_id()
        if not self.adopted:
            await self.adopt_painted()
        sessions = self.live_sessions()
        now = time.time()
        for i, s in enumerate(sessions):
            try:
                sessions[i] = await self._update(s, now)
            except Exception as exc:  # one bad session must not freeze the rest
                print(f"corral: {s.iterm_id}: {exc!r}")
        live_ids = {s.iterm_id for s in sessions}
        for iterm_id in [i for i, key in self.painted.items() if key and i not in live_ids]:
            try:
                await self.paint(iterm_id, None)  # claude exited but the tab is still open
            except Exception as exc:
                print(f"corral: clear {iterm_id}: {exc!r}")
        await self.retitle(sessions)
        self.known = {s.iterm_id: s.state for s in sessions}
        self.summary = state.summary(sessions)
        self.tabs = self.tab_numbers()
        order = {iterm_id: i for i, iterm_id in enumerate(self.tabs)}
        self.sessions = sorted(sessions, key=lambda s: order.get(s.iterm_id, len(order)))
        if now - self.history_saved >= restore.SAVE_EVERY:
            self.history_saved = now
            self.save_history(now)

    def save_history(self, now: float) -> None:
        try:
            # A dead claude's tab can still be open; recording it would make it look just stopped.
            live = process.without_dead_claudes(self.sessions)
            if self.history is None:
                self.history = restore.load_to_update()  # keep what earlier runs saw
            self.history = restore.record(self.history, live, now, self.window_of())
            restore.save(self.history)
        except OSError as exc:  # tries again at the next save
            print(f"corral: couldn't save the restore history: {exc}")

    async def adopt_painted(self) -> None:
        """Track the tabs an earlier daemon left red or green, so they get their colour back."""
        for iterm_id in self.tab_numbers():
            session = self.app.get_session_by_id(iterm_id)
            try:
                colour = await shown_colour(session) if session else None
            except Exception as exc:
                print(f"corral: adopt {iterm_id}: {exc!r}")
                continue
            key = ALERT_KEYS.get(rgb(colour)) if colour else None
            if key is not None:
                self.painted[iterm_id] = key
        self.adopted = True

    async def retitle(self, sessions: list[state.Session]) -> None:
        """Put ✋ at the front of a claude tab's title when it needs you.

        Working and idle are left out: Claude Code's own title already marks them (◑ / ✳).
        Done is left out too: iTerm's tab status dot already marks it.
        """
        states = {s.iterm_id: s.state for s in sessions}
        for window in self.app.terminal_windows:
            for tab in window.tabs:
                found = [states[x.session_id] for x in tab.sessions if x.session_id in states]
                urgent = state.most_urgent(found) if found else None
                icon = state.ICONS[urgent] if urgent == state.WAITING else None
                title = TAB_TITLE.format(icon=icon) if icon else ""
                # Non-claude tabs are never touched. A claude tab this run hasn't titled yet gets
                # set once even to "", clearing an icon an earlier daemon may have left behind.
                if self.titled.get(tab.tab_id, None if found else "") == title:
                    continue
                try:
                    await tab.async_set_title(title)
                    self.titled[tab.tab_id] = title
                except Exception as exc:
                    print(f"corral: title {tab.tab_id}: {exc!r}")

    def tab_numbers(self) -> dict[str, int]:
        """iterm_id -> its tab's number within its window (the ⌘N), in window/tab order."""
        return {
            session.session_id: n
            for window in self.app.terminal_windows
            for n, tab in enumerate(window.tabs, start=1)
            for session in tab.sessions
        }

    def window_of(self) -> dict[str, str]:
        """iterm_id -> the id of the window it's in."""
        return {
            session.session_id: window.window_id
            for window in self.app.terminal_windows
            for tab in window.tabs
            for session in tab.sessions
        }

    def window_ids(self, session_id: str | None) -> set[str]:
        """iTerm ids of every session in the window that holds session_id."""
        for window in self.app.terminal_windows:
            ids = {s.session_id for tab in window.tabs for s in tab.sessions}
            if session_id in ids:
                return ids
        return set()

    def in_window(self, sessions: list[state.Session], session_id: str | None):
        ids = self.window_ids(session_id)
        return [s for s in sessions if s.iterm_id in ids]

    def status(self, session_id: str | None) -> list[str]:
        sessions = self.in_window(self.sessions, session_id)
        return state.status_variants(sessions, self.tabs, session_id, self.settings.group)

    async def _update(self, s: state.Session, now: float) -> state.Session:
        is_active = s.iterm_id == self.active_id
        s = await self.follow_iterm(s, now)
        if s.state == state.DONE and is_active:
            if store.read(s.iterm_id) == s:  # don't clobber a newer hook write
                s = replace(s, state=state.IDLE, since=now)
                store.write(s)
        colour = state.tab_color_key(s.state, is_active) if self.settings.tab_colours else None
        await self.paint(s.iterm_id, colour)
        prev = self.known.get(s.iterm_id)
        if prev is not None and prev != s.state and s.state in (state.WAITING, state.DONE):
            if not is_active:
                await self.notify(s)
        return s

    async def follow_iterm(self, s: state.Session, now: float) -> state.Session:
        """Take the state from iTerm 3.7's Claude Code integration when it reports one.

        It sees waiting and background work sooner than corral's hook. Without it, corral's
        own hook-recorded state is used as before.
        """
        session = self.app.get_session_by_id(s.iterm_id)
        status = await session.async_get_variable("status") if session else None
        if status == ITERM_ERROR:
            status = state.WAITING
        if status not in state.PRIORITY:
            self.iterm_status.pop(s.iterm_id, None)
            return s
        previous = self.iterm_status.get(s.iterm_id)
        changed = previous != status
        self.iterm_status[s.iterm_id] = status
        # iTerm stays done until the next prompt; keep the idle corral set once you looked.
        # No previous status means the daemon just started, so this done isn't news either.
        seen = status == state.DONE and s.state == state.IDLE and previous in (None, state.DONE)
        # Heuristic: a hook that has left waiting is usually you answering, so it is newer
        # than an unchanged iTerm waiting. Exception: a parallel tool's PostToolUse in the
        # main agent (no agent_id) also leaves waiting; corral shows working until iTerm changes.
        answered = status == state.WAITING and s.state != state.WAITING
        if s.state == status or seen or (answered and not changed):
            return s
        s = replace(s, state=status, since=now, waiting_agent=None)  # iTerm names no agent
        store.write(s)
        return s

    async def paint(self, iterm_id: str, key: str | None) -> None:
        # Untracked tabs count as uncoloured, so corral only ever clears colours it applied.
        if self.painted.get(iterm_id) == key:
            return
        session = self.app.get_session_by_id(iterm_id)
        if session is None:
            self.painted.pop(iterm_id, None)
            return
        if self.painted.get(iterm_id) is None:
            shown = await shown_colour(session)
            # An alert colour isn't the tab's own: a paint was cut short before it was recorded.
            if shown is None or rgb(shown) not in ALERT_KEYS:
                await save_own_colour(session, shown)
        colour = await load_own_colour(session) if key is None else COLORS[key]
        profile = iterm2.LocalWriteOnlyProfile()
        profile.set_use_tab_color(colour is not None)
        if colour is not None:
            profile.set_tab_color(colour)
        await session.async_set_profile_properties(profile)
        self.painted[iterm_id] = key

    async def notify(self, s: state.Session) -> None:
        text = state.attention_text(s)
        if USE_OSC9:
            session = self.app.get_session_by_id(s.iterm_id)
            if session is not None:
                await session.async_inject(f"\x1b]9;{text}\x07".encode())
            return
        script = f'display notification {json_quote(text)} with title "corral"'
        subprocess.Popen(["osascript", "-e", script])

    async def jump(self, st: str, current_id: str) -> None:
        target = state.next_target(self.in_window(self.live_sessions(), current_id), st, current_id)
        if target is not None:
            await self.focus(target)

    async def focus(self, iterm_id: str) -> None:
        session = self.app.get_session_by_id(iterm_id)
        if session is not None:
            await session.async_activate(select_tab=True, order_window_front=True)
            await self.app.async_activate()

    async def pick(self, origin_id: str) -> None:
        origin = self.app.get_session_by_id(origin_id)
        if origin is None:
            return
        window = self.window_ids(origin_id)
        open_pickers = [p for p in self.terminations if p in window]
        if open_pickers:  # ⌘P again toggles the picker off instead of stacking another
            for picker_id in open_pickers:
                picker = self.app.get_session_by_id(picker_id)
                if picker is not None:
                    await picker.async_close(force=True)
            return
        fd, out = tempfile.mkstemp(prefix="corral-pick-")
        os.close(fd)
        only = ",".join(sorted(window))
        args = [CORRAL_BIN, "pick", "--out", out, "--only", only]
        command = " ".join(shlex.quote(a) for a in args)
        profile = iterm2.LocalWriteOnlyProfile()
        profile.set_use_custom_command("Yes")
        profile.set_command(command)
        profile.set_close_sessions_on_end(True)
        picker = await origin.async_split_pane(vertical=False, profile_customizations=profile)
        done = asyncio.get_running_loop().create_future()
        self.terminations[picker.session_id] = done
        try:
            await asyncio.wait_for(done, PICK_TIMEOUT)
        except asyncio.TimeoutError:
            await picker.async_close(force=True)
        finally:
            self.terminations.pop(picker.session_id, None)
        chosen = Path(out).read_text().strip()
        Path(out).unlink(missing_ok=True)
        if chosen:
            await self.focus(chosen)

    async def control(self, message: dict) -> dict:
        """Requests from `corral send`, `doctor` and `explain`, over the control socket."""
        op = message.get("op")
        iterm_id = str(message.get("iterm_id", ""))
        if op == "ping":
            websocket = self.app.connection.websocket
            iterm = websocket is not None and not websocket.closed
            return {"ok": True, "version": self.version, "iterm": iterm}
        if op == "explain":
            return self.explain(iterm_id)
        if op == "send":
            return await self.send(iterm_id, str(message.get("text", "")))
        return {"error": f"unknown request {op!r}"}

    def explain(self, iterm_id: str) -> dict:
        """What the daemon knows about a session, as of its last tick."""
        return {
            "ok": True,
            "tab_open": self.app.get_session_by_id(iterm_id) is not None,
            "iterm_status": self.iterm_status.get(iterm_id),
            "focused": iterm_id == self.active_id,
            "tab_colour": self.painted.get(iterm_id),
        }

    async def send(self, iterm_id: str, text: str) -> dict:
        s = store.read(iterm_id) if store.valid_id(iterm_id) else None
        session = self.app.get_session_by_id(iterm_id) if s else None
        if s is None or session is None:
            return {"error": f"no claude session {iterm_id!r}"}
        name = state.project_name(s.cwd)
        # Typing into a permission prompt could answer it, so check iTerm as well as the
        # state file (it may know first), and again just before pressing Enter.
        if await self.is_waiting(iterm_id, session):
            return {"error": f"{name} is waiting on you; answer it first"}
        if await self.has_draft(session):  # Enter would submit your draft with the text
            return {"error": f"{name} has a half-typed prompt; submit or clear it first"}
        await session.async_send_text(control.paste(text))
        await asyncio.sleep(SUBMIT_DELAY)
        if await self.is_waiting(iterm_id, session):
            return {"error": f"{name} started waiting on you; the prompt is pasted, not submitted"}
        await session.async_send_text("\r")
        return {"ok": True}

    async def is_waiting(self, iterm_id: str, session: iterm2.Session) -> bool:
        s = store.read(iterm_id)
        if s is not None and s.state == state.WAITING:
            return True
        return await session.async_get_variable("status") == state.WAITING

    async def has_draft(self, session: iterm2.Session) -> bool:
        contents = await session.async_get_screen_contents()
        lines = [screen_cells(contents.line(i)) for i in range(contents.number_of_lines)]
        return bool(control.draft(lines))

    async def watch_focus(self, connection: iterm2.Connection) -> None:
        async with iterm2.FocusMonitor(connection) as monitor:
            while True:
                update = await monitor.async_get_next_update()
                if update.application_active is not None:
                    self.app_active = update.application_active.application_active
                await guarded_tick(self)  # a reply lost to a dropped connection must not hang us

    async def watch_terminations(self, connection: iterm2.Connection) -> None:
        async with iterm2.SessionTerminationMonitor(connection) as monitor:
            while True:
                session_id = await monitor.async_get()
                try:
                    if store.valid_id(session_id):
                        store.delete(session_id)
                    self.known.pop(session_id, None)
                    self.iterm_status.pop(session_id, None)
                    self.painted.pop(session_id, None)
                    future = self.terminations.get(session_id)
                    if future is not None and not future.done():
                        future.set_result(None)
                except Exception as exc:
                    print(f"corral termination error: {exc!r}")


def screen_cells(line: iterm2.LineContents) -> list[control.Cell]:
    cells = []
    for x in itertools.count():  # a cell can hold no characters, so line.string can't bound this
        try:
            text = line.string_at(x)
        except IndexError:  # past the last cell
            break
        style = line.style_at(x)
        cells.append((text, bool(style and style.faint)))
    return cells


def json_quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


COMPONENT_ID = "com.calebbrown.corral"
STATUS_FUNCTION = "corral_status"


def status_component() -> iterm2.StatusBarComponent:
    return iterm2.StatusBarComponent(
        short_description="corral",
        detailed_description="Claude session status (waiting / working / done)",
        knobs=[],
        exemplar="1 ✋ hydrogen | 2 [🟠 corral] | 3 🟢 lasso",
        update_cadence=1.0,
        identifier=COMPONENT_ID,
    )


async def main(connection: iterm2.Connection) -> None:
    app = await iterm2.async_get_app(connection)
    daemon = Daemon(app)

    component = status_component()

    @iterm2.StatusBarRPC  # name must match STATUS_FUNCTION
    async def corral_status(knobs, session_id=CURRENT_SESSION):
        return daemon.status(session_id)

    @iterm2.RPC
    async def corral_next_waiting(session_id=CURRENT_SESSION):
        await daemon.jump(state.WAITING, session_id)

    @iterm2.RPC
    async def corral_next_done(session_id=CURRENT_SESSION):
        await daemon.jump(state.DONE, session_id)

    @iterm2.RPC
    async def corral_pick(session_id=CURRENT_SESSION):
        await daemon.pick(session_id)

    links = await popover.serve(daemon.focus)
    try:
        control_server = await control.serve(daemon.control)  # noqa: F841 - kept alive with main
    except OSError as exc:  # e.g. a CORRAL_STATE_DIR too long for a socket path
        print(f"corral: no control socket, `corral send` won't work: {exc!r}")

    async def on_click(session_id):
        group = daemon.settings.group
        sessions, tabs = daemon.in_window(daemon.sessions, session_id), daemon.tabs
        html = popover.render(sessions, tabs, session_id, links.url, links.token, group)
        size = iterm2.util.Size(popover.WIDTH, popover.height(popover.row_count(sessions, group)))
        await component.async_open_popover(session_id, html, size)

    await component.async_register(connection, corral_status, onclick=on_click)
    await corral_next_waiting.async_register(connection)
    await corral_next_done.async_register(connection)
    await corral_pick.async_register(connection, timeout=PICK_TIMEOUT + 5)

    daemon.prune_dead()
    daemon.tasks = [  # keep references so the monitors aren't garbage-collected
        asyncio.create_task(daemon.watch_focus(connection)),
        asyncio.create_task(daemon.watch_terminations(connection)),
    ]
    # Return once iTerm drops the connection: run_forever only notices after main
    # returns, and a daemon left running would hold the lock and block the restart.
    while not connection.websocket.closed:
        await guarded_tick(daemon)
        await asyncio.sleep(POLL_SECONDS)


async def guarded_tick(daemon: Daemon, timeout: float = TICK_TIMEOUT) -> None:
    try:
        await asyncio.wait_for(daemon.tick(), timeout)
    except Exception as exc:  # keep the daemon alive; surface in Script Console
        print(f"corral tick error: {exc!r}")


def run() -> None:
    lock = launcher.acquire()
    if lock is None:
        return  # another daemon is already running
    iterm2.run_forever(main)  # returns/raises when iTerm quits; the hook restarts us
