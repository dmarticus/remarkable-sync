"""Write page files and the indexes agents start from."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from .notebooks import Notebook, Page

BLANK_BODY = "_(blank page)_"


def page_stem(page: Page) -> str:
    return f"page-{page.number:03d}"


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _yaml_str(s: str) -> str:
    if s == "" or any(c in s for c in ':#{}[],&*?|<>=!%@`"\'') or s.strip() != s:
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return s


def page_markdown(nb: Notebook, page: Page, body: str, has_image: bool) -> str:
    lines = [
        "---",
        f"notebook: {_yaml_str(nb.name)}",
        f"folder: {_yaml_str('/'.join(nb.folder))}",
        f"page: {page.number}",
        f"modified: {nb.last_modified.isoformat(timespec='seconds')}",
    ]
    if has_image:
        lines.append(f"image: {page_stem(page)}.png")
    lines += ["---", "", body.strip(), ""]
    return "\n".join(lines)


def write_page(dir: Path, page: Page, png_src: Path | None, md: str) -> None:
    stem = page_stem(page)
    if png_src is not None:
        dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(png_src, dir / f".{stem}.png.tmp")
        os.replace(dir / f".{stem}.png.tmp", dir / f"{stem}.png")
    _atomic_write(dir / f"{stem}.md", md.encode())


def _preview(body: str) -> str:
    for line in body.splitlines():
        line = line.strip().lstrip("#>-*[] x").strip()
        if line and not line.startswith("<!--"):
            return line[:80]
    return ""


def _md_link(text: str, dest: str) -> str:
    """A Markdown link that survives spaces, brackets and angle brackets in names."""
    text = text.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]").replace("<", "\\<")
    dest = dest.replace("<", "%3C").replace(">", "%3E")
    return f"[{text}](<{dest}>)"


def write_indexes(root: Path, entries: list[tuple[Notebook, Path, list[tuple[Page, str]]]]) -> None:
    """entries: (notebook, its output dir, [(page, body text)])."""
    root.mkdir(parents=True, exist_ok=True)
    for nb, dir, pages in entries:
        lines = [f"# {nb.name}", ""]
        if nb.folder:
            lines.append(f"Folder: {'/'.join(nb.folder)}  ")
        lines += [f"Modified: {nb.last_modified.isoformat(timespec='seconds')}  ", f"Kind: {nb.kind}", ""]
        for page, body in pages:
            preview = _preview(body)
            lines.append(f"- [Page {page.number}]({page_stem(page)}.md)" + (f" — {preview}" if preview else ""))
        _atomic_write(dir / "index.md", ("\n".join(lines) + "\n").encode())

    out = [
        "# reMarkable notes",
        "",
        "Handwritten notes synced from a reMarkable tablet, newest first. Each notebook folder has an",
        "`index.md`; each page has a `.md` transcription and a `.png` of the original page.",
        "",
    ]
    if not entries:
        out.append("No notebooks are included yet. Add some with `remarkable-sync include <name>`.")
    for nb, dir, pages in sorted(entries, key=lambda e: (e[0].last_modified, e[0].path), reverse=True):
        rel = dir.relative_to(root).as_posix()
        folder = "/".join(nb.folder) or "(top level)"
        out.append(
            f"- {nb.last_modified.date().isoformat()} · {folder} · {_md_link(nb.name, f"{rel}/index.md")} · {len(pages)} pages"
        )
    _atomic_write(root / "INDEX.md", ("\n".join(out) + "\n").encode())
