"""From the raw mirror to ~/notes/remarkable, doing as little work as possible.

Design notes:
- Every transcription is written to a cache keyed by page id and content hash
  (`<data>/cache/<page id>-<sha>.done.md`)
  the moment it comes back, so finished work is never paid for twice: not after a
  crash, an exclude/include round-trip, or a rename.
- Whether a page needs work is decided from hashes and state, not from what the last
  copy reported as changed, so an interrupted run catches up by itself.
- Output is rebuilt per notebook in a staging dir. All staging dirs are built before
  any output dir is removed, then old dirs are removed and staging dirs moved in, so
  notebooks that trade places can never read or delete each other's files.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from . import notebooks as nbs
from . import output, render
from .config import Paths
from .state import State

log = logging.getLogger(__name__)
BLANK_HASH = "blank"
RETRY_BASE_S = 120
RETRY_MAX_S = 6 * 3600
TERMINAL_REASONS = ("refused", "truncated")


@dataclass
class Summary:
    new_pages: int = 0
    pending_pages: int = 0
    removed_notebooks: int = 0


class Cache:
    def __init__(self, dir: Path):
        self.dir = dir

    def _path(self, h: str, kind: str) -> Path:
        return self.dir / f"{h}.{kind}.md"

    def get(self, h: str, kind: str = "done") -> str | None:
        try:
            return self._path(h, kind).read_text()
        except FileNotFoundError:
            return None

    def put(self, h: str, body: str, kind: str = "done") -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        output._atomic_write(self._path(h, kind), body.encode())


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _body_of(md_path: Path) -> str:
    try:
        text = md_path.read_text()
    except FileNotFoundError:
        return ""
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            text = text[end + 5 :]
    return text.strip()


def _inside(root: Path, p: Path) -> bool:
    root, p = root.resolve(), p.resolve()
    return p != root and root in p.parents


def _remove_dir(root: Path, d: Path) -> None:
    if _inside(root, d) and d.is_dir():
        shutil.rmtree(d)


def _prune_empty(root: Path) -> None:
    for d in sorted((d for d in root.rglob("*") if d.is_dir()), key=lambda d: len(d.parts), reverse=True):
        if not any(d.iterdir()):
            d.rmdir()


def _page_hash(page: nbs.Page) -> str:
    return _sha(page.rm_path) if page.rm_path is not None else BLANK_HASH


def _needs_work(nb, rel_dir: str, prev: dict, state: State, root: Path, now: float) -> bool:
    if state.dirs.get(nb.id) != rel_dir or set(prev) != {p.id for p in nb.pages}:
        return True
    for page in nb.pages:
        e = prev[page.id]
        out = f"{rel_dir}/{output.page_stem(page)}.md"
        if e["out_path"] != out or not (root / out).is_file():
            return True
        try:
            if e["hash"] != _page_hash(page):
                return True
        except OSError:
            return True
        if e["status"] == "pending" and e.get("next_retry", 0) <= now:
            return True
    return False


def _build_page(nb, page, staging: Path, prev: dict, cache: Cache, transcriber, summary: Summary, now: float):
    """Write one page into staging. Returns (body, hash, status, attempts, next_retry)."""
    old = prev.get(page.id) or {}
    h = BLANK_HASH
    try:
        h = _page_hash(page)
        if page.rm_path is None or not render.has_content(page.rm_path):
            body = output.BLANK_BODY
            output.write_page(staging, page, None, output.page_markdown(nb, page, body, has_image=False))
            return body, BLANK_HASH, "done", 0, 0.0

        png = staging / f"{output.page_stem(page)}.png"
        render.render_png(page.rm_path, png)

        key = f"{page.id}-{h}"
        cached = cache.get(key)
        same = old.get("hash") == h
        if cached is not None:
            result = (cached, "done", 0, 0.0)
        elif same and (old.get("status") == "failed" or (old.get("status") == "pending" and old.get("next_retry", 0) > now)):
            note = cache.get(key, "note") or "<!-- transcription pending -->"
            result = (note, old["status"], old.get("attempts", 0), old.get("next_retry", 0.0))
        else:
            typed = render.typed_text(page.rm_path)
            r = transcriber.page(png, typed, f"{nb.name}, page {page.number}")
            if r.ok:
                cache.put(key, r.markdown)
                summary.new_pages += 1
                result = (r.markdown, "done", 0, 0.0)
            else:
                attempts = (old.get("attempts", 0) if same else 0) + 1
                if r.reason in TERMINAL_REASONS:
                    note = (r.markdown + "\n\n" if r.markdown else "") + f"<!-- transcription failed: {r.reason} -->"
                    status, next_retry = "failed", 0.0
                else:
                    note = f"<!-- transcription pending: {r.reason} -->"
                    status, next_retry = "pending", now + min(RETRY_BASE_S * 2**attempts, RETRY_MAX_S)
                if typed:
                    note += "\n\n" + typed
                cache.put(key, note, "note")
                log.warning("transcription %s for %s page %d: %s", status, nb.path, page.number, r.reason)
                result = (note, status, attempts, next_retry)
        body, status, attempts, next_retry = result
        output.write_page(staging, page, None, output.page_markdown(nb, page, body, has_image=True))
    except Exception as e:  # one bad page must never block the rest
        attempts = old.get("attempts", 0) + 1
        body = f"<!-- transcription pending: render failed: {type(e).__name__}: {e} -->"
        status, next_retry = "pending", now + min(RETRY_BASE_S * 2**attempts, RETRY_MAX_S)
        log.warning("could not process %s page %d: %s: %s", nb.path, page.number, type(e).__name__, e)
        output.write_page(staging, page, None, output.page_markdown(nb, page, body, has_image=False))
    if status != "done":
        summary.pending_pages += 1
    return body, h, status, attempts, next_retry


def process(paths: Paths, changed: set[str], transcriber, includes: list[str], now: float | None = None) -> Summary:
    """Bring the output tree in line with the mirror for the included notebooks.

    `changed` (files the last copy touched) is accepted for logging only; what needs
    work is decided from page hashes and state so an interrupted run self-heals.
    """
    now = time.time() if now is None else now
    root = paths.output_root
    root.mkdir(parents=True, exist_ok=True)
    state = State.load(paths.state_file)
    cache = Cache(paths.data_root / "cache")
    summary = Summary()

    all_nbs = nbs.load(paths.mirror)
    dirs = nbs.assign_dirs(all_nbs, root)
    included = sorted(
        (nb for nb in all_nbs if nb.pages and nbs.is_included(nb, includes)), key=lambda nb: nb.path
    )
    included_ids = {nb.id for nb in included}

    # Phase 1: build every notebook that needs work into its own staging dir.
    built: list[tuple] = []  # (nb, staging, rel_dir, results)
    entries: dict[str, tuple] = {}
    for nb in included:
        rel_dir = dirs[nb.id].relative_to(root).as_posix()
        prev = state.pages_by_notebook(nb.id)
        if not _needs_work(nb, rel_dir, prev, state, root, now):
            entries[nb.id] = (nb, dirs[nb.id], [(p, _body_of(dirs[nb.id] / f"{output.page_stem(p)}.md")) for p in nb.pages])
            continue
        staging = root / f".staging-{nb.id}"
        _remove_dir(root, staging)
        staging.mkdir(parents=True)
        try:
            results = [(p, *_build_page(nb, p, staging, prev, cache, transcriber, summary, now)) for p in nb.pages]
        except BaseException:
            _remove_dir(root, staging)
            for _, s, _, _ in built:
                _remove_dir(root, s)
            raise
        built.append((nb, staging, rel_dir, results))
        entries[nb.id] = (nb, dirs[nb.id], [(p, body) for p, body, *_ in results])

    # Phase 2: remove every directory that is being replaced or retired...
    gone = sorted(state.notebook_ids() - included_ids)
    doomed = {root / state.dirs[i] for i in gone if i in state.dirs}
    doomed |= {(root / e["out_path"]).parent for i in gone for e in state.pages_by_notebook(i).values()}
    for nb, _, rel_dir, _ in built:
        doomed.add(root / rel_dir)
        if nb.id in state.dirs:
            doomed.add(root / state.dirs[nb.id])
    for d in doomed:
        _remove_dir(root, d)

    # ...then move the new ones in.
    for nb, staging, rel_dir, results in built:
        (root / rel_dir).parent.mkdir(parents=True, exist_ok=True)
        staging.rename(root / rel_dir)
        state.forget_notebook(nb.id)
        state.dirs[nb.id] = rel_dir
        for page, _, h, status, attempts, next_retry in results:
            state.mark(
                page.id, h, status, f"{rel_dir}/{output.page_stem(page)}.md",
                notebook_id=nb.id, attempts=attempts, next_retry=next_retry,
            )
    for i in gone:
        state.forget_notebook(i)
        summary.removed_notebooks += 1

    _prune_empty(root)
    output.write_indexes(root, [entries[nb.id] for nb in included])
    state.save(paths.state_file)
    return summary
