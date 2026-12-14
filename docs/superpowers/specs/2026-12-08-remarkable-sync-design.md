# reMarkable → agent context sync — design

## Intent
Make handwritten notes and drawings from a reMarkable (rM1/rM2, no Connect subscription) available as context to coding agents (Claude Code, Codex). Syncing happens whenever the tablet is plugged into the laptop over USB; agents read a local folder.

## Goals
- Plugging the tablet in is the "sync now" action; no manual steps after one-time setup.
- Each page becomes Markdown (transcribed handwriting + typed text) plus a PNG, so agents can search text and look at drawings directly.
- Notes stay readable by agents after the tablet is unplugged.
- Only new or changed pages are re-rendered and re-transcribed.
- Opt-in only: a notebook is rendered, transcribed and published only if it (or a folder above it) is on the include list. The list starts empty.

## Non-goals
- Cloud sync / rmapi (no Connect; USB is enough).
- Writing back to the tablet.
- An MCP server (possible later; a plain folder works with both agents today).

## Anti-goals
- Anything that could modify or corrupt data on the tablet: access is read-only (copy files off, never write).
- Re-transcribing unchanged pages on every run (wastes API spend).

## Approaches considered
- **A. Sync on plug-in (chosen).** Background job polls for the tablet at `10.11.99.1`, copies changed notebooks over SSH, renders + transcribes new pages. Notes are ready before an agent asks and survive unplugging.
- **B. Pull on demand.** Agent runs a command that fetches live. No background job, but nothing new unless already plugged in, and transcription latency at question time.
- **C. USB web interface (PDF export).** No SSH setup, but whole-notebook PDFs only, slower, and the setting can turn itself off.

## Design
1. **Detect:** a macOS `launchd` agent runs every ~2 minutes; exits immediately unless `10.11.99.1:22` is reachable.
2. **Copy:** `rsync` over SSH (key-based, set up once with the root password from Settings → Help → Copyrights and licenses) from `/home/root/.local/share/remarkable/xochitl/` into a local raw mirror. Read-only on the tablet side.
3. **Render:** parse `.metadata`/`.content` for notebook names, folders and page order; render changed `.rm` pages to PNG (via `rmscene`/`rmc`, through SVG).
4. **Transcribe:** send each new/changed page PNG to Claude vision; get Markdown that preserves structure (headings, lists, checkboxes) and briefly describes any drawing/diagram. Typed text on the page is extracted directly.
5. **Output:** `~/notes/remarkable/<folder path>/<notebook>/page-NNN.md` + `page-NNN.png`, plus a per-notebook `index.md` and a top-level `INDEX.md` listing notebooks by last-modified date so agents can find recent notes.
6. **Agent wiring:** a short snippet for `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md` pointing at the folder and explaining the layout.

## Include list (decided 2026-12-08)
- `~/.config/remarkable-sync/include.txt`, one entry per line: a notebook or folder path as shown on the tablet (`Daily log`, `Work/Design`). A folder entry includes everything under it. `#` comments allowed.
- `remarkable-sync list` shows every notebook with whether it is included; `remarkable-sync include <path>` / `exclude <path>` edit the file.
- The raw mirror (in Application Support, not read by agents) still holds every notebook so that opting one in later needs no re-copy. Removing an entry deletes that notebook's output from `~/notes/remarkable/`.
- OCR stays with the Anthropic API (user considered local OCR and chose the API).

## Calls I made (override any)
- Python, managed with `uv` (system Python is 3.9; the rendering libraries want newer).
- Transcription is automatic for every new/changed page; needs `ANTHROPIC_API_KEY`.
- Output lives at `~/notes/remarkable/`; code lives in this repo.
- PDFs/EPUBs on the tablet: annotations only are rendered; the underlying document is skipped for now.
- Logs go to `~/Library/Logs/remarkable-sync.log`.

## Left to the builder
- Change detection (file mtimes/hashes in a small state file).
- Exact transcription prompt and model choice.
- Handling of deleted/trashed notebooks (mirror deletions in output). Decided 2026-12-14: only notebooks trashed on the tablet (or excluded) lose their notes; a notebook that vanishes outright (factory reset, a different tablet, trash emptied while unplugged) keeps its local copy and notes. `remarkable-sync exclude` removes those by hand.
