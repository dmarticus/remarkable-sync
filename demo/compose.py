"""Build the side-by-side Twitter video: handwritten pages (left) + terminal take (right).

Usage: uv run python demo/compose.py ~/remarkable-demo/notes/Scratchpad demo/out/terminal.mp4 OUT.mov
"""

import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

W, H, PANEL_W = 1920, 1080, 840
BG = (30, 30, 46)  # matches the terminal theme
FONT = "/System/Library/Fonts/SFNS.ttf"


def page_crop(png: Path) -> Image.Image:
    """The written part of a page, with a margin, on white."""
    img = Image.open(png).convert("RGB")
    box = ImageOps.invert(img.convert("L")).point(lambda v: 255 if v > 40 else 0).getbbox()
    pad = 60
    box = (max(box[0] - pad, 0), max(box[1] - pad, 0), min(box[2] + pad, img.width), min(box[3] + pad, img.height))
    return img.crop(box)


def panel(pages_dir: Path) -> Image.Image:
    out = Image.new("RGB", (PANEL_W, H), BG)
    draw = ImageDraw.Draw(out)
    draw.text((60, 70), "handwritten on my reMarkable", font=ImageFont.truetype(FONT, 34), fill=(205, 214, 244))
    crops = [page_crop(p) for p in sorted(pages_dir.glob("page-*.png"))]
    inner_w = PANEL_W - 120
    scaled = [c.resize((inner_w, round(c.height * inner_w / c.width)), Image.LANCZOS) for c in crops]
    gap, top = 36, 150
    total = sum(s.height for s in scaled) + gap * (len(scaled) - 1)
    if total > H - top - 60:  # shrink to fit
        f = (H - top - 60 - gap * (len(scaled) - 1)) / sum(s.height for s in scaled)
        scaled = [s.resize((round(s.width * f), round(s.height * f)), Image.LANCZOS) for s in scaled]
    y = top
    for s in scaled:
        x = (PANEL_W - s.width) // 2
        out.paste(s, (x, y))
        y += s.height + gap
    return out


def main(pages_dir: str, terminal: str, out: str) -> None:
    left = Path(out).with_suffix(".panel.png")
    panel(Path(pages_dir).expanduser()).save(left)
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-loop", "1", "-i", str(left), "-i", terminal,
            "-filter_complex", f"[1:v]scale={W - PANEL_W}:{H}[t];[0:v][t]hstack=inputs=2:shortest=1,format=yuv420p[v]",
            "-map", "[v]", "-r", "30", "-c:v", "libx264", "-crf", "18", "-preset", "slow",
            "-shortest", "-movflags", "+faststart", out,
        ],
        check=True,
    )
    left.unlink()


if __name__ == "__main__":
    main(*sys.argv[1:])
