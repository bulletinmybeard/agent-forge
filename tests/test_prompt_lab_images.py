"""Prompt Lab images come from the caller, so a provider must only ever get decoded bytes, never a path."""

import asyncio
import base64
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import web.server.api as api_module

PNG = b"\x89PNG\r\n\x1a\nsample"


@pytest.fixture
def sent(monkeypatch):
    """The messages each profile's client was called with."""
    calls: list[list[dict]] = []

    class Client:
        def __init__(self, profile):
            self.profile = SimpleNamespace(provider="sample", model="sample-model", label="")

        async def achat(self, messages, stream):
            calls.append(messages)
            return SimpleNamespace(content="ok", prompt_tokens=0, completion_tokens=0)

    async def unchanged(prompt):
        return SimpleNamespace(original=prompt, refined=prompt, changed=False)

    monkeypatch.setattr(api_module, "_require_prompt_lab", lambda: None)
    monkeypatch.setattr(api_module, "_prompt_lab_db", None)
    monkeypatch.setattr(api_module, "refine_prompt", unchanged)
    monkeypatch.setattr(api_module, "AIClient", Client)
    return calls


def run(images):
    req = api_module.PromptLabRequest(prompt="What is this?", profiles=["sample"], images=images)
    return asyncio.run(api_module.run_prompt_lab(req))


def test_base64_reaches_the_provider_as_bytes(sent):
    run([base64.b64encode(PNG).decode()])
    assert sent[0][-1]["images"] == [PNG]


def test_a_path_is_refused(sent, tmp_path):
    picture = tmp_path / "private.png"
    picture.write_bytes(PNG)
    with pytest.raises(HTTPException) as refused:
        run([base64.b64encode(PNG).decode(), str(picture)])
    assert refused.value.status_code == 400
    assert sent == []


def test_a_path_that_is_valid_base64_is_not_opened(sent, tmp_path, monkeypatch):
    (tmp_path / "file").write_bytes(b"private")
    monkeypatch.chdir(tmp_path)
    run(["file"])
    assert sent[0][-1]["images"] == [base64.b64decode("file")]
