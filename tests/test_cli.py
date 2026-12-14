import plistlib
import time

import pytest

from remarkable_sync import cli, device, state as st
from remarkable_sync.config import Paths
from remarkable_sync.transcribe import TranscriptResult

from conftest import build_xochitl
from test_pipeline import FakeTranscriber


@pytest.fixture
def paths(tmp_path, monkeypatch):
    p = Paths.under(tmp_path / "out", tmp_path / "data", tmp_path / "logs" / "sync.log")
    monkeypatch.setattr(cli, "default_paths", lambda: p)
    monkeypatch.setattr(cli, "make_transcriber", lambda: FakeTranscriber())
    return p


def log_text(paths):
    return paths.log_file.read_text() if paths.log_file.exists() else ""


def test_run_exits_quietly_when_unreachable(paths, monkeypatch):
    monkeypatch.setattr(cli.device, "is_reachable", lambda *a, **k: False)
    assert cli.main(["run"]) == 0
    assert log_text(paths) == ""


def test_run_skips_when_locked(paths, monkeypatch):
    monkeypatch.setattr(cli.device, "is_reachable", lambda *a, **k: pytest.fail("should not probe"))
    with st.run_lock(paths.lock_file) as got:
        assert got
        # flock is per open file description, so a second open in-process is excluded too
        assert cli.main(["run"]) == 0


def test_run_syncs_and_processes(paths, monkeypatch, tmp_path):
    monkeypatch.setattr(cli.device, "is_reachable", lambda *a, **k: True)

    def fake_sync(mirror, previous):
        build_xochitl(mirror)
        listing = {"./x": (1, 1)}
        return listing, {"./" + f.relative_to(mirror).as_posix() for f in mirror.rglob("*") if f.is_file()}

    monkeypatch.setattr(cli.device, "sync_mirror", fake_sync)
    paths.include_file.parent.mkdir(parents=True, exist_ok=True)
    paths.include_file.write_text("Legacy\n")
    assert cli.main(["run"]) == 0
    assert (paths.output_root / "Legacy" / "page-001.md").exists()
    s = st.State.load(paths.state_file)
    assert s.remote_listing == {"./x": (1, 1)}
    assert "last_sync" in s.meta
    assert "synced" in log_text(paths)


def test_auth_error_logged_once_per_hour(paths, monkeypatch):
    monkeypatch.setattr(cli.device, "is_reachable", lambda *a, **k: True)

    def denied(mirror, previous):
        raise device.AuthError("Permission denied (publickey,password).")

    monkeypatch.setattr(cli.device, "sync_mirror", denied)
    assert cli.main(["run"]) == 1
    assert cli.main(["run"]) == 1
    assert log_text(paths).count("SSH key rejected") == 1
    s = st.State.load(paths.state_file)
    s.meta["last_log:auth"] = time.time() - 3700
    s.save(paths.state_file)
    cli.main(["run"])
    assert log_text(paths).count("SSH key rejected") == 2


def test_device_error_logged_and_state_untouched(paths, monkeypatch):
    monkeypatch.setattr(cli.device, "is_reachable", lambda *a, **k: True)

    def cut(mirror, previous):
        raise device.DeviceError("incomplete copy from tablet")

    monkeypatch.setattr(cli.device, "sync_mirror", cut)
    assert cli.main(["run"]) == 1
    assert "incomplete copy" in log_text(paths)
    s = st.State.load(paths.state_file)
    assert s.remote_listing == {} and "last_sync" not in s.meta


def test_include_and_exclude_edit_file_and_publish(paths, capsys):
    build_xochitl(paths.mirror)
    assert cli.main(["include", "Legacy"]) == 0
    assert "Legacy" in paths.include_file.read_text()
    assert (paths.output_root / "Legacy" / "page-001.md").exists()
    assert cli.main(["include", "Legacy"]) == 0  # idempotent
    assert paths.include_file.read_text().count("Legacy") == 1
    assert cli.main(["exclude", "Legacy"]) == 0
    assert not (paths.output_root / "Legacy").exists()


