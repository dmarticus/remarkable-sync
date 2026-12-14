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


def assign_dirs(all_nbs: list[Notebook], root: Path) -> dict[str, Path]:
    """Give every notebook a distinct output directory.

    Collisions are judged on the final path, case-folded (macOS filesystems are
    case-insensitive), so `Work/X` and `work/X`, or `a:b` and `a-b`, never share a
    directory. Within a clash the older notebook keeps the plain name; a folder of
    the same name always wins over a notebook.
    """
    def segs(nb: Notebook) -> tuple[str, ...]:
        return tuple(safe_name(f) for f in nb.folder) + (safe_name(nb.name),)

    folder_keys = {
        tuple(s.casefold() for s in segs(nb)[:i]) for nb in all_nbs for i in range(1, len(nb.folder) + 1)
    }
    groups: dict[tuple[str, ...], list[Notebook]] = {}
    for nb in all_nbs:
        groups.setdefault(tuple(s.casefold() for s in segs(nb)), []).append(nb)

    out: dict[str, Path] = {}
    for key, members in groups.items():
        members.sort(key=lambda o: (o.created, o.id))
        offset = 1 if key in folder_keys else 0
        for rank, nb in enumerate(members, start=offset):
            *parents, name = segs(nb)
            out[nb.id] = Path(root, *parents, name if rank == 0 else f"{name} ({rank + 1})")
    return out


def output_dir(nb: Notebook, all_nbs: list[Notebook], root: Path) -> Path:
    return assign_dirs(all_nbs, root)[nb.id]


def load_includes(path: Path) -> list[str]:
    try:
        lines = Path(path).read_text().splitlines()
    except FileNotFoundError:
        return []
    return [e for line in lines if (e := include_entry(line))]


def include_entry(line: str) -> str | None:
    """The notebook or folder a line of the include file names, or None.

    Only a line starting with `#` is a comment, so names like "C# notes" work.
    """
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    return line.strip("/").strip() or None


def is_included(nb: Notebook, includes: list[str]) -> bool:
    p = nb.path
    return any(p == e or p.startswith(e + "/") for e in includes)
