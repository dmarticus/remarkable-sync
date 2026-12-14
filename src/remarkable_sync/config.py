"""Fixed locations and device constants."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

HOST = "10.11.99.1"
REMOTE_ROOT = "/home/root/.local/share/remarkable/xochitl"
SSH_KEY = Path.home() / ".ssh" / "remarkable"
DEFAULT_MODEL = "claude-opus-5-5"


def model() -> str:
    return os.environ.get("REMARKABLE_SYNC_MODEL", DEFAULT_MODEL)


@dataclass(frozen=True)
class Paths:
    output_root: Path
    data_root: Path
    mirror: Path
    state_file: Path
    lock_file: Path
    log_file: Path
    include_file: Path

    @classmethod
    def under(cls, output_root: Path, data_root: Path, log_file: Path, include_file: Path | None = None) -> "Paths":
        return cls(
            output_root=output_root,
            data_root=data_root,
            mirror=data_root / "mirror",
            state_file=data_root / "state.json",
            lock_file=data_root / "lock",
            log_file=log_file,
            include_file=include_file or data_root / "include.txt",
        )


def default_paths() -> Paths:
    # REMARKABLE_SYNC_HOME keeps everything in one folder, apart from your real setup
    # (used for demos and trying things out).
    if alt := os.environ.get("REMARKABLE_SYNC_HOME"):
        root = Path(alt).expanduser()
        return Paths.under(root / "notes", root / "data", root / "sync.log", root / "include.txt")
    home = Path.home()
    return Paths.under(
        output_root=home / "notes" / "remarkable",
        data_root=home / "Library" / "Application Support" / "remarkable-sync",
        log_file=home / "Library" / "Logs" / "remarkable-sync.log",
        include_file=home / ".config" / "remarkable-sync" / "include.txt",
    )
