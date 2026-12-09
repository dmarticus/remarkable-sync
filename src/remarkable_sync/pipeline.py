"""From the raw mirror to ~/notes/remarkable, doing as little work as possible."""

from __future__ import annotations

import hashlib
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path

from . import notebooks as nbs
from . import output, render
from .config import Paths
from .state import State

log = logging.getLogger(__name__)
BLANK_HASH = "blank"


@dataclass
class Summary:
    new_pages: int = 0
    pending_pages: int = 0
    removed_notebooks: int = 0


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _body_of(md_path: Path) -> str | None:
    try:
        text = md_path.read_text()
    except FileNotFoundError:
        return None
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
    if not root.is_dir():
        return
    for d in sorted((d for d in root.rglob("*") if d.is_dir()), key=lambda d: len(d.parts), reverse=True):
        if not any(d.iterdir()):
            d.rmdir()


def _is_dirty(nb, rel_dir: str, prev: dict, changed: set[str], root: Path) -> bool:
    if not prev:
        return True
    if any(c == f"./{nb.id}" or c.startswith(f"./{nb.id}.") or c.startswith(f"./{nb.id}/") for c in changed):
        return True
    if {str(Path(e["out_path"]).parent) for e in prev.values()} != {rel_dir}:
        return True
    if set(prev) != {p.id for p in nb.pages}:
        return True
    return any(e["status"] != "done" or not (root / e["out_path"]).is_file() for e in prev.values())


def _build_notebook(nb, staging: Path, prev: dict, root: Path, transcriber, summary: Summary):
    """Write every page of `nb` into `staging`. Returns [(page, body, hash, status)]."""
    staging.mkdir(parents=True)
    results = []
    for page in nb.pages:
        stem = output.page_stem(page)
        has_ink = False
        if page.rm_path is not None:
            try:
                has_ink = render.has_content(page.rm_path)
            except render.UnsupportedFormat:
                body = "<!-- transcription pending: unsupported page format (pre-3.0 firmware) -->"
                (staging / f"{stem}.md").write_text(output.page_markdown(nb, page, body, has_image=False))
                results.append((page, body, "unsupported", "pending"))
                summary.pending_pages += 1
                continue
        if not has_ink:
            body = output.BLANK_BODY
            output.write_page(staging, page, None, output.page_markdown(nb, page, body, has_image=False))
            results.append((page, body, BLANK_HASH, "done"))
            continue

        h = _sha(page.rm_path)
        png = staging / f"{stem}.png"
        old = prev.get(page.id)
        old_body = _body_of(root / old["out_path"]) if old and old["hash"] == h and old["status"] == "done" else None
        old_png = (root / old["out_path"]).with_suffix(".png") if old_body is not None else None

        if old_png is not None and old_png.is_file():
            shutil.copyfile(old_png, png)
        else:
            render.render_png(page.rm_path, png)

        if old_body is not None:
            body, status = old_body, "done"
        else:
            typed = render.typed_text(page.rm_path)
            r = transcriber.page(png, typed, f"{nb.name}, page {page.number}")
            if r.ok:
                body, status = r.markdown, "done"
                summary.new_pages += 1
            else:
                body = f"<!-- transcription pending: {r.reason} -->"
                if typed:
                    body += "\n\n" + typed
                status = "pending"
                summary.pending_pages += 1
                log.warning("transcription pending for %s page %d: %s", nb.path, page.number, r.reason)
        (staging / f"{stem}.md").write_text(output.page_markdown(nb, page, body, has_image=True))
        results.append((page, body, h, status))
    return results


def process(paths: Paths, changed: set[str], transcriber, includes: list[str]) -> Summary:
    root = paths.output_root
    root.mkdir(parents=True, exist_ok=True)
    state = State.load(paths.state_file)
    summary = Summary()

    all_nbs = nbs.load(paths.mirror)
    included = sorted((nb for nb in all_nbs if nbs.is_included(nb, includes)), key=lambda nb: nb.path)
    included_ids = {nb.id for nb in included}

    # Drop notebooks that are gone, trashed or no longer included.
    for nb_id in sorted(state.notebook_ids() - included_ids):
        for d in {(root / e["out_path"]).parent for e in state.pages_by_notebook(nb_id).values()}:
            _remove_dir(root, d)
        state.forget_notebook(nb_id)
        summary.removed_notebooks += 1
    state.save(paths.state_file)

    entries = []
    for nb in included:
        dir = nbs.output_dir(nb, all_nbs, root)
        rel_dir = dir.relative_to(root).as_posix()
        prev = state.pages_by_notebook(nb.id)

        if not _is_dirty(nb, rel_dir, prev, changed, root):
            pages = [(p, _body_of(dir / f"{output.page_stem(p)}.md") or "") for p in nb.pages]
            entries.append((nb, dir, pages))
            continue

        staging = root / f".staging-{nb.id}"
        _remove_dir(root, staging)
        try:
            results = _build_notebook(nb, staging, prev, root, transcriber, summary)
            for d in {(root / e["out_path"]).parent for e in prev.values()} | {dir}:
                _remove_dir(root, d)
            dir.parent.mkdir(parents=True, exist_ok=True)
            staging.rename(dir)
        finally:
            _remove_dir(root, staging)

        state.forget_notebook(nb.id)
        for page, _, h, status in results:
            state.mark(page.id, h, status, f"{rel_dir}/{output.page_stem(page)}.md", notebook_id=nb.id)
        state.save(paths.state_file)
        entries.append((nb, dir, [(p, body) for p, body, _, _ in results]))

    _prune_empty(root)
    output.write_indexes(root, entries)
    state.save(paths.state_file)
    return summary
