# reMarkable Sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When the rM1/rM2 is plugged in over USB, copy changed notebooks off it, render each page to PNG, transcribe it to Markdown with Claude, and keep `~/notes/remarkable/` up to date for coding agents.

**Architecture:** A `launchd` job runs `remarkable-sync run` every 120 s. The run exits at once unless `10.11.99.1:22` answers. It mirrors the tablet's `xochitl` folder read-only over SSH (`stat` listing + `tar` stream, since the tablet has no rsync), parses the metadata into notebooks and pages, renders changed pages, transcribes them, and writes the output tree. A JSON state file, keyed by page id and `.rm` hash, prevents re-work.

**Tech Stack:** Python 3.12 via `uv`; `rmscene`/`rmc` (`.rm` v6 → SVG, typed text); `cairosvg` (SVG → PNG, needs `brew install cairo`); `anthropic` SDK; `pytest`; macOS `launchd`; `ssh`/`tar`.

**Spec:** `docs/superpowers/specs/2026-12-08-remarkable-sync-design.md`

## Global Constraints

- Tablet access is read-only: the only remote commands are `stat`/`find`/`tar -c`/`cat`. Nothing is ever written to the tablet.
- Host `root@10.11.99.1`, key `~/.ssh/remarkable`, remote root `/home/root/.local/share/remarkable/xochitl/`. SSH options: `BatchMode=yes`, `ConnectTimeout=5`.
- Output root `~/notes/remarkable/`; layout `<folder path>/<notebook>/page-NNN.md` + `page-NNN.png` (NNN = 1-based, zero-padded to 3), per-notebook `index.md`, top-level `INDEX.md` (notebooks newest-modified first).
- Working data at `~/Library/Application Support/remarkable-sync/` (`mirror/`, `state.json`, `lock`). Log at `~/Library/Logs/remarkable-sync.log`.
- Model `claude-opus-5-5`, overridable with `REMARKABLE_SYNC_MODEL`. Server-side refusal fallback on (`betas=["server-side-fallback-2026-07-01"]`, `fallbacks="default"`). `output_config={"effort": "low"}`.
- API key: `ANTHROPIC_API_KEY` env var if set, otherwise macOS Keychain item service `remarkable-sync`, account `anthropic` (`security find-generic-password -s remarkable-sync -a anthropic -w`). The key never goes in the plist or the repo.
- Pages are transcribed only when new or when their `.rm` hash changes.
- Opt-in include list at `~/.config/remarkable-sync/include.txt` (see spec § Include list); notebooks not included are never rendered, transcribed, or written to the output root.
- Items whose metadata has `deleted: true` or whose ancestor chain reaches `parent == "trash"` are excluded, and their output is removed.

## Review Focus

1. **Cable pulled mid-copy:** the `tar` stream fails partway. Expect the run to abort without updating `state.json` or overwriting good mirror files (extract to a temp dir, then move), and to catch up on the next run. Test in Task 2.
2. **Tablet asleep, locked, or key rejected after a firmware update:** expect a quiet exit when the port is closed. On auth failure, expect one clear log line ("SSH key rejected; re-run ssh-copy-id") at most once per hour, not every 2 minutes. Test in Task 2/Task 6.
3. **Notebook renamed, moved to another folder, or trashed:** expect output to move or disappear with no stale duplicate folders, and no re-transcription of unchanged pages (state keyed by page id, not path). Test in Task 5.
4. **API failure, missing key, or refusal:** expect the PNG to still be written, the `.md` to hold a `<!-- transcription pending: <reason> -->` marker, a retry on the next run, and the rest of the sync to continue. Test in Task 4.
5. **Awkward notebook names** (`/`, `:`, emoji, leading dots, duplicate names in one folder): expect safe, stable directory names (`/` and `:` become `-`, duplicates get ` (2)`). Test in Task 3.

---

### Task 0: Project setup and real fixtures

Blocked until the user has run `ssh-copy-id -i ~/.ssh/remarkable root@10.11.99.1`.

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `src/remarkable_sync/__init__.py`, `tests/fixtures/xochitl/…`

