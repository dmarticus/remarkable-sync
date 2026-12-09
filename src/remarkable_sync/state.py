"""Persistent sync state and the single-run lock."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Literal

Status = Literal["done", "pending", "failed"]


@dataclass
class State:
    # page_id -> {"hash", "status", "out_path", "notebook_id"}
    pages: dict[str, dict] = field(default_factory=dict)
    # remote relpath -> (mtime, size)
    remote_listing: dict[str, tuple[int, int]] = field(default_factory=dict)
    # free-form timestamps etc. (e.g. last auth-error log time)
    meta: dict[str, float] = field(default_factory=dict)
    # notebook_id -> output dir (relative to the output root) it currently owns
    dirs: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> "State":
        try:
            raw = json.loads(Path(path).read_text())
        except FileNotFoundError:
            return cls()
        return cls(
            pages=raw.get("pages", {}),
            remote_listing={k: tuple(v) for k, v in raw.get("remote_listing", {}).items()},
            meta=raw.get("meta", {}),
            dirs=raw.get("dirs", {}),
        )

    def save(self, path: Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".state-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(
                    {"pages": self.pages, "remote_listing": self.remote_listing, "meta": self.meta, "dirs": self.dirs},
                    f,
                    indent=1,
                    sort_keys=True,
                )
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise

    def page_done(self, page_id: str, rm_hash: str) -> bool:
        entry = self.pages.get(page_id)
        return bool(entry) and entry["hash"] == rm_hash and entry["status"] == "done"

    def mark(
        self,
        page_id: str,
        rm_hash: str,
        status: Status,
        out_path: str,
        *,
        notebook_id: str,
        attempts: int = 0,
        next_retry: float = 0.0,
    ) -> None:
        self.pages[page_id] = {
            "hash": rm_hash,
            "status": status,
            "out_path": out_path,
            "notebook_id": notebook_id,
            "attempts": attempts,
            "next_retry": next_retry,
        }

    def any_due(self, now: float) -> bool:
        return any(e["status"] == "pending" and e.get("next_retry", 0) <= now for e in self.pages.values())

    def pages_by_notebook(self, notebook_id: str) -> dict[str, dict]:
        return {pid: e for pid, e in self.pages.items() if e["notebook_id"] == notebook_id}

    def notebook_ids(self) -> set[str]:
        return {e["notebook_id"] for e in self.pages.values()} | set(self.dirs)

    def forget_notebook(self, notebook_id: str) -> None:
        for pid in list(self.pages_by_notebook(notebook_id)):
            del self.pages[pid]
        self.dirs.pop(notebook_id, None)


@contextmanager
def run_lock(path: Path) -> Iterator[bool]:
    """Non-blocking exclusive lock; yields False if another run holds it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
