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
    assert "[Auth flow](<Work/Design/Auth flow/index.md>)" in entries[0]  # newest first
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
    pipeline.process(env, set(), t, ["Work"], now=__import__("time").time() + 3600)  # after the backoff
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


# ---- fixes from the final review ----------------------------------------------

from conftest import IDEAS_NEW, IDEAS_OLD, WORKSHOP


class CountingTranscriber(FakeTranscriber):
    """Returns a unique body per call so content can be traced to the call that made it."""

    def page(self, png, typed_text, context):
        self.calls.append(context)
        return TranscriptResult(True, f"body #{len(self.calls)}", "")


def _give_pages(root, nb_id, pids, variant):
    """Distinct but still-parseable copies of the sample page (up to 3 trailing NULs parse)."""
    assert 1 <= variant <= 3 and len(pids) == 1
    (root / nb_id).mkdir(exist_ok=True)
    (root / nb_id / f"{pids[0]}.rm").write_bytes(SAMPLE_RM.read_bytes() + b"\0" * variant)


def _set_meta(root, nb_id, **kv):
    meta = root / f"{nb_id}.metadata"
    m = json.loads(meta.read_text())
    m.update(kv)
    meta.write_text(json.dumps(m))


def test_renaming_one_of_two_same_named_notebooks_keeps_each_ones_content(env):
    _give_pages(env.mirror, IDEAS_OLD, ["io1"], 1)
    _give_pages(env.mirror, IDEAS_NEW, ["in1"], 2)
    run(env, CountingTranscriber(), includes=["Ideas"])
    old_body = (env.output_root / "Ideas" / "page-001.md").read_text().split("---\n")[-1]
    new_body = (env.output_root / "Ideas (2)" / "page-001.md").read_text().split("---\n")[-1]
    assert old_body != new_body

    _set_meta(env.mirror, IDEAS_OLD, visibleName="Old notes")
    t = CountingTranscriber()
    run(env, t, includes=["Ideas", "Old notes"])
    assert t.calls == []
    assert (env.output_root / "Old notes" / "page-001.md").read_text().split("---\n")[-1] == old_body
    assert (env.output_root / "Ideas" / "page-001.md").read_text().split("---\n")[-1] == new_body
    assert not (env.output_root / "Ideas (2)").exists()


def test_folders_differing_only_by_case_get_separate_dirs(env):
    from conftest import _content, _meta

    _meta(env.mirror, "f-lower", "work", type_="CollectionType")
    _meta(env.mirror, "nb-lower", "Workshop notes", parent="f-lower")
    _content(env.mirror, "nb-lower", pages=[{"id": "lp1", "idx": {"value": "ba"}}])
    _give_pages(env.mirror, "nb-lower", ["lp1"], 1)
    _meta(env.mirror, "nb-upper", "Workshop notes", parent="f0000000-0000-0000-0000-000000000001")
    _content(env.mirror, "nb-upper", pages=[{"id": "up1", "idx": {"value": "ba"}}])
    _give_pages(env.mirror, "nb-upper", ["up1"], 2)
    run(env, CountingTranscriber(), includes=["Work/Workshop notes", "work/Workshop notes"])
    dirs = {p.parent for p in env.output_root.rglob("page-001.md")}
    assert len(dirs) == 2


def test_unreadable_page_does_not_block_other_pages_or_notebooks(env):
    bad = env.mirror / AUTH / "auth-p1.rm"
    bad.write_bytes(b"reMarkable .lines file, version=6          " + b"\xff" * 40)
    t = FakeTranscriber()
    s = run(env, t, includes=["Work", "Workshop notes"])
    p1 = (env.output_root / "Work" / "Design" / "Auth flow" / "page-001.md").read_text()
    assert "<!-- transcription pending: render failed" in p1
    assert "Auth flow, page 2" in t.calls and "Workshop notes, page 1" in t.calls
    assert s.pending_pages == 1


def test_edit_is_picked_up_even_without_changed_set(env):
    run(env, FakeTranscriber(), includes=["Work"])
    rm = env.mirror / AUTH / "auth-p2.rm"
    rm.write_bytes(rm.read_bytes() + b"\0")
    t = FakeTranscriber()
    run(env, t, includes=["Work"], changed=set())  # a previous run died before processing
    assert t.calls == ["Auth flow, page 2"]


def test_failed_pages_back_off(env):
    t0 = 1_800_000_000.0
    t = FakeTranscriber(ok=False)
    pipeline.process(env, everything(env), t, ["Work"], now=t0)
    assert len(t.calls) == 2
    pipeline.process(env, set(), t, ["Work"], now=t0 + 60)
    assert len(t.calls) == 2  # not due yet
    pipeline.process(env, set(), t, ["Work"], now=t0 + 3 * 3600)
    assert len(t.calls) == 4