- [ ] **Step 1:** `git init`; `uv init --lib --name remarkable-sync --python 3.12`; `uv add rmscene rmc cairosvg anthropic`; `uv add --dev pytest`; `brew install cairo` if `python -c "import cairosvg"` fails. Add a console script `remarkable-sync = "remarkable_sync.cli:main"`.
- [ ] **Step 2:** Verify that `ssh -i ~/.ssh/remarkable -o BatchMode=yes root@10.11.99.1 'cat /etc/version'` succeeds, and record the firmware version in the README.
- [ ] **Step 3:** Copy fixtures read-only: one handwritten notebook (≥2 pages, including a drawing), one folder (`CollectionType`), one PDF with annotations, and one trashed item, each with its `.metadata`/`.content`/`<id>/*.rm` files, into `tests/fixtures/xochitl/`. Ask the user which notebooks are fine to commit as fixtures before copying.
- [ ] **Step 4:** Spike: `uv run rmc -t svg` on one fixture page, then `cairosvg` → PNG, and look at the PNG. If the rendering is broken, stop and report.
- [ ] **Step 5:** Commit.

### Task 1: Paths, state and lock

**Files:** Create `src/remarkable_sync/config.py`, `src/remarkable_sync/state.py`; Test `tests/test_state.py`

**Interfaces — Produces:**
- `config.Paths` dataclass: `output_root, data_root, mirror, state_file, lock_file, log_file: Path`; `config.default_paths() -> Paths`; `config.HOST="10.11.99.1"`, `config.REMOTE_ROOT`, `config.SSH_KEY`.
- `state.State` with `load(path) -> State`, `save(path)` (atomic: write temp, then `os.replace`), `page_done(page_id: str, rm_hash: str) -> bool`, `mark(page_id, rm_hash, status: Literal["done","pending"], out_path: str)`, `pages_by_notebook(nb_id) -> dict`, `forget_notebook(nb_id)`, `remote_listing: dict[str, tuple[int,int]]`.
- `state.run_lock(path) -> ContextManager[bool]` (non-blocking `fcntl.flock`; yields False if already held).

- [ ] **Step 1: Failing tests:** `test_roundtrip` (mark → save → load → `page_done` True only for a matching hash); `test_pending_is_not_done`; `test_save_is_atomic` (simulate an exception mid-write → the old file is intact); `test_lock_excludes_second_holder`.
- [ ] **Step 2:** Run `uv run pytest tests/test_state.py -v` → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run → PASS. Commit.

### Task 2: Device access and mirroring

**Files:** Create `src/remarkable_sync/device.py`; Test `tests/test_device.py`

**Interfaces — Produces:**
- `device.is_reachable(host=HOST, port=22, timeout=2.0) -> bool`
- `class DeviceError(Exception)`, `class AuthError(DeviceError)`
- `device.list_remote(run=_ssh) -> dict[str, tuple[int,int]]` (relpath → (mtime, size)); remote command `cd REMOTE_ROOT && find . -type f -exec stat -c '%n|%Y|%s' {} +`
- `device.sync_mirror(mirror: Path, previous: dict, run=_ssh) -> tuple[dict, set[str]]`: returns the new listing and the changed relpaths. Fetches changed files with `tar -cf - -- <files>` piped into a temp dir, then moves them into `mirror`. Deletes mirror files missing remotely.
- `_ssh(cmd: str, stdout=PIPE) -> subprocess.CompletedProcess`: raises `AuthError` on "Permission denied", `DeviceError` on other non-zero exits.

- [ ] **Step 1: Failing tests** (inject a fake `run` that serves from a local fixture dir via real `tar`): `test_first_sync_copies_everything`; `test_unchanged_files_not_refetched` (fake asserts the tar file list is empty → no tar call); `test_remote_deletion_mirrors_locally`; `test_truncated_tar_leaves_mirror_untouched` (the fake returns a truncated stream → `DeviceError`, mirror files byte-identical to before); `test_permission_denied_raises_auth_error`; `test_is_reachable_false_on_closed_port` (bind and close a local port).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. Batch the tar file lists so the command line stays under ~100 KB. **Step 4:** Run → PASS. Commit.

### Task 3: Notebook model

