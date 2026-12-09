"""Builds a synthetic xochitl directory shaped like firmware 3.x data."""

import json
import shutil
from pathlib import Path

import pytest

SAMPLE_RM = Path(__file__).parent / "fixtures" / "sample.rm"

# Stable ids so tests can refer to them.
WORK = "f0000000-0000-0000-0000-000000000001"
DESIGN = "f0000000-0000-0000-0000-000000000002"
TRASHED_FOLDER = "f0000000-0000-0000-0000-000000000003"
AUTH = "a0000000-0000-0000-0000-000000000001"
WORKSHOP = "a0000000-0000-0000-0000-000000000002"
TRASHED_NB = "a0000000-0000-0000-0000-000000000003"
IN_TRASHED_FOLDER = "a0000000-0000-0000-0000-000000000004"
DELETED_NB = "a0000000-0000-0000-0000-000000000005"
LEGACY = "a0000000-0000-0000-0000-000000000006"
PDF = "a0000000-0000-0000-0000-000000000007"
ORPHAN = "a0000000-0000-0000-0000-000000000008"
IDEAS_OLD = "a0000000-0000-0000-0000-000000000009"
IDEAS_NEW = "a0000000-0000-0000-0000-00000000000a"
WEIRD = "a0000000-0000-0000-0000-00000000000b"


def _meta(root, id_, name, parent="", type_="DocumentType", modified=1_700_000_000_000, created=None, **extra):
    m = {
        "visibleName": name,
        "parent": parent,
        "type": type_,
        "lastModified": str(modified),
        "createdTime": str(created if created is not None else modified),
        "deleted": False,
        **extra,
    }
    (root / f"{id_}.metadata").write_text(json.dumps(m))


def _content(root, id_, file_type="notebook", pages=None, legacy_pages=None):
    c = {"fileType": file_type, "formatVersion": 2 if legacy_pages is None else 1}
    if legacy_pages is not None:
        c["pages"] = legacy_pages
    else:
        c["cPages"] = {"pages": pages or []}
    (root / f"{id_}.content").write_text(json.dumps(c))


def _cpage(pid, idx, deleted=False):
    p = {"id": pid, "idx": {"timestamp": "1:1", "value": idx}}
    if deleted:
        p["deleted"] = {"timestamp": "1:2", "value": 1}
    return p


def _rm(root, nb, pid):
    (root / nb).mkdir(exist_ok=True)
    shutil.copy(SAMPLE_RM, root / nb / f"{pid}.rm")


def build_xochitl(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _meta(root, WORK, "Work", type_="CollectionType")
    _meta(root, DESIGN, "Design", parent=WORK, type_="CollectionType")
    _meta(root, TRASHED_FOLDER, "Old", parent="trash", type_="CollectionType")

    # Pages listed out of order; idx decides order. One deleted page, one blank page (no .rm).
    _meta(root, AUTH, "Auth flow", parent=DESIGN, modified=1_700_000_500_000)
    _content(root, AUTH, pages=[
        _cpage("auth-p2", "bb"),
        _cpage("auth-p1", "ba"),
        _cpage("auth-gone", "bc", deleted=True),
        _cpage("auth-blank", "bd"),
    ])
    _rm(root, AUTH, "auth-p1")
    _rm(root, AUTH, "auth-p2")

    _meta(root, WORKSHOP, "Workshop notes", modified=1_700_000_100_000)
    _content(root, WORKSHOP, pages=[_cpage("ws-p1", "ba")])
    _rm(root, WORKSHOP, "ws-p1")

    _meta(root, TRASHED_NB, "Thrown away", parent="trash")
    _content(root, TRASHED_NB, pages=[_cpage("t-p1", "ba")])
    _meta(root, IN_TRASHED_FOLDER, "Inside old", parent=TRASHED_FOLDER)
    _content(root, IN_TRASHED_FOLDER, pages=[_cpage("io-p1", "ba")])
    _meta(root, DELETED_NB, "Deleted", deleted=True)
    _content(root, DELETED_NB, pages=[_cpage("d-p1", "ba")])

    _meta(root, LEGACY, "Legacy", modified=1_700_000_200_000)
    _content(root, LEGACY, legacy_pages=["leg-p1", "leg-p2"])
    _rm(root, LEGACY, "leg-p1")
    _rm(root, LEGACY, "leg-p2")

    # PDF: three pages, only the second annotated.
    _meta(root, PDF, "Paper", modified=1_700_000_300_000)
    _content(root, PDF, file_type="pdf", pages=[_cpage("pdf-p1", "ba"), _cpage("pdf-p2", "bb"), _cpage("pdf-p3", "bc")])
    (root / f"{PDF}.pdf").write_bytes(b"%PDF-1.4 fake")
    _rm(root, PDF, "pdf-p2")

    _meta(root, ORPHAN, "Orphan", parent="ffffffff-dead-beef-0000-000000000000")
    _content(root, ORPHAN, pages=[_cpage("or-p1", "ba")])
    _rm(root, ORPHAN, "or-p1")

    _meta(root, IDEAS_OLD, "Ideas", created=1_600_000_000_000, modified=1_700_000_400_000)
    _content(root, IDEAS_OLD, pages=[_cpage("io1", "ba")])
    _meta(root, IDEAS_NEW, "Ideas", created=1_650_000_000_000, modified=1_700_000_400_000)
    _content(root, IDEAS_NEW, pages=[_cpage("in1", "ba")])

    _meta(root, WEIRD, "a/b:c")
    _content(root, WEIRD, pages=[_cpage("w1", "ba")])
    return root


@pytest.fixture
def xochitl(tmp_path):
    return build_xochitl(tmp_path / "xochitl")
