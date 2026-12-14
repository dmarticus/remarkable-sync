from datetime import datetime, timezone

from remarkable_sync import notebooks as nbs

from conftest import AUTH, IDEAS_NEW, IDEAS_OLD, LEGACY, ORPHAN, PDF, WEIRD


def by_id(items):
    return {n.id: n for n in items}


def test_loads_fixture_notebook_with_ordered_pages(xochitl):
    auth = by_id(nbs.load(xochitl))[AUTH]
    assert auth.name == "Auth flow"
    assert auth.kind == "notebook"
    assert [p.id for p in auth.pages] == ["auth-p1", "auth-p2", "auth-blank"]
    assert [p.number for p in auth.pages] == [1, 2, 3]
    assert auth.pages[0].rm_path == xochitl / AUTH / "auth-p1.rm"
    assert auth.pages[2].rm_path is None
    assert auth.last_modified == datetime.fromtimestamp(1_700_000_500, tz=timezone.utc)


def test_folder_path_resolved(xochitl):
    assert by_id(nbs.load(xochitl))[AUTH].folder == ("Work", "Design")


def test_trashed_excluded(xochitl):
    names = {n.name for n in nbs.load(xochitl)}
    assert "Thrown away" not in names
    assert "Inside old" not in names
    assert "Deleted" not in names
    assert "Work" not in names  # folders are not notebooks


def test_legacy_pages_list(xochitl):
    leg = by_id(nbs.load(xochitl))[LEGACY]
    assert [p.id for p in leg.pages] == ["leg-p1", "leg-p2"]


def test_pdf_kind_and_annotated_pages_only(xochitl):
    pdf = by_id(nbs.load(xochitl))[PDF]
    assert pdf.kind == "pdf"
    assert [(p.id, p.number) for p in pdf.pages] == [("pdf-p2", 2)]


def test_missing_parent_is_root(xochitl):
    assert by_id(nbs.load(xochitl))[ORPHAN].folder == ()


def test_safe_name():
    assert nbs.safe_name("a/b:c") == "a-b-c"
    assert nbs.safe_name(".hidden") == "hidden"
    assert nbs.safe_name("Ideas 💡") == "Ideas 💡"
    assert nbs.safe_name("  spaced  ") == "spaced"
    assert nbs.safe_name("...") == "untitled"


def test_output_dir_and_duplicate_names_get_suffix(xochitl, tmp_path):
    all_nbs = nbs.load(xochitl)
    d = by_id(all_nbs)
    root = tmp_path / "out"
    assert nbs.output_dir(d[AUTH], all_nbs, root) == root / "Work" / "Design" / "Auth flow"
    assert nbs.output_dir(d[IDEAS_OLD], all_nbs, root) == root / "Ideas"
    assert nbs.output_dir(d[IDEAS_NEW], all_nbs, root) == root / "Ideas (2)"
    assert nbs.output_dir(d[WEIRD], all_nbs, root) == root / "a-b-c"


def test_include_notebook_and_folder_prefix(xochitl):
    d = by_id(nbs.load(xochitl))
    assert nbs.is_included(d[AUTH], ["Work"])
    assert nbs.is_included(d[AUTH], ["Work/Design"])
    assert nbs.is_included(d[AUTH], ["Work/Design/Auth flow"])
    assert not nbs.is_included(d[AUTH], ["Wor"])
    assert not nbs.is_included(d[AUTH], [])
    assert not nbs.is_included(d[LEGACY], ["Work"])


def test_load_includes(tmp_path):
    f = tmp_path / "include.txt"
    assert nbs.load_includes(f) == []
    f.write_text("# my notebooks\nDaily log\n\n  Work/Design/  \n")
    assert nbs.load_includes(f) == ["Daily log", "Work/Design"]


def test_hash_inside_a_name_is_not_a_comment(tmp_path):
    f = tmp_path / "include.txt"
    f.write_text("# my notebooks\nC# notes\n  # indented comment\nIssue #12\n")
    assert nbs.load_includes(f) == ["C# notes", "Issue #12"]
