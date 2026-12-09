import json
import multiprocessing

import pytest

from remarkable_sync import state as st


def test_roundtrip(tmp_path):
    path = tmp_path / "state.json"
    s = st.State()
    s.mark("page-1", "hash-a", "done", "Work/Notes/page-001.md", notebook_id="nb-1")
    s.remote_listing = {"./a.rm": (100, 5)}
    s.save(path)

    loaded = st.State.load(path)
    assert loaded.page_done("page-1", "hash-a") is True
    assert loaded.page_done("page-1", "hash-b") is False
    assert loaded.page_done("page-2", "hash-a") is False
    assert loaded.remote_listing == {"./a.rm": (100, 5)}
    assert loaded.pages_by_notebook("nb-1")["page-1"]["out_path"] == "Work/Notes/page-001.md"


def test_load_missing_file_gives_empty_state(tmp_path):
    s = st.State.load(tmp_path / "nope.json")
    assert s.page_done("x", "y") is False
    assert s.remote_listing == {}


def test_pending_is_not_done():
    s = st.State()
    s.mark("page-1", "hash-a", "pending", "p.md", notebook_id="nb-1")
    assert s.page_done("page-1", "hash-a") is False


def test_forget_notebook():
    s = st.State()
    s.mark("p1", "h", "done", "a.md", notebook_id="nb-1")
    s.mark("p2", "h", "done", "b.md", notebook_id="nb-2")
    s.forget_notebook("nb-1")
    assert s.pages_by_notebook("nb-1") == {}
    assert s.page_done("p2", "h")


def test_save_is_atomic(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    s = st.State()
    s.mark("p1", "h", "done", "a.md", notebook_id="nb")
    s.save(path)
    before = path.read_text()

    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(st.json, "dump", boom)
    s.mark("p2", "h", "done", "b.md", notebook_id="nb")
    with pytest.raises(RuntimeError):
        s.save(path)
    assert path.read_text() == before
    json.loads(path.read_text())
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]


def _try_lock(path, q):
    with st.run_lock(path) as got:
        q.put(got)


def test_lock_excludes_second_holder(tmp_path):
    lock = tmp_path / "lock"
    with st.run_lock(lock) as got:
        assert got is True
        q = multiprocessing.get_context("spawn").Queue()
        p = multiprocessing.get_context("spawn").Process(target=_try_lock, args=(lock, q))
        p.start()
        p.join(10)
        assert q.get(timeout=5) is False
    with st.run_lock(lock) as again:
        assert again is True