def test_include_unknown_name_is_rejected(paths, capsys):
    build_xochitl(paths.mirror)
    assert cli.main(["include", "Nope"]) == 2
    assert "No notebook or folder" in capsys.readouterr().err
    assert not paths.include_file.exists()


def test_list_shows_inclusion(paths, capsys):
    build_xochitl(paths.mirror)
    cli.main(["include", "Work"])
    capsys.readouterr()
    assert cli.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "[x] Work/Design/Auth flow" in out
    assert "[ ] Legacy" in out


def test_plist_contents(tmp_path):
    data = cli.plist_bytes(exe="/x/bin/remarkable-sync", log_file=tmp_path / "l.log")
    p = plistlib.loads(data)
    assert p["Label"] == "com.remarkable-sync"
    assert p["ProgramArguments"] == ["/x/bin/remarkable-sync", "run"]
    assert p["StartInterval"] == 120 and p["RunAtLoad"] is True
    assert p["StandardOutPath"] == p["StandardErrorPath"] == str(tmp_path / "l.log")
    assert b"sk-" not in data and "ANTHROPIC_API_KEY" not in p.get("EnvironmentVariables", {})


def test_device_errors_throttled_hourly(paths, monkeypatch):
    monkeypatch.setattr(cli.device, "is_reachable", lambda *a, **k: True)

    def hostkey(mirror, previous):
        raise device.HostKeyError("the tablet's SSH host key changed ... ssh-keygen -R 10.11.99.1")

    monkeypatch.setattr(cli.device, "sync_mirror", hostkey)
    for _ in range(3):
        assert cli.main(["run"]) == 1
    assert log_text(paths).count("ssh-keygen -R") == 1


def test_pending_pages_retried_while_unplugged(paths, monkeypatch):
    build_xochitl(paths.mirror)
    paths.include_file.parent.mkdir(parents=True, exist_ok=True)
    paths.include_file.write_text("Legacy\n")

    class Fails(FakeTranscriber):
        def page(self, png, typed_text, context):
            self.calls.append(context)
            return TranscriptResult(False, "", "API error: offline")

    monkeypatch.setattr(cli, "make_transcriber", lambda: Fails())
    cli._publish(paths)
    s = st.State.load(paths.state_file)
    for e in s.pages.values():
        e["next_retry"] = 0  # due now
    s.save(paths.state_file)

    t = FakeTranscriber()
    monkeypatch.setattr(cli, "make_transcriber", lambda: t)
    monkeypatch.setattr(cli.device, "is_reachable", lambda *a, **k: False)
    assert cli.main(["run"]) == 0
    assert sorted(t.calls) == ["Legacy, page 1", "Legacy, page 2"]


def test_include_file_replaced_atomically(paths, monkeypatch):
    build_xochitl(paths.mirror)
    cli.main(["include", "Legacy"])
    before = paths.include_file.read_text()

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(cli.os, "replace", boom)
    with pytest.raises(OSError):
        cli.main(["include", "Work"])
    assert paths.include_file.read_text() == before


def test_include_and_exclude_keep_comments_and_order(paths):
    build_xochitl(paths.mirror)
    paths.include_file.parent.mkdir(parents=True, exist_ok=True)
    paths.include_file.write_text("# work stuff\nWork\n\n# old\nLegacy   \n")
    assert cli.main(["include", "Orphan"]) == 0
    assert paths.include_file.read_text() == "# work stuff\nWork\n\n# old\nLegacy   \nOrphan\n"
    assert cli.main(["exclude", "Legacy"]) == 0
    assert paths.include_file.read_text() == "# work stuff\nWork\n\n# old\nOrphan\n"


def test_include_notebook_with_hash_in_name(paths):
    import json
    from conftest import LEGACY

    build_xochitl(paths.mirror)
    meta = paths.mirror / f"{LEGACY}.metadata"
    meta.write_text(json.dumps({**json.loads(meta.read_text()), "visibleName": "C# notes"}))
    assert cli.main(["include", "C# notes"]) == 0
    assert (paths.output_root / "C# notes" / "page-001.md").exists()
    assert cli.main(["exclude", "C# notes"]) == 0
    assert not (paths.output_root / "C# notes").exists()
