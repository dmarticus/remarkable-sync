from pathlib import Path

import pytest

from remarkable_sync import render

SAMPLE = Path(__file__).parent / "fixtures" / "sample.rm"


def _ink_ratio(png: Path) -> float:
    # Decode with resvg's sibling: use the stdlib-free approach via macOS sips? Keep it pure:
    import struct
    import zlib

    data = png.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, w, h, ctype = 8, b"", 0, 0, 0
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        kind = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        if kind == b"IHDR":
            w, h, _, ctype = struct.unpack(">IIBB", body[:10])
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
    raw = zlib.decompress(idat)
    bpp = {6: 4, 2: 3}[ctype]
    stride = w * bpp + 1
    # Count rows' non-white bytes cheaply (filter bytes make this approximate but fine).
    dark = sum(1 for i in range(0, len(raw), 7) if raw[i] < 128 and i % stride != 0)
    return dark / (len(raw) / 7)


def test_render_fixture_page_produces_nonblank_full_width_png(tmp_path):
    out = tmp_path / "p.png"
    render.render_png(SAMPLE, out)
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    import struct

    w, h = struct.unpack(">II", out.read_bytes()[16:24])
    assert w >= 1404 and h >= 1872  # at least the whole page, not cropped to the ink
    assert _ink_ratio(out) > 0.001


def test_has_content(tmp_path):
    assert render.has_content(SAMPLE) is True


def test_typed_text_empty_for_handwriting_only():
    assert render.typed_text(SAMPLE) == ""


def test_old_format_is_unsupported(tmp_path):
    old = tmp_path / "old.rm"
    old.write_bytes(b"reMarkable .lines file, version=5          " + b"\0" * 100)
    with pytest.raises(render.UnsupportedFormat):
        render.render_png(old, tmp_path / "x.png")
    with pytest.raises(render.UnsupportedFormat):
        render.has_content(old)
