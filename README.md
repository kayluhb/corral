# corral

[![CI](https://github.com/kayluhb/corral/actions/workflows/ci.yml/badge.svg)](https://github.com/kayluhb/corral/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/kayluhb/corral)](https://github.com/kayluhb/corral/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776ab)
![macOS + iTerm2](https://img.shields.io/badge/macOS-iTerm2-000000?logo=iterm2&logoColor=white)
[![Built for Claude Code](https://img.shields.io/badge/built%20for-Claude%20Code-d97757)](https://claude.com/claude-code)

Round up your Claude Code sessions. 🤠

![corral demo: ⌘J jumps to the session waiting on you, ⌘⇧J to finished work, ⌘P fuzzy-picks any session](docs/demo.gif)

Keyboard-first status for many `claude` sessions running in ordinary iTerm2 tabs.
Claude Code hooks record each session's state. A small daemon, started by the hook and
talking to iTerm2's Python API, uses that state to show a status bar summary, colour the tabs that need you and send notifications. Three
hotkeys jump to the sessions that need you. Each window shows and jumps between only its own
claude tabs. Nothing replaces your tabs or needs clicking.

## Requirements

- macOS with iTerm2. iTerm2 3.7 or later is optional; see [States](#states).
- `jq`. The install script installs `fzf` and [uv](https://docs.astral.sh/uv/) with Homebrew if
  they're missing.
- Claude Code.

## Install

```sh
git clone --branch v1.1.1 https://github.com/kayluhb/corral.git
cd corral
./install.sh
```

The script installs a copy of corral, so checking out another branch here doesn't change what
runs. To upgrade, `git fetch --tags && git checkout <new tag>` and run `./install.sh` again. See
[CHANGELOG.md](CHANGELOG.md) for what changed. To work on corral, `./install.sh --dev` installs
it in editable mode instead, so the hook and daemon run whatever this folder has checked out.

If iTerm2's Python API is off, the script turns it on (Settings → General → Magic →
**Enable Python API**) and asks you to restart iTerm2 and run it again.

The script:

- runs `uv tool install`, which provides `corral` and `corral-hook`, and stops a running daemon
  so the next claude event starts the new code;
- merges hook entries into `~/.claude/settings.json`, backing up the original once to
  `settings.json.corral-bak`;
- runs `corral setup`, which adds the corral item to your default profile's status bar and
  binds the hotkeys below. It is safe to re-run, and it never replaces a key you already use.

Restart running `claude` sessions so they load the hooks. The daemon starts on the next
hook event in iTerm. It runs from inside iTerm, so iTerm trusts it without an approval
prompt. It exits when iTerm quits and starts again with the next claude event.

## Hotkeys

| Key | Function | Does |
|---|---|---|
| ⌘J | `corral_next_waiting` | Focus the session in this window that has waited longest for you. Press again to cycle. |
| ⌘⇧J | `corral_next_done` | Same, for finished sessions you haven't looked at yet. |
| ⌘P | `corral_pick` | Open an fzf switcher over this window's sessions in a temporary split. Enter jumps to the session; Esc or ⌘P again cancels. |

<img src="docs/picker.png" alt="The ⌘P picker in a split under the current session, listing this window's sessions by urgency" width="720">

Click the corral status bar item to open a list of this window's claude tabs; click one to jump to it.
The list, the ⌘P picker and `corral list` show each session's git branch.

<img src="docs/popover.png" alt="The status bar popover listing tabs 1 to 5 with their state" width="480">

## Commands

Scripts, and other claude sessions, can watch and drive sessions from a shell:

| Command | Does |
|---|---|
| `corral list [--json]` | List sessions, most urgent first, with a short id for each. |
| `corral wait <session> [--until <state>] [--timeout <s>]` | Wait until the session stops working: waiting, done or idle. `--until` waits for a given state instead; repeat it for several. |
| `corral send <session> <prompt> [--wait] [--timeout <s>]` | Type the prompt into the session and press Enter. `-` reads it from stdin. `--wait` then waits until that turn stops. |
| `corral new <name> [prompt]` | Open a tab next to yours running `claude --worktree <name> [prompt]` in this repo, and print its id once claude has started (and, with a prompt, once its turn has). |
| `corral explain <session>` | Show what corral knows about a session: its state and for how long, whether iTerm or corral's hooks supplied it, its tab, and the command to resume it. |

`<session>` is an id from `corral list`, a unique start of one, or a project name that only one
session has. `send` refuses a session that's waiting on you, so it can't answer a permission
prompt, and one where you've half-typed a prompt, so Enter doesn't submit your draft with it.
It needs the daemon running.

Exit codes: 0 when done, 1 when `--timeout` runs out, 2 for an error: no such session, the
session ended or a new claude took over its tab, or no daemon. For example:

```sh
corral send lasso "run the tests" --wait && say "lasso is done"
id=$(corral new fix-auth "fix the login bug") && corral wait "$id"
```

`wait` sees done turn into idle once you look at the tab, so `--until done` can miss a session you're
watching. The default covers both.

## Settings

Run `corral settings` for an arrow-key menu (↑↓ to move, Enter or Space to change, q to quit).
Changes apply straight away. They're stored in `~/.config/corral/settings.json`, or the path in
`CORRAL_CONFIG`.

| Setting | Values | Default |
|---|---|---|
| Group by project | on / off: sessions of one project collapse into one entry, like `1 hydrogen ✋🟠⚪`, and the popover lists them under project headings | off |
| Tab colours | on / off | on |

## Restore

Run `corral` (or `corral restore`) to reopen the claude sessions that were running when iTerm
last quit. It lists them and asks before opening anything. It opens one new window for each
window they were in, with one tab per session in the old tab order, and runs
`claude --resume <id>` in the folder that claude started in. It works after a crash too, if your Claude
Code tells hooks its process id (`CLAUDE_PID`).

Run `corral restore --pick` to choose from every claude session of the last week that isn't
running now, newest first, in fzf. Tab selects several; Enter opens them without asking again.

The daemon keeps a history of claude sessions in `~/.local/state/corral/restore/history.json`
and forgets entries after a week. "Last time" means the sessions that stopped within 30 seconds
of the most recent one to stop. Quitting iTerm stops them all together. Tabs you closed earlier,
one at a time, aren't included, and neither is anything still running. If one claude
had several sessions, for example after `/clear`, only its last one counts; `--pick` lists the
others.

If part of the history file makes no sense, corral keeps a copy next to it as `history-unreadable-*.json`
(the newest three) and carries on with the entries it could read.

While a tab's claude is running, corral ignores any other claude in that tab, such as a
`claude -p` that it runs. That includes one you start after suspending the first with Ctrl-Z.

## States

| State | Icon | Tab colour | Meaning |
|---|---|---|---|
| waiting | ✋ | red | Permission prompt, question or agent input needed, or an API error ended the turn |
| working | 🟠 | none | Prompt submitted or tool running |
| done | 🟢 | green | Claude finished. Becomes idle once you focus the tab |
| idle | ⚪ | none | Session open, nothing pending |

With iTerm2 3.7's Claude Code integration installed (iTerm2 → Install Claude Code Integration),
corral takes each session's state from iTerm, which notices background work sooner. Done still
becomes idle once you focus the tab. Sessions iTerm reports nothing for use corral's own hooks.

![A window with five claude tabs: corral's status bar, red and green tab colours and iTerm's status dots](docs/overview.png)

The status bar lists the claude tabs in its own window, in tab order: its tab number (the ⌘N), then
the state and project of each pane in it, with the pane you're in bracketed, for example
`1 ✋ hydrogen | 2 [🟠 corral] 🟢 corral | 3 🟢 lasso`.
When the bar is narrow it drops idle tabs, then falls back to counts (`✋1 🟠1 🟢1`). With nothing
going on in the window it reads `all quiet`. Tab colours, titles and notifications
still cover every window. A colour is never shown on the tab you're
currently in. You get a notification only for sessions you're not looking at.

A claude tab's title also starts with ✋ when it needs you (a split tab shows ✋ if any of its
sessions is waiting). Other tabs keep their normal title: Claude Code already marks working and
idle, and iTerm's tab status dot marks done. The title goes back to normal once the tab moves on.

## Development

```sh
uv sync
uv run pytest
uv run ruff check && uv run ruff format --check
```

State files live in `~/.local/state/corral/`, one per iTerm session. Set `CORRAL_STATE_DIR` to
override the location. The daemon logs to `~/Library/Logs/corral.log`. Set
`CORRAL_NO_AUTOSTART=1` to stop the hook from starting it.

## Uninstall

```sh
corral uninstall
uv tool uninstall corral
```

Run it from an iTerm2 tab, then restart running `claude` sessions. `corral uninstall` removes
corral's hooks from `~/.claude/settings.json`, its status bar item and hotkeys from iTerm2, the
daemon, and corral's state, settings and log files. Your other hooks and key bindings stay.

It keeps `uv`, `fzf`, iTerm2's Python API setting and the git status bar item, because you may
use them without corral. It also keeps `settings.json.corral-bak`. Don't restore that file unless
you want to lose every Claude Code setting you changed since you installed corral.

## Troubleshooting

Run `corral doctor`. It checks the Claude Code hooks, the iTerm2 Python API and hotkeys, the
daemon (and that it runs the installed version) and fzf, and says how to fix anything that's
missing. For one session that looks wrong, run `corral explain <session>`.

## Known limitations

- Before Claude Code 2.1.335, if you deny a permission prompt or press Esc, corral's own hooks don't notice until Claude's next event.
- A claude that is killed without a SessionEnd keeps a stale state until its tab closes or a new claude starts there.
- If the daemon restarts while a tab is red or green, corral no longer knows that tab's own colour, so the tab ends up with none.
- The hook takes about 30ms per call and runs on every tool use.
