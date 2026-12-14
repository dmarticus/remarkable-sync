"""remarkable-sync command line."""

from __future__ import annotations

import argparse
import logging
import os
import plistlib
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from . import device, notebooks as nbs, pipeline
from .config import default_paths, model
from .state import State, run_lock
from .transcribe import KEYCHAIN_ACCOUNT, KEYCHAIN_SERVICE, Transcriber

log = logging.getLogger("remarkable_sync")
LABEL = "com.remarkable-sync"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
AUTH_LOG_INTERVAL = 3600


def make_transcriber() -> Transcriber:
    return Transcriber(model())


@contextmanager
def _logging_to(log_file: Path, verbose: bool = False):
    log_file.parent.mkdir(parents=True, exist_ok=True)
    handlers = [logging.FileHandler(log_file)]
    if verbose:
        handlers.append(logging.StreamHandler(sys.stderr))
    for h in handlers:
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(h)
    log.setLevel(logging.INFO)
    try:
        yield
    finally:
        for h in handlers:
            log.removeHandler(h)
            h.close()


def _publish(paths) -> pipeline.Summary:
    """Rebuild the output from the local mirror (no device needed)."""
    return pipeline.process(paths, set(), make_transcriber(), nbs.load_includes(paths.include_file))


def _log_throttled(paths, state: State, kind: str, level: int, msg: str, *args) -> None:
    """Log a repeating device problem at most once an hour per kind."""
    key = f"last_log:{kind}"
    if time.time() - state.meta.get(key, 0) >= AUTH_LOG_INTERVAL:
        log.log(level, msg, *args)
        state.meta[key] = time.time()
        state.save(paths.state_file)


def cmd_run(args) -> int:
    paths = default_paths()
    with run_lock(paths.lock_file) as got:
        if not got:
            return 0
        if not device.is_reachable():
            # Unplugged: still retry pages whose transcription is due, from the local copy.
            if State.load(paths.state_file).any_due(time.time()):
                with _logging_to(paths.log_file, args.verbose):
                    s = _publish(paths)
                    log.info("retried pending pages: %d transcribed, %d still pending", s.new_pages, s.pending_pages)
            return 0
        with _logging_to(paths.log_file, args.verbose):
            state = State.load(paths.state_file)
            try:
                listing, changed = device.sync_mirror(paths.mirror, state.remote_listing)
            except device.AuthError:
                _log_throttled(
                    paths, state, "auth", logging.ERROR,
                    "SSH key rejected by the tablet (a firmware update can reset it). Re-run: "
                    "ssh-copy-id -i ~/.ssh/remarkable root@10.11.99.1",
                )
                return 1
            except device.HostKeyError as e:
                _log_throttled(paths, state, "hostkey", logging.ERROR, "%s", e)
                return 1
            except device.DeviceError as e:
                _log_throttled(paths, state, "device", logging.WARNING, "sync aborted, will retry next time: %s", e)
                return 1
            state.remote_listing = listing
            state.meta["last_sync"] = time.time()
            state.save(paths.state_file)

            summary = pipeline.process(paths, changed, make_transcriber(), nbs.load_includes(paths.include_file))
            if changed or summary.new_pages or summary.pending_pages or summary.removed_notebooks or args.verbose:
                log.info(
                    "synced: %d files changed, %d pages transcribed, %d pending, %d notebooks removed",
                    len(changed), summary.new_pages, summary.pending_pages, summary.removed_notebooks,
                )
    return 0


def _known_paths(mirror: Path) -> set[str]:
    known = set()
    for nb in nbs.load(mirror):
        known.add(nb.path)
        for i in range(1, len(nb.folder) + 1):
            known.add("/".join(nb.folder[:i]))
    return known


def _edit_includes(paths, entry: str, add: bool) -> int:
    entry = entry.strip().strip("/")
    current = nbs.load_includes(paths.include_file)
    if add:
        known = _known_paths(paths.mirror)
        if known and entry not in known:
            print(f"No notebook or folder named {entry!r}. See `remarkable-sync list`.", file=sys.stderr)
            return 2
    elif entry not in current:
        print(f"{entry!r} is not in the include list.", file=sys.stderr)
        return 2
    # Change only the line(s) for this entry; comments and order are the user's.
    try:
        lines = paths.include_file.read_text().splitlines()
    except FileNotFoundError:
        lines = ["# Notebooks and folders synced to ~/notes/remarkable (one per line)"]
    if add:
        if entry not in (nbs.include_entry(l) for l in lines):
            lines.append(entry)
    else:
        lines = [l for l in lines if nbs.include_entry(l) != entry]
    paths.include_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = paths.include_file.with_name(f".{paths.include_file.name}.tmp")
    tmp.write_text("".join(f"{l}\n" for l in lines))
    try:
        os.replace(tmp, paths.include_file)
    finally:
        tmp.unlink(missing_ok=True)

    with run_lock(paths.lock_file) as got:
        if not got:
            print("A sync is running; the change applies on the next sync.")
            return 0
        with _logging_to(paths.log_file):
            s = _publish(paths)
    verb = "Included" if add else "Excluded"
    print(f"{verb} {entry!r}. {s.new_pages} pages transcribed, {s.pending_pages} pending.")
    return 0


