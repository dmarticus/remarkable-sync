"""Handwriting → Markdown with Claude vision."""

from __future__ import annotations

import base64
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import anthropic

KEYCHAIN_SERVICE = "remarkable-sync"
KEYCHAIN_ACCOUNT = "anthropic"

PROMPT = (
    "Transcribe this handwritten notebook page into Markdown. Keep the writer's structure: "
    "headings, lists, checkboxes (`- [ ]`/`- [x]`), arrows as →. For any drawing or diagram, "
    "add a short `> [drawing: …]` description of what it shows and how parts connect. "
    "Mark illegible words as `[?]`. Output only the Markdown."
)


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
        data = base64.standard_b64encode(Path(png).read_bytes()).decode()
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
                        "content": [
                            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}},
                            {"type": "text", "text": text},
                        ],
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