**Files:** Create `src/remarkable_sync/notebooks.py`; Test `tests/test_notebooks.py`

**Interfaces — Produces:**
- `@dataclass Page(id: str, number: int, rm_path: Path | None)` (`None` = blank page with no `.rm`)
- `@dataclass Notebook(id: str, name: str, folder: tuple[str, ...], kind: Literal["notebook","pdf","epub"], last_modified: datetime, pages: list[Page])`
- `notebooks.load(mirror: Path) -> list[Notebook]`: reads `<id>.metadata` (`visibleName`, `parent`, `type`, `deleted`, `lastModified` in ms) and `<id>.content` (`fileType`; page order from `cPages.pages[]` skipping entries with `deleted`, falling back to the legacy `pages: [ids]`). Excludes trash and deleted items, and their descendants.
- `notebooks.load_includes(path: Path) -> list[str]`; `notebooks.is_included(nb: Notebook, includes: list[str]) -> bool` (match on `'/'.join(folder + (name,))` equal to an entry or starting with `entry + '/'`, case-sensitive).
- Parents whose `.metadata` is missing are treated as root (seen on the real device).
- `notebooks.safe_name(name: str) -> str` and `notebooks.output_dir(nb, all_nbs, root) -> Path` (applies `safe_name` per folder segment; on a sibling collision, the older-created notebook keeps the plain name and the other gets ` (2)`).

- [ ] **Step 1: Failing tests** against `tests/fixtures/xochitl`: `test_loads_fixture_notebook_with_ordered_pages`; `test_folder_path_resolved`; `test_trashed_excluded`; `test_pdf_kind_and_annotated_pages_only`; `test_safe_name` with `"a/b:c"→"a-b-c"`, `".hidden"→"hidden"`, and an emoji kept as is; `test_duplicate_names_get_suffix`; `test_include_notebook_and_folder_prefix` (`'Work'` includes `Work/Design/X`, not `Workshop/Y`); `test_missing_parent_is_root`.
- [ ] **Step 2–4:** FAIL → implement → PASS. Commit.

### Task 4: Render and transcribe

**Files:** Create `src/remarkable_sync/render.py`, `src/remarkable_sync/transcribe.py`; Test `tests/test_render.py`, `tests/test_transcribe.py`

**Interfaces — Produces:**
- `render.render_png(rm_path: Path, out: Path) -> None` (rmc → SVG → cairosvg PNG on a white background, width 1404 px). `render.typed_text(rm_path) -> str` (typed text blocks only, `""` if none). Raises `render.UnsupportedFormat` for pre-v6 files.
- `transcribe.Transcriber(model: str, client=None)` with `.page(png: Path, typed_text: str, context: str) -> TranscriptResult`; `@dataclass TranscriptResult(ok: bool, markdown: str, reason: str)`. `context` is `"<notebook name>, page N"`.
- `transcribe.api_key() -> str | None` (env var, then Keychain, per the Global Constraints).

The transcription prompt (exact): "Transcribe this handwritten notebook page into Markdown. Keep the writer's structure: headings, lists, checkboxes (`- [ ]`/`- [x]`), arrows as →. For any drawing or diagram, add a short `> [drawing: …]` description of what it shows and how parts connect. Mark illegible words as `[?]`. Output only the Markdown." Typed text, when present, is appended as "Typed text on this page (exact): …".

- [ ] **Step 1: Failing tests:** `test_render_fixture_page_produces_nonblank_png` (the PNG exists and has >1% non-white pixels); `test_typed_text_extracted` (if the fixture has typed text); `test_transcribe_ok` (fake client returns text → `ok`, markdown equals that text); `test_transcribe_refusal` (fake response `stop_reason="refusal"` → `ok=False`, reason `"refused"`); `test_transcribe_api_error` (fake raises `anthropic.APIConnectionError` → `ok=False`, no exception); `test_missing_key_reason` (no key → `ok=False`, reason `"no API key"`, client never called).
- [ ] **Step 2–4:** FAIL → implement (calls `client.beta.messages.create` with the image block first, then the text; `max_tokens=16000`; fallbacks per the Global Constraints) → PASS. Commit.

### Task 5: Output writer and the sync pipeline

