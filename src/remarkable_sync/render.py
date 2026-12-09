"""Render reMarkable v6 pages to PNG and pull out typed text."""

from __future__ import annotations

import io
import logging
import re
from pathlib import Path

import resvg_py
from rmc.exporters import svg as rmc_svg
from rmc.exporters.markdown import print_root_text, collect_anchor_ids
from rmscene import read_tree
from rmscene import scene_items as si

logging.getLogger("rmscene").setLevel(logging.ERROR)

V6_HEADER = b"reMarkable .lines file, version=6"
_PAGE_W_PT = rmc_svg.PAGE_WIDTH_PT
_PAGE_H_PT = rmc_svg.PAGE_HEIGHT_PT
_PX_PER_PT = rmc_svg.SCREEN_WIDTH / _PAGE_W_PT


class UnsupportedFormat(Exception):
    pass


def _tree(rm_path: Path):
    with open(rm_path, "rb") as f:
        if f.read(len(V6_HEADER)) != V6_HEADER:
            raise UnsupportedFormat(f"{rm_path} is not a v6 page (firmware < 3.0?)")
        f.seek(0)
        return read_tree(f)


def has_content(rm_path: Path) -> bool:
    tree = _tree(rm_path)
    if tree.root_text is not None and "".join(str(p) for p in _paragraphs(tree)).strip():
        return True
    return any(isinstance(item, (si.Line, si.GlyphRange)) for item in tree.walk())


def _paragraphs(tree):
    from rmscene.text import TextDocument

    return TextDocument.from_scene_item(tree.root_text).contents


_HEADER_RE = re.compile(r'height="([\d.]+)" width="([\d.]+)" viewBox="([-\d.]+) ([-\d.]+) ([\d.]+) ([\d.]+)"')


def render_png(rm_path: Path, out: Path) -> None:
    """Render a page at screen resolution, always covering at least the full page."""
    tree = _tree(rm_path)
    buf = io.StringIO()
    rmc_svg.tree_to_svg(tree, buf)
    svg = buf.getvalue()

    m = _HEADER_RE.search(svg)
    if m:
        x, y, w, h = (float(v) for v in m.groups()[2:])
        page_x0 = -_PAGE_W_PT / 2
        x0, y0 = min(x, page_x0), min(y, 0.0)
        x1, y1 = max(x + w, page_x0 + _PAGE_W_PT), max(y + h, _PAGE_H_PT)
        w, h = x1 - x0, y1 - y0
        svg = svg[: m.start()] + f'height="{h}" width="{w}" viewBox="{x0} {y0} {w} {h}"' + svg[m.end() :]
    else:
        w = _PAGE_W_PT

    png = resvg_py.svg_to_bytes(svg_string=svg, background="white", width=round(w * _PX_PER_PT))
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_bytes(bytes(png))


def typed_text(rm_path: Path) -> str:
    """Typed (keyboard) text and PDF highlights on the page, as Markdown; '' if none."""
    tree = _tree(rm_path)
    parts = []
    if tree.root_text is not None:
        buf = io.StringIO()
        print_root_text(tree.root_text, buf, set(collect_anchor_ids(tree.root)))
        if buf.getvalue().strip():
            parts.append(buf.getvalue().strip())
    highlights = [f"> {item.text}" for item in tree.walk() if isinstance(item, si.GlyphRange) and item.text]
    if highlights:
        parts.append("Highlighted:\n" + "\n".join(highlights))
    return "\n\n".join(parts)
