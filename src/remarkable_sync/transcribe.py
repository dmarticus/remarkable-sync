"""Handwriting → Markdown with Claude vision."""

from __future__ import annotations

import base64
import io
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import anthropic
from PIL import Image

KEYCHAIN_SERVICE = "remarkable-sync"
KEYCHAIN_ACCOUNT = "anthropic"

PROMPT = (
    "Transcribe this handwritten notebook page into Markdown. Keep the writer's structure: "
    "headings, lists, checkboxes (`- [ ]`/`- [x]`), arrows as →. For any drawing or diagram, "
    "add a short `> [drawing: …]` description of what it shows and how parts connect. "
    "Mark illegible words as `[?]`. Output only the Markdown."
)


# The API rejects images over 8000 px on a side, and above 20 images per request
# it caps each at 2000 px. Long scrolling pages are sent as overlapping slices.
MAX_SIDE = 2000
SLICE_OVERLAP = 150
SLICES_NOTE = (
    "This page is long, so it is sent as {n} images: consecutive slices from top to bottom, "
    "each overlapping the next a little. Transcribe it once, as one page, without repeating "
    "lines that appear in two slices."
)


def _slices(png: Path) -> list[bytes]:
    """PNG bytes to send: the page itself if it fits, else top-to-bottom overlapping slices."""
    raw = Path(png).read_bytes()
    with Image.open(io.BytesIO(raw)) as img:
        w, h = img.size
        if w <= MAX_SIDE and h <= MAX_SIDE:
            return [raw]
        if w > MAX_SIDE:
            img = img.resize((MAX_SIDE, max(1, round(h * MAX_SIDE / w))), Image.LANCZOS)
            w, h = img.size
        out, top = [], 0
        while True:
            bottom = min(top + MAX_SIDE, h)
            buf = io.BytesIO()
            img.crop((0, top, w, bottom)).save(buf, "PNG")
            out.append(buf.getvalue())
            if bottom >= h:
                return out
            top = bottom - SLICE_OVERLAP


@dataclass(frozen=True)
class TranscriptResult:
    ok: bool
    markdown: str
    reason: str


def api_key() -> str | None:
    if key := os.environ.get("ANTHROPIC_API_KEY"):
        return key
    try:
        proc = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT, "-w"],
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        return None
    key = proc.stdout.strip() if proc.returncode == 0 else ""
    return key or None


class Transcriber:
    def __init__(self, model: str, client=None):
        self.model = model
        self._client = client

    def _get_client(self):
        if self._client is None:
            key = api_key()
            if not key:
                return None
            self._client = anthropic.Anthropic(api_key=key)
        return self._client

    def page(self, png: Path, typed_text: str, context: str) -> TranscriptResult:
        client = self._get_client()
        if client is None:
            return TranscriptResult(False, "", "no API key")

        text = f"{PROMPT}\n\nPage: {context}"
        if typed_text:
            text += f"\n\nTyped text on this page (exact):\n{typed_text}"
        slices = _slices(png)
        if len(slices) > 1:
            text += "\n\n" + SLICES_NOTE.format(n=len(slices))
        images = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                         "data": base64.standard_b64encode(b).decode()}}
            for b in slices
        ]
        try:
            resp = client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                output_config={"effort": "low"},
                messages=[
                    {
                        "role": "user",
                        "content": [*images, {"type": "text", "text": text}],
                    }
                ],
            )
        except anthropic.APIError as e:
            return TranscriptResult(False, "", f"API error: {type(e).__name__}: {e}")

        if resp.stop_reason == "refusal":
            return TranscriptResult(False, "", "refused")
        md = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text").strip()
        if resp.stop_reason == "max_tokens":
            return TranscriptResult(False, md, "truncated")
        return TranscriptResult(True, md, "")
