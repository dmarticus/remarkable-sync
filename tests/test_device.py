import os
import socket
import subprocess

import pytest

from remarkable_sync import device
from remarkable_sync.config import REMOTE_ROOT


class FakeRemote:
    """Serves device commands from a local directory using real tar."""

    def __init__(self, root):
        self.root = root
        self.tar_calls = []
        self.truncate_tar = False
        self.stderr = None

    def __call__(self, cmd, stdout=subprocess.PIPE):
        if self.stderr is not None:
            raise device._classify(255, self.stderr)
        if cmd == device.LIST_CMD:
            lines = []
            for dirpath, _, files in os.walk(self.root):
                for name in files:
                    if not name.endswith(device.SYNCED_SUFFIXES):
                        continue
                    full = os.path.join(dirpath, name)
                    rel = "./" + os.path.relpath(full, self.root)
                    st = os.stat(full)
                    lines.append(f"{rel}|{int(st.st_mtime)}|{st.st_size}")
            return subprocess.CompletedProcess(cmd, 0, "\n".join(lines).encode() + b"\n", b"")
        assert cmd.startswith(f"cd {REMOTE_ROOT} && tar -cf - -- ")
        self.tar_calls.append(cmd)
        local = cmd.replace(f"cd {REMOTE_ROOT}", f"cd '{self.root}'", 1)
        data = subprocess.run(["bash", "-c", local], capture_output=True, check=True).stdout
        if self.truncate_tar is True or self.truncate_tar == len(self.tar_calls):
            data = data[: len(data) // 3]
        if stdout is subprocess.PIPE:
            return subprocess.CompletedProcess(cmd, 0, data, b"")
        stdout.write(data)
        stdout.flush()
        return subprocess.CompletedProcess(cmd, 0, None, b"")


@pytest.fixture
def remote(tmp_path):
    root = tmp_path / "remote"
    (root / "nb1").mkdir(parents=True)
    (root / "nb1.metadata").write_text('{"visibleName": "Ideas"}')
    (root / "nb1" / "p1.rm").write_bytes(b"x" * 5000)
    (root / "nb1" / "p2.rm").write_bytes(b"y" * 3000)
    return FakeRemote(root)


def test_first_sync_copies_everything(tmp_path, remote):
    mirror = tmp_path / "mirror"
    listing, changed = device.sync_mirror(mirror, {}, run=remote)
    assert changed == {"./nb1.metadata", "./nb1/p1.rm", "./nb1/p2.rm"}
    assert set(listing) == changed
    assert (mirror / "nb1" / "p1.rm").read_bytes() == b"x" * 5000
    assert (mirror / "nb1.metadata").read_text() == '{"visibleName": "Ideas"}'


def test_unchanged_files_not_refetched(tmp_path, remote):
    mirror = tmp_path / "mirror"
    listing, _ = device.sync_mirror(mirror, {}, run=remote)
    remote.tar_calls.clear()
    listing2, changed = device.sync_mirror(mirror, listing, run=remote)
    assert changed == set()
    assert remote.tar_calls == []
    assert listing2 == listing


def test_only_changed_file_refetched(tmp_path, remote):
    mirror = tmp_path / "mirror"
    listing, _ = device.sync_mirror(mirror, {}, run=remote)
    (remote.root / "nb1" / "p2.rm").write_bytes(b"z" * 3100)
    remote.tar_calls.clear()
    _, changed = device.sync_mirror(mirror, listing, run=remote)
    assert changed == {"./nb1/p2.rm"}
    assert len(remote.tar_calls) == 1 and "p1.rm" not in remote.tar_calls[0]
    assert (mirror / "nb1" / "p2.rm").read_bytes() == b"z" * 3100


def test_remote_deletion_mirrors_locally(tmp_path, remote):
    mirror = tmp_path / "mirror"
    listing, _ = device.sync_mirror(mirror, {}, run=remote)
    (remote.root / "nb1" / "p2.rm").unlink()
    listing2, changed = device.sync_mirror(mirror, listing, run=remote)
    assert "./nb1/p2.rm" in changed
    assert "./nb1/p2.rm" not in listing2
    assert not (mirror / "nb1" / "p2.rm").exists()


def test_truncated_tar_leaves_mirror_untouched(tmp_path, remote):
    mirror = tmp_path / "mirror"
    listing, _ = device.sync_mirror(mirror, {}, run=remote)
    before = {p: p.read_bytes() for p in mirror.rglob("*") if p.is_file()}
    (remote.root / "nb1" / "p1.rm").write_bytes(b"N" * 9000)
    (remote.root / "nb1" / "p2.rm").write_bytes(b"M" * 9000)
    remote.truncate_tar = True
    with pytest.raises(device.DeviceError):
        device.sync_mirror(mirror, listing, run=remote)
    after = {p: p.read_bytes() for p in mirror.rglob("*") if p.is_file()}
    assert after == before


def test_permission_denied_raises_auth_error(tmp_path, remote):
    remote.stderr = b"root@10.11.99.1: Permission denied (publickey,password).\n"
    with pytest.raises(device.AuthError):
        device.sync_mirror(tmp_path / "mirror", {}, run=remote)


def test_other_ssh_failure_is_device_error_not_auth():
    err = device._classify(255, b"ssh: connect to host 10.11.99.1 port 22: Host is down\n")
    assert isinstance(err, device.DeviceError) and not isinstance(err, device.AuthError)


def test_is_reachable_false_on_closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert device.is_reachable("127.0.0.1", port, timeout=0.5) is False


def test_is_reachable_true_on_open_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    try:
        assert device.is_reachable("127.0.0.1", s.getsockname()[1], timeout=0.5) is True
    finally:
        s.close()


def test_only_note_files_are_listed_and_copied(tmp_path, remote):
    (remote.root / "nb1.pdf").write_bytes(b"%PDF" * 1000)
    (remote.root / "nb1.thumbnails").mkdir()
    (remote.root / "nb1.thumbnails" / "p1.png").write_bytes(b"png")
    assert "-name '*.rm'" in device.LIST_CMD and "-name '*.metadata'" in device.LIST_CMD
    mirror = tmp_path / "mirror"
    device.sync_mirror(mirror, {}, run=remote)
    assert not (mirror / "nb1.pdf").exists()
    assert not (mirror / "nb1.thumbnails").exists()


def test_completed_batches_kept_when_later_batch_fails(tmp_path, remote, monkeypatch):
    monkeypatch.setattr(device, "_MAX_ARGS_BYTES", 20)  # one file per batch
    remote.truncate_tar = 3  # third tar call is cut off
    mirror = tmp_path / "mirror"
    with pytest.raises(device.DeviceError):
        device.sync_mirror(mirror, {}, run=remote)
    kept = sorted(p.name for p in mirror.rglob("*") if p.is_file())
    assert len(kept) == 2
    remote.truncate_tar = False
    remote.tar_calls.clear()
    _, changed = device.sync_mirror(mirror, {}, run=remote)  # no saved listing: local files are trusted
    assert len(remote.tar_calls) == 1 and len(changed) == 1


def test_ssh_uses_keepalive_and_timeout(monkeypatch):
    seen = {}

    def fake_run(args, **kw):
        seen["args"], seen["kw"] = args, kw
        raise subprocess.TimeoutExpired(args, kw.get("timeout"))

    monkeypatch.setattr(device.subprocess, "run", fake_run)
    with pytest.raises(device.DeviceError, match="timed out"):
        device._ssh("true")
    joined = " ".join(seen["args"])
    assert "ServerAliveInterval=5" in joined and "ServerAliveCountMax=3" in joined
    assert seen["kw"]["timeout"] > 0


def test_host_key_failure_has_its_own_error():
    err = device._classify(255, b"@@@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @@@\nHost key verification failed.\n")
    assert isinstance(err, device.HostKeyError)
    assert "ssh-keygen -R 10.11.99.1" in str(err)


def test_notebook_gone_from_tablet_is_kept_in_mirror(tmp_path, remote):
    """A notebook whose files vanish (factory reset, other tablet) keeps its local copy."""
    import shutil

    mirror = tmp_path / "mirror"
    listing, _ = device.sync_mirror(mirror, {}, run=remote)
    shutil.rmtree(remote.root / "nb1")
    (remote.root / "nb1.metadata").unlink()
    (remote.root / "nb2").mkdir()
    (remote.root / "nb2.metadata").write_text('{"visibleName": "New tablet"}')
    listing2, changed = device.sync_mirror(mirror, listing, run=remote)
    assert (mirror / "nb1" / "p1.rm").read_bytes() == b"x" * 5000
    assert (mirror / "nb1.metadata").exists()
    assert (mirror / "nb2.metadata").exists()
    assert changed == {"./nb2.metadata"}


def test_empty_listing_keeps_mirror(tmp_path, remote):
    import shutil

    mirror = tmp_path / "mirror"
    listing, _ = device.sync_mirror(mirror, {}, run=remote)
    shutil.rmtree(remote.root)
    remote.root.mkdir()
    device.sync_mirror(mirror, listing, run=remote)
    assert sorted(p.name for p in mirror.rglob("*") if p.is_file()) == ["nb1.metadata", "p1.rm", "p2.rm"]
