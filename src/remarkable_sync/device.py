"""Read-only access to the tablet over USB SSH.

The tablet has no rsync, so we list files with `find`/`stat` and stream the
changed ones back with `tar -c`. Nothing is ever written to the tablet.
"""

from __future__ import annotations

import logging
import os
import shlex
import shutil
import socket
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import Callable

from .config import HOST, REMOTE_ROOT, SSH_KEY

# Only what we need: metadata, page order and pen strokes (not PDFs, EPUBs or thumbnails).
log = logging.getLogger(__name__)
SYNCED_SUFFIXES = (".metadata", ".content", ".rm")
LIST_CMD = (
    f"cd {REMOTE_ROOT} && find . -type f "
    "\\( -name '*.metadata' -o -name '*.content' -o -name '*.rm' \\) "
    "-exec stat -c '%n|%Y|%s' {} +"
)
LIST_TIMEOUT = 60
TAR_TIMEOUT = 900
_MAX_ARGS_BYTES = 100_000

Listing = dict[str, tuple[int, int]]
Runner = Callable[..., subprocess.CompletedProcess]


class DeviceError(Exception):
    pass


class AuthError(DeviceError):
    pass


class HostKeyError(DeviceError):
    pass


def is_reachable(host: str = HOST, port: int = 22, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _classify(returncode: int, stderr: bytes) -> DeviceError:
    text = stderr.decode(errors="replace").strip()
    if "Permission denied" in text:
        return AuthError(text)
    if "Host key verification failed" in text or "HOST IDENTIFICATION HAS CHANGED" in text:
        return HostKeyError(
            "the tablet's SSH host key changed (usually after a firmware update). "
            f"If you trust it, run: ssh-keygen -R {HOST}"
        )
    return DeviceError(f"ssh exited {returncode}: {text}")


def _ssh(cmd: str, stdout=subprocess.PIPE) -> subprocess.CompletedProcess:
    timeout = LIST_TIMEOUT if stdout is subprocess.PIPE else TAR_TIMEOUT
    try:
        proc = subprocess.run(
            [
                "ssh", "-i", str(SSH_KEY),
                "-o", "BatchMode=yes",
                "-o", "ConnectTimeout=5",
                "-o", "ServerAliveInterval=5",
                "-o", "ServerAliveCountMax=3",
                "-o", "StrictHostKeyChecking=accept-new",
                f"root@{HOST}", cmd,
            ],
            stdout=stdout,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        raise DeviceError(f"ssh timed out after {timeout}s") from e
    if proc.returncode != 0:
        raise _classify(proc.returncode, proc.stderr)
    return proc


def list_remote(run: Runner = _ssh) -> Listing:
    out = run(LIST_CMD).stdout.decode()
    listing: Listing = {}
    for line in out.splitlines():
        if not line.strip():
            continue
        name, mtime, size = line.rsplit("|", 2)
        listing[name] = (int(mtime), int(size))
    return listing


def _batches(paths: list[str]) -> list[list[str]]:
    batches, cur, size = [], [], 0
    for p in paths:
        q = len(shlex.quote(p)) + 1
        if cur and size + q > _MAX_ARGS_BYTES:
            batches.append(cur)
            cur, size = [], 0
        cur.append(p)
        size += q
    if cur:
        batches.append(cur)
    return batches


def _local_matches(mirror: Path, rel: str, remote: tuple[int, int]) -> bool:
    try:
        st = (mirror / rel).stat()
    except FileNotFoundError:
        return False
    return (int(st.st_mtime), st.st_size) == remote


def _fetch_batch(mirror: Path, batch: list[str], listing: Listing, run: Runner) -> None:
    """Fetch one batch into a staging dir, verify it, then move it into the mirror."""
    staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=mirror.parent))
    try:
        cmd = f"cd {REMOTE_ROOT} && tar -cf - -- " + " ".join(shlex.quote(p) for p in batch)
        archive = staging / ".batch.tar"
        with open(archive, "wb") as f:
            run(cmd, stdout=f)
        try:
            with tarfile.open(archive) as tf:
                tf.extractall(staging, filter="data")
        except (tarfile.TarError, EOFError, OSError) as e:
            raise DeviceError(f"incomplete copy from tablet: {e}") from e
        archive.unlink()
        for p in batch:
            local = staging / p
            if not local.is_file() or local.stat().st_size != listing[p][1]:
                raise DeviceError(f"incomplete copy from tablet: {p}")
        for p in batch:
            dest = mirror / p
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.utime(staging / p, (listing[p][0], listing[p][0]))
            os.replace(staging / p, dest)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _doc_id(rel: str) -> str:
    """'./<id>.metadata', './<id>.content' or './<id>/<page>.rm' -> '<id>'."""
    first = rel.removeprefix("./").split("/", 1)[0]
    return first.split(".", 1)[0]


def sync_mirror(mirror: Path, previous: Listing, run: Runner = _ssh) -> tuple[Listing, set[str]]:
    """Bring `mirror` in line with the tablet. Returns (new listing, changed relpaths).

    Each batch is staged and verified before it is moved into the mirror, so a pulled
    cable never leaves half-written files, and finished batches are kept for next time.
    A local file is up to date when its (mtime, size) matches the tablet's; `previous`
    only contributes deletions.
    """
    mirror = Path(mirror)
    mirror.mkdir(parents=True, exist_ok=True)
    listing = list_remote(run)

    to_fetch = sorted(p for p, v in listing.items() if not _local_matches(mirror, p, v))
    # Only files of notebooks still on the tablet are deleted (a removed page, say).
    # A notebook that vanishes outright (factory reset, a different tablet) keeps
    # its local copy and so its notes; deleting on the tablet goes through the
    # trash, which the pipeline already honours.
    live = {_doc_id(p) for p in listing}
    removed = {p for p in previous if p not in listing and _doc_id(p) in live}
    for f in mirror.rglob("*"):
        if f.is_file():
            rel = "./" + f.relative_to(mirror).as_posix()
            if rel not in listing and _doc_id(rel) in live:
                removed.add(rel)
    if gone := {_doc_id(p) for p in previous} - live:
        log.warning("%d notebook(s) no longer on the tablet; keeping their notes", len(gone))

    for batch in _batches(to_fetch):
        _fetch_batch(mirror, batch, listing, run)

    for p in removed:
        (mirror / p).unlink(missing_ok=True)
    for d in sorted((d for d in mirror.rglob("*") if d.is_dir()), key=lambda d: len(d.parts), reverse=True):
        if not any(d.iterdir()):
            d.rmdir()

    return listing, set(to_fetch) | removed
