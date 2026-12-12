from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx2 as httpx

from remarkable_sync import transcribe

PNG = Path(__file__).parent / "fixtures" / "tiny.png"


class FakeMessages:
    def __init__(self, response=None, exc=None):
        self.response, self.exc, self.calls = response, exc, []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.exc:
            raise self.exc
        return self.response


def fake_client(**kw):
    msgs = FakeMessages(**kw)
    return SimpleNamespace(beta=SimpleNamespace(messages=msgs)), msgs


def response(text, stop_reason="end_turn"):
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
    )


def test_transcribe_ok(tmp_path):
    client, msgs = fake_client(response=response("# Title\n- [ ] thing"))
    t = transcribe.Transcriber("claude-opus-5-5", client=client)
    r = t.page(PNG, typed_text="", context="Ideas, page 1")
    assert r.ok and r.markdown == "# Title\n- [ ] thing" and r.reason == ""
    call = msgs.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in call["betas"]
    assert call["output_config"] == {"effort": "low"}
    content = call["messages"][0]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["media_type"] == "image/png"
    assert "Ideas, page 1" in content[1]["text"]
    assert "Typed text" not in content[1]["text"]


def test_typed_text_is_passed_along():
    client, msgs = fake_client(response=response("x"))
    transcribe.Transcriber("m", client=client).page(PNG, typed_text="hello typed", context="c")
    assert "Typed text on this page (exact):\nhello typed" in msgs.calls[0]["messages"][0]["content"][1]["text"]


def test_transcribe_refusal():
    client, _ = fake_client(response=response("", stop_reason="refusal"))
    r = transcribe.Transcriber("m", client=client).page(PNG, typed_text="", context="c")
    assert (r.ok, r.reason) == (False, "refused")


def test_transcribe_api_error():
    exc = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    client, _ = fake_client(exc=exc)
    r = transcribe.Transcriber("m", client=client).page(PNG, typed_text="", context="c")
    assert r.ok is False and r.reason.startswith("API error")


def test_missing_key_reason(monkeypatch):
    monkeypatch.setattr(transcribe, "api_key", lambda: None)
    t = transcribe.Transcriber("m")
    r = t.page(PNG, typed_text="", context="c")
    assert (r.ok, r.reason) == (False, "no API key")


def test_api_key_prefers_env(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    assert transcribe.api_key() == "sk-env"


def test_api_key_from_keychain(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return SimpleNamespace(returncode=0, stdout="sk-keychain\n")

    monkeypatch.setattr(transcribe.subprocess, "run", fake_run)
    assert transcribe.api_key() == "sk-keychain"
    assert seen["cmd"][:2] == ["security", "find-generic-password"]
    assert ["-s", "remarkable-sync"] == seen["cmd"][2:4] and ["-a", "anthropic"] == seen["cmd"][4:6]


def _png(tmp_path, w, h):
    from PIL import Image

    p = tmp_path / f"{w}x{h}.png"
    Image.new("RGB", (w, h), "white").save(p)
    return p


def _image_sizes(call):
    import base64, io
    from PIL import Image

    return [
        Image.open(io.BytesIO(base64.b64decode(b["source"]["data"]))).size
        for b in call["messages"][0]["content"]
        if b["type"] == "image"
    ]


def test_normal_page_sent_as_one_image(tmp_path):
    client, msgs = fake_client(response=response("x"))
    transcribe.Transcriber("m", client=client).page(_png(tmp_path, 1404, 1872), typed_text="", context="c")
    assert _image_sizes(msgs.calls[0]) == [(1404, 1872)]


def test_tall_page_split_into_ordered_overlapping_slices(tmp_path):
    client, msgs = fake_client(response=response("x"))
    r = transcribe.Transcriber("m", client=client).page(_png(tmp_path, 1405, 16409), typed_text="", context="c")
    assert r.ok
    sizes = _image_sizes(msgs.calls[0])
    assert len(sizes) > 1 and all(w <= 2000 and h <= 2000 for w, h in sizes)
    # slices overlap, so together they cover more than the page
    assert sum(h for _, h in sizes) > 16409
    content = msgs.calls[0]["messages"][0]["content"]
    assert content[-1]["type"] == "text" and "top to bottom" in content[-1]["text"]


def test_wide_page_scaled_to_fit(tmp_path):
    client, msgs = fake_client(response=response("x"))
    transcribe.Transcriber("m", client=client).page(_png(tmp_path, 5000, 3000), typed_text="", context="c")
    assert all(w <= 2000 and h <= 2000 for w, h in _image_sizes(msgs.calls[0]))