**Files:** Create `src/remarkable_sync/output.py`, `src/remarkable_sync/pipeline.py`; Test `tests/test_pipeline.py`

**Interfaces — Consumes:** Tasks 1–4. **Produces:**
- `output.write_page(dir: Path, page: Page, png_src: Path, md: str, meta: dict)`: the `.md` starts with YAML front matter (`notebook`, `folder`, `page`, `modified`, `image: page-NNN.png`).
- `output.write_indexes(root: Path, notebooks: list[Notebook])`: `index.md` per notebook (title, modified, page links); `INDEX.md` (one line per notebook, newest first: `- 2026-12-08 · Work/Design · [Auth flow](Work/Design/Auth flow/index.md) · 6 pages`).
- `pipeline.process(paths: Paths, changed: set[str], transcriber, includes: list[str]) -> Summary`: loads notebooks, keeps only included ones; renders and transcribes pages that aren't `page_done`; removes output dirs of notebooks that disappeared or moved (moving existing `.md`/`.png` to the new path instead of redoing them); writes indexes; saves state. `Summary(new_pages, pending_pages, removed_notebooks)`.

- [ ] **Step 1: Failing tests** (fixture mirror in `tmp_path`, fake transcriber): `test_first_run_writes_pages_and_indexes`; `test_second_run_no_transcriber_calls`; `test_changed_page_only_retranscribed`; `test_rename_moves_output_without_retranscribe`; `test_trashed_notebook_output_removed`; `test_failed_transcription_writes_pending_marker_and_retries_next_run`; `test_blank_page_skipped_from_transcription`; `test_not_included_notebook_never_transcribed`; `test_removed_include_deletes_output`.
- [ ] **Step 2–4:** FAIL → implement → PASS. Commit.

### Task 6: CLI, launchd install and agent instructions

**Files:** Create `src/remarkable_sync/cli.py`, `README.md`; Test `tests/test_cli.py`

**Interfaces — Produces:** `remarkable-sync run [--verbose]`, `remarkable-sync install`, `remarkable-sync uninstall`, `remarkable-sync set-key` (prompts with `getpass`, stores in the Keychain), `remarkable-sync status` (last sync, page counts, pending count), `remarkable-sync list`, `remarkable-sync include <path>`, `remarkable-sync exclude <path>`.

- `run`: takes the lock (exit 0 if held) → `is_reachable` (exit 0 quietly if not) → `sync_mirror` → `process` → logs one summary line. On `AuthError`, logs the re-key message at most once per hour (timestamp kept in state).
- `install`: writes `~/Library/LaunchAgents/com.remarkable-sync.plist` (`StartInterval` 120, `RunAtLoad` true, `ProgramArguments` = absolute path to the venv's `remarkable-sync` + `run`, stdout/stderr to the log file), then `launchctl bootstrap gui/$UID <plist>`.

- [ ] **Step 1: Failing tests:** `test_run_exits_quietly_when_unreachable` (no log line written); `test_run_skips_when_locked`; `test_auth_error_logged_once_per_hour`; `test_plist_contents` (generated plist parses with `plistlib` and has the expected keys and no API key in it).
- [ ] **Step 2–4:** FAIL → implement → PASS. Commit.
- [ ] **Step 5: Live check with the tablet plugged in:** `uv run remarkable-sync set-key`, then `uv run remarkable-sync run --verbose`. Expect `~/notes/remarkable/INDEX.md` to exist and the page Markdown to read correctly against the PNGs. Spot-check 3 pages with the user.
- [ ] **Step 6:** `remarkable-sync install`. Unplug, plug back in, edit a page on the tablet; within ~2 minutes only that page should be re-transcribed (check the log).
- [ ] **Step 7: Agent wiring.** Show the user the snippet below and get their OK before appending it to `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md`:
  > My handwritten reMarkable notes are synced to `~/notes/remarkable/`. Start at `INDEX.md` (newest first). Each page has a `.md` transcription and a `.png` of the original; open the PNG when a drawing matters or the transcription has `[?]`.
- [ ] **Step 8:** README (setup: ssh-copy-id, set-key, install; re-key after firmware updates). Commit.
