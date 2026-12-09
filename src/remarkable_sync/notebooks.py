"""Turn the raw xochitl mirror into notebooks, folders and ordered pages."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

Kind = Literal["notebook", "pdf", "epub"]


@dataclass(frozen=True)
class Page:
    id: str
    number: int  # 1-based position in the document (PDF page number for PDFs)
    rm_path: Path | None  # None = blank page with no strokes


@dataclass(frozen=True)
class Notebook:
    id: str
    name: str
    folder: tuple[str, ...]
    kind: Kind
    last_modified: datetime
    created: int
    pages: list[Page]

    @property
    def path(self) -> str:
        return "/".join(self.folder + (self.name,))


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _ordered_page_ids(content: dict) -> list[str]:
    cpages = (content.get("cPages") or {}).get("pages")
    if cpages is not None:
        live = [p for p in cpages if not p.get("deleted")]
        live.sort(key=lambda p: (p.get("idx") or {}).get("value", ""))
        return [p["id"] for p in live]
    return list(content.get("pages") or [])


def load(mirror: Path) -> list[Notebook]:
    mirror = Path(mirror)
    metas = {p.stem: m for p in mirror.glob("*.metadata") if (m := _read_json(p)) is not None}

    def ancestry(id_: str) -> tuple[tuple[str, ...], bool]:
        """(folder names from root, is_trashed)."""
        names: list[str] = []
        seen = set()
        parent = metas[id_].get("parent", "")
        while parent and parent not in seen:
            if parent == "trash":
                return (), True
            seen.add(parent)
            pm = metas.get(parent)
            if pm is None:  # dangling parent: treat as root
                break
            if pm.get("deleted"):
                return (), True
            names.append(pm.get("visibleName", ""))
            parent = pm.get("parent", "")
        return tuple(reversed(names)), False

    out: list[Notebook] = []
    for id_, m in metas.items():
        if m.get("type") != "DocumentType" or m.get("deleted"):
            continue
        folder, trashed = ancestry(id_)
        if trashed:
            continue
        content = _read_json(mirror / f"{id_}.content") or {}
        kind = content.get("fileType") or "notebook"
        if kind not in ("notebook", "pdf", "epub"):
            kind = "notebook"
        pages = []
        for n, pid in enumerate(_ordered_page_ids(content), start=1):
            rm = mirror / id_ / f"{pid}.rm"
            rm_path = rm if rm.is_file() else None
            if kind != "notebook" and rm_path is None:
                continue  # unannotated PDF/EPUB page: nothing of the user's on it
            pages.append(Page(id=pid, number=n, rm_path=rm_path))
        out.append(
            Notebook(
                id=id_,
                name=m.get("visibleName", "untitled"),
                folder=folder,
                kind=kind,
                last_modified=datetime.fromtimestamp(int(m.get("lastModified", 0)) / 1000, tz=timezone.utc),
                created=int(m.get("createdTime") or m.get("lastModified") or 0),
                pages=pages,
            )
        )
    return out


def safe_name(name: str) -> str:
    s = re.sub(r"[/:\x00-\x1f]", "-", name).strip().lstrip(".").strip()
    return s or "untitled"


def output_dir(nb: Notebook, all_nbs: list[Notebook], root: Path) -> Path:
    parent = Path(root, *(safe_name(f) for f in nb.folder))
    key = safe_name(nb.name).casefold()  # macOS filesystems are case-insensitive
    siblings = sorted(
        (o for o in all_nbs if o.folder == nb.folder and safe_name(o.name).casefold() == key),
        key=lambda o: (o.created, o.id),
    )
    # A subfolder with the same name already owns the plain directory.
    folder_clash = any(
        len(o.folder) > len(nb.folder)
        and o.folder[: len(nb.folder)] == nb.folder
        and safe_name(o.folder[len(nb.folder)]).casefold() == key
        for o in all_nbs
    )
    rank = [o.id for o in siblings].index(nb.id) + (1 if folder_clash else 0)
    name = safe_name(nb.name) if rank == 0 else f"{safe_name(nb.name)} ({rank + 1})"
    return parent / name


def load_includes(path: Path) -> list[str]:
    try:
        lines = Path(path).read_text().splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        line = line.split("#", 1)[0].strip().strip("/").strip()
        if line:
            out.append(line)
    return out


def is_included(nb: Notebook, includes: list[str]) -> bool:
    p = nb.path
    return any(p == e or p.startswith(e + "/") for e in includes)
