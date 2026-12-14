# remarkable-sync

Copies handwritten notebooks off a reMarkable 1/2 whenever it's plugged into this Mac over USB,
transcribes each page with Claude, and keeps `~/notes/remarkable/` up to date so coding agents
(Claude Code, Codex) can read your notes.

![remarkable-sync demo: list notebooks, include one, read the transcription, ask Claude Code about it](demo/demo.gif)

- **Read-only on the tablet.** It lists and copies files over SSH; it never writes to the device.
- **Opt-in.** Nothing is transcribed or published until you `include` a notebook or folder.
- **Incremental.** Only new or changed pages are rendered and sent for transcription.

Tested against firmware 3.x (v6 page format). Older formats are skipped with a note on the page.

## Setup (once)

```sh
# 1. Let the sync log in to the tablet. The password is on the tablet under
#    Settings → Help → Copyrights and licenses (bottom of "General information").
ssh-copy-id -i ~/.ssh/remarkable root@10.11.99.1     # key made with: ssh-keygen -t ed25519 -f ~/.ssh/remarkable

# 2. Store your Anthropic API key in the Keychain (or export ANTHROPIC_API_KEY).
uv run remarkable-sync set-key

# 3. Plug the tablet in, copy everything off it, and pick what to sync.
uv run remarkable-sync run --verbose
uv run remarkable-sync list
uv run remarkable-sync include "Work"              # a folder, or a notebook like "Work/Design/Auth flow"

# 4. Sync automatically every 2 minutes while the tablet is plugged in.
uv run remarkable-sync install
```

`install` points launchd at this checkout's `.venv`, so keep the repo where it is (or re-run
`install` after moving it). Notebooks you trash on the tablet are removed from your notes; notebooks that just disappear (a factory reset, a different tablet) are kept, and `exclude` removes them. After a major tablet firmware update the SSH key may be wiped; the log
will say so — re-run step 1.

## Commands

| Command | What it does |
| --- | --- |
| `run [--verbose]` | Sync now if the tablet is reachable; otherwise exit quietly. |
| `list` | Every notebook on the tablet, `[x]` if included. |
| `include <path>` / `exclude <path>` | Edit the include list and update `~/notes/remarkable` right away. |
| `status` | Last sync, page counts, whether the background job is installed. |
| `install` / `uninstall` | Add or remove the launchd job. |
| `set-key` | Save the Anthropic API key to the login Keychain. |

Model: `claude-opus-5-5` by default; set `REMARKABLE_SYNC_MODEL` to change it.

## Where things live

| Path | Contents |
| --- | --- |
| `~/notes/remarkable/INDEX.md` | Start here: included notebooks, newest first. |
| `~/notes/remarkable/<folder>/<notebook>/page-NNN.{md,png}` | Transcription (with front matter) and page image. |
| `~/.config/remarkable-sync/include.txt` | The include list, one notebook or folder per line. |
| `~/Library/Application Support/remarkable-sync/` | Raw copy of the tablet, sync state, lock. |
| `~/Library/Logs/remarkable-sync.log` | Log. |

A page whose transcription failed (no key, API error) keeps its PNG and gets a
`<!-- transcription pending: … -->` marker; it's retried on the next sync.

## Development

```sh
uv run pytest
```

## Recording the demo

`demo/` re-records the GIF above with [vhs](https://github.com/charmbracelet/vhs) in a separate
folder (`REMARKABLE_SYNC_HOME=~/remarkable-demo`), so your real notes never appear. Put the
notebook to show in `~/remarkable-demo/data/mirror`, then run `vhs demo/readme.tape`. For the
1080p side-by-side video, run `vhs demo/twitter.tape` and
`uv run python demo/compose.py ~/remarkable-demo/notes/<Notebook> demo/out/terminal.mp4 demo/out/demo.mov`.
