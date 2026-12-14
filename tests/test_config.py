from pathlib import Path

from remarkable_sync import config


def test_default_paths_are_the_real_locations(monkeypatch):
    monkeypatch.delenv("REMARKABLE_SYNC_HOME", raising=False)
    p = config.default_paths()
    assert p.output_root == Path.home() / "notes" / "remarkable"


def test_sync_home_puts_everything_in_one_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("REMARKABLE_SYNC_HOME", str(tmp_path))
    p = config.default_paths()
    for f in (p.output_root, p.data_root, p.mirror, p.state_file, p.lock_file, p.log_file, p.include_file):
        assert tmp_path in f.parents
    assert p.output_root == tmp_path / "notes"
