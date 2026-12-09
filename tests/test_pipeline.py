import json
import shutil
from pathlib import Path

import pytest

from remarkable_sync import pipeline
from remarkable_sync.config import Paths
from remarkable_sync.state import State
from remarkable_sync.transcribe import TranscriptResult

from conftest import AUTH, SAMPLE_RM, build_xochitl

ALL = ["Work", "Workshop notes", "Legacy", "Paper", "Orphan", "Ideas", "a/b:c"]


class FakeTranscriber:
    def __init__(self, ok=True):
        self.calls, self.ok = [], ok

    def page(self, png, typed_text, context):
        assert Path(png).is_file()
        self.calls.append(context)
        if self.ok:
            return TranscriptResult(True, f"transcribed {context}", "")
        return TranscriptResult(False, "", "API error: boom")


@pytest.fixture
def env(tmp_path):
    paths = Paths.under(tmp_path / "out", tmp_path / "data", tmp_path / "log.txt")
    build_xochitl(paths.mirror)
    return paths


def everything(paths):
    return {"./" + p.relative_to(paths.mirror).as_posix() for p in paths.mirror.rglob("*") if p.is_file()}


def run(paths, t, includes=ALL, changed=None):
    return pipeline.process(paths, everything(paths) if changed is None else changed, t, includes)


def test_first_run_writes_pages_and_indexes(env):
    t = FakeTranscriber()
    s = run(env, t)
    nb = env.output_root / "Work" / "Design" / "Auth flow"
    md = (nb / "page-001.md").read_text()
    assert md.startswith("---\n") and "notebook: Auth flow" in md and "image: page-001.png" in md
    assert "transcribed Auth flow, page 1" in md
    assert (nb / "page-001.png").read_bytes()[:4] == b"\x89PNG"
    assert (nb / "page-002.md").exists()
    assert "[Page 1](page-001.md)" in (nb / "index.md").read_text()
    index = (env.output_root / "INDEX.md").read_text().splitlines()
    entries = [l for l in index if l.startswith("- ")]
    assert "[Auth flow](Work/Design/Auth flow/index.md)" in entries[0]  # newest first
    assert s.new_pages == len(t.calls) > 0


def test_second_run_no_transcriber_calls(env):
    run(env, FakeTranscriber())
    t = FakeTranscriber()
    run(env, t, changed=set())
    assert t.calls == []
    t2 = FakeTranscriber()
    run(env, t2)  # even if everything is reported changed, hashes match
    assert t2.calls == []


def test_changed_page_only_retranscribed(env):
    run(env, FakeTranscriber())
    rm = env.mirror / AUTH / "auth-p2.rm"
    rm.write_bytes(rm.read_bytes() + b"\0")  # content change → new hash
    t = FakeTranscriber()
    run(env, t, changed={f"./{AUTH}/auth-p2.rm"})
    assert t.calls == ["Auth flow, page 2"]


def test_rename_moves_output_without_retranscribe(env):
    run(env, FakeTranscriber())
    meta = env.mirror / f"{AUTH}.metadata"
    m = json.loads(meta.read_text())
    m["visibleName"] = "Login flow"
    meta.write_text(json.dumps(m))
    t = FakeTranscriber()
    run(env, t, changed={f"./{AUTH}.metadata"})
    assert t.calls == []
    assert not (env.output_root / "Work" / "Design" / "Auth flow").exists()
    moved = env.output_root / "Work" / "Design" / "Login flow" / "page-001.md"
    assert "transcribed Auth flow, page 1" in moved.read_text()
    assert "notebook: Login flow" in moved.read_text()


def test_trashed_notebook_output_removed(env):
    run(env, FakeTranscriber())
    meta = env.mirror / f"{AUTH}.metadata"
    m = json.loads(meta.read_text())
    m["parent"] = "trash"
    meta.write_text(json.dumps(m))
    s = run(env, FakeTranscriber(), changed={f"./{AUTH}.metadata"})
    assert not (env.output_root / "Work").exists()  # empty parents cleaned up
    assert "Auth flow" not in (env.output_root / "INDEX.md").read_text()
    assert s.removed_notebooks == 1


def test_failed_transcription_writes_pending_marker_and_retries_next_run(env):
    s = run(env, FakeTranscriber(ok=False), includes=["Work"])
    page = env.output_root / "Work" / "Design" / "Auth flow" / "page-001.md"
    assert "<!-- transcription pending: API error: boom -->" in page.read_text()
    assert (page.with_suffix(".png")).exists()
    assert s.pending_pages == 2
    t = FakeTranscriber()
    run(env, t, includes=["Work"], changed=set())
    assert sorted(t.calls) == ["Auth flow, page 1", "Auth flow, page 2"]
    assert "pending" not in page.read_text()


def test_blank_page_skipped_from_transcription(env):
    t = FakeTranscriber()
    run(env, t, includes=["Work"])
    assert "Auth flow, page 3" not in t.calls
    blank = env.output_root / "Work" / "Design" / "Auth flow" / "page-003.md"
    assert "(blank page)" in blank.read_text()
    assert not blank.with_suffix(".png").exists()


def test_not_included_notebook_never_transcribed(env):
    t = FakeTranscriber()
    run(env, t, includes=["Legacy"])
    assert all(c.startswith("Legacy") for c in t.calls)
    assert not (env.output_root / "Work").exists()
    assert sorted(p.name for p in env.output_root.iterdir()) == ["INDEX.md", "Legacy"]


def test_nothing_included_writes_empty_index(env):
    t = FakeTranscriber()
    run(env, t, includes=[])
    assert t.calls == []
    assert "No notebooks are included" in (env.output_root / "INDEX.md").read_text()


def test_removed_include_deletes_output(env):
    run(env, FakeTranscriber(), includes=["Work", "Legacy"])
    t = FakeTranscriber()
    s = run(env, t, includes=["Legacy"], changed=set())
    assert not (env.output_root / "Work").exists()
    assert (env.output_root / "Legacy" / "page-001.md").exists()
    assert t.calls == [] and s.removed_notebooks == 1
    # re-including reuses nothing stale but works
    run(env, FakeTranscriber(), includes=["Work", "Legacy"], changed=set())
    assert (env.output_root / "Work" / "Design" / "Auth flow" / "page-001.md").exists()


def test_state_saved_per_notebook(env):
    """Notebooks are processed in path order and state is saved after each,
    so an interrupted run keeps finished notebooks."""

    class Dies(FakeTranscriber):
        def page(self, png, typed_text, context):
            if context.startswith("Workshop notes"):
                raise KeyboardInterrupt
            return super().page(png, typed_text, context)

    with pytest.raises(KeyboardInterrupt):
        run(env, Dies(), includes=["Work", "Workshop notes"])
    t = FakeTranscriber()
    run(env, t, includes=["Work", "Workshop notes"], changed=set())
    assert t.calls == ["Workshop notes, page 1"]