def cmd_include(args) -> int:
    return _edit_includes(default_paths(), args.path, add=True)


def cmd_exclude(args) -> int:
    return _edit_includes(default_paths(), args.path, add=False)


def cmd_list(args) -> int:
    paths = default_paths()
    items = nbs.load(paths.mirror)
    if not items:
        print("No notebooks copied yet. Plug in the tablet and wait for a sync (or run `remarkable-sync run`).")
        return 0
    includes = nbs.load_includes(paths.include_file)
    for nb in sorted(items, key=lambda n: n.path.casefold()):
        mark = "x" if nbs.is_included(nb, includes) else " "
        print(f"[{mark}] {nb.path}  ({len(nb.pages)} pages, {nb.last_modified.date()})")
    return 0


def cmd_status(args) -> int:
    paths = default_paths()
    s = State.load(paths.state_file)
    last = s.meta.get("last_sync")
    print(f"Last sync: {time.strftime('%Y-%m-%d %H:%M', time.localtime(last)) if last else 'never'}")
    print(f"Included: {', '.join(nbs.load_includes(paths.include_file)) or '(nothing yet)'}")
    statuses = [e["status"] for e in s.pages.values()]
    print(f"Pages: {statuses.count('done')} done, {statuses.count('pending')} pending")
    print(f"Background job: {'installed' if PLIST.exists() else 'not installed'}")
    print(f"Notes: {paths.output_root}\nLog: {paths.log_file}")
    return 0


def plist_bytes(exe: str, log_file: Path) -> bytes:
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [exe, "run"],
            "StartInterval": 120,
            "RunAtLoad": True,
            "StandardOutPath": str(log_file),
            "StandardErrorPath": str(log_file),
            "ProcessType": "Background",
        }
    )


def _exe() -> str:
    exe = Path(sys.executable).parent / "remarkable-sync"
    if not exe.exists():
        raise SystemExit(f"Can't find the remarkable-sync executable next to {sys.executable}")
    return str(exe)


def cmd_install(args) -> int:
    paths = default_paths()
    paths.log_file.parent.mkdir(parents=True, exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], capture_output=True)
    PLIST.write_bytes(plist_bytes(_exe(), paths.log_file))
    r = subprocess.run(["launchctl", "bootstrap", domain, str(PLIST)], capture_output=True, text=True)
    if r.returncode != 0:
        print(f"launchctl bootstrap failed: {r.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"Installed. Syncs every 2 minutes while the tablet is plugged in. Log: {paths.log_file}")
    return 0


def cmd_uninstall(args) -> int:
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    PLIST.unlink(missing_ok=True)
    print("Background job removed. Your notes in ~/notes/remarkable were left alone.")
    return 0


def cmd_set_key(args) -> int:
    print("Paste your Anthropic API key when prompted (it is stored in your login Keychain).")
    r = subprocess.run(
        ["security", "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT, "-w"]
    )
    return r.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="remarkable-sync", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run", help="sync now if the tablet is plugged in")
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(fn=cmd_run)
    for name, fn, help in [
        ("include", cmd_include, "add a notebook or folder (as shown by `list`) to the synced set"),
        ("exclude", cmd_exclude, "remove a notebook or folder from the synced set"),
    ]:
        p = sub.add_parser(name, help=help)
        p.add_argument("path")
        p.set_defaults(fn=fn)
    for name, fn, help in [
        ("list", cmd_list, "show notebooks and whether each is included"),
        ("status", cmd_status, "show last sync and page counts"),
        ("install", cmd_install, "install the background job (launchd)"),
        ("uninstall", cmd_uninstall, "remove the background job"),
        ("set-key", cmd_set_key, "store your Anthropic API key in the Keychain"),
    ]:
        sub.add_parser(name, help=help).set_defaults(fn=fn)
    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