def test_refused_page_is_not_retried_until_it_changes(env):
    class Refuses(FakeTranscriber):
        def page(self, png, typed_text, context):
            self.calls.append(context)
            return TranscriptResult(False, "", "refused")

    t = Refuses()
    pipeline.process(env, everything(env), t, ["Workshop notes"], now=1e9)
    pipeline.process(env, set(), t, ["Workshop notes"], now=1e9 + 10 * 86400)
    assert len(t.calls) == 1
    rm = env.mirror / WORKSHOP / "ws-p1.rm"
    rm.write_bytes(rm.read_bytes() + b"\0")
    pipeline.process(env, set(), t, ["Workshop notes"], now=1e9 + 10 * 86400)
    assert len(t.calls) == 2


def test_truncated_transcription_keeps_partial_text(env):
    class Truncates(FakeTranscriber):
        def page(self, png, typed_text, context):
            self.calls.append(context)
            return TranscriptResult(False, "partial words", "truncated")

    t = Truncates()
    pipeline.process(env, everything(env), t, ["Workshop notes"], now=1e9)
    md = (env.output_root / "Workshop notes" / "page-001.md").read_text()
    assert "partial words" in md and "truncated" in md
    pipeline.process(env, set(), t, ["Workshop notes"], now=1e9 + 86400)
    assert len(t.calls) == 1


def test_exclude_then_include_reuses_transcriptions(env):
    run(env, FakeTranscriber(), includes=["Work"])
    run(env, FakeTranscriber(), includes=[], changed=set())
    t = FakeTranscriber()
    run(env, t, includes=["Work"], changed=set())
    assert t.calls == []
    assert "transcribed Auth flow, page 1" in (env.output_root / "Work" / "Design" / "Auth flow" / "page-001.md").read_text()


def test_interrupted_notebook_keeps_finished_pages(env):
    class DiesOnPage2(FakeTranscriber):
        def page(self, png, typed_text, context):
            if context.endswith("page 2"):
                raise KeyboardInterrupt
            return super().page(png, typed_text, context)

    with pytest.raises(KeyboardInterrupt):
        run(env, DiesOnPage2(), includes=["Work"])
    t = FakeTranscriber()
    run(env, t, includes=["Work"], changed=set())
    assert t.calls == ["Auth flow, page 2"]


def test_zero_page_notebook_is_not_published(env):
    from conftest import _content, _meta

    _meta(env.mirror, "empty-nb", "Spec", parent="f0000000-0000-0000-0000-000000000001")
    _content(env.mirror, "empty-nb", file_type="pdf", pages=[{"id": "x", "idx": {"value": "ba"}}])
    run(env, FakeTranscriber(), includes=["Work"])
    assert not (env.output_root / "Work" / "Spec").exists()
    assert "Spec" not in (env.output_root / "INDEX.md").read_text()


def _stroke_free_rm() -> bytes:
    """The sample page with every stroke removed: an .rm file that holds nothing."""
    import io
    import rmscene

    with SAMPLE_RM.open("rb") as f:
        blocks = [b for b in rmscene.read_blocks(f) if type(b).__name__ != "SceneLineItemBlock"]
    buf = io.BytesIO()
    rmscene.write_blocks(buf, blocks)
    return buf.getvalue()


def test_page_file_without_strokes_does_not_force_rebuild_every_run(env):
    from conftest import LEGACY

    pdir = env.mirror / LEGACY
    pdir.mkdir(exist_ok=True)
    content = json.loads((env.mirror / f"{LEGACY}.content").read_text())
    pid = (content.get("pages") or [p["id"] for p in content["cPages"]["pages"]])[0]
    (pdir / f"{pid}.rm").write_bytes(_stroke_free_rm())
    run(env, FakeTranscriber(), includes=["Legacy"])
    md = env.output_root / "Legacy" / "page-001.md"
    assert "(blank page)" in md.read_text()
    before = md.stat().st_ino
    run(env, FakeTranscriber(), includes=["Legacy"])
    assert md.stat().st_ino == before  # not rebuilt


def test_index_links_work_with_spaces_and_brackets(env):
    run(env, FakeTranscriber(), includes=["Work"])
    index = (env.output_root / "INDEX.md").read_text()
    assert "[Auth flow](<Work/Design/Auth flow/index.md>)" in index


def test_index_escapes_link_text_and_destination(tmp_path):
    from datetime import datetime, timezone
    from remarkable_sync import notebooks as nbs, output

    nb = nbs.Notebook("i", "[draft] <plan>", (), "notebook", datetime(2026, 1, 1, tzinfo=timezone.utc), 0, [])
    output.write_indexes(tmp_path, [(nb, tmp_path / "[draft] <plan>", [])])
    line = [l for l in (tmp_path / "INDEX.md").read_text().splitlines() if l.startswith("- ")][0]
    assert r"[\[draft\] \<plan>](<[draft] %3Cplan%3E/index.md>)" in line
