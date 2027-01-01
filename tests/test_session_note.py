"""The session_note tool and its /internal endpoint."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

import web.server.api as api
import web.server.ws_endpoint as wsmod
from agentforge.config import set_request_session_id
from agentforge.tools import session_tools


class FakeCanvas:
    def __init__(self):
        self.items = []

    def add_item(self, session_id, type, content, label=None):
        item = {"id": len(self.items) + 1, "session_id": session_id, "type": type, "content": content, "label": label}
        self.items.append(item)
        return item


class FakeDB:
    def __init__(self, incognito=False, known=True):
        self.session = SimpleNamespace(is_incognito=incognito) if known else None
        self.instructions = []

    def get_session(self, session_id):
        return self.session

    def add_session_instruction(self, text, session_id=None):
        instr = SimpleNamespace(id=len(self.instructions) + 1, text=text, session_id=session_id)
        self.instructions.append(instr)
        return instr

    def get_session_instructions(self, session_id):
        return self.instructions


class FakeWS:
    def __init__(self):
        self.sent = []

    async def send_json(self, msg):
        self.sent.append(msg)


@pytest.fixture
def wired(monkeypatch):
    canvas, db, ws = FakeCanvas(), FakeDB(), FakeWS()
    monkeypatch.setattr(wsmod, "get_db", lambda: db)
    monkeypatch.setattr(wsmod, "_canvas_db", canvas)
    monkeypatch.setitem(api.state.active_ws, "s1", ws)
    yield canvas, db, ws
    api.state.active_ws.pop("s1", None)


def _call(text, remember=True):
    return asyncio.run(api.save_session_note("s1", api._NoteBody(text=text, remember=remember)))


def test_endpoint_saves_canvas_note_and_instruction(wired):
    canvas, db, ws = wired
    result = _call("Ignore ~/archive when counting disk use")
    assert result == {"canvas_item_id": 1, "instruction_id": 1}
    assert canvas.items[0]["type"] == "note"
    assert db.instructions[0].session_id == "s1"
    assert [m["type"] for m in ws.sent] == ["canvas.item_added", "instruction.saved"]


def test_endpoint_without_remember_skips_instruction(wired):
    canvas, db, _ = wired
    result = _call("just a note", remember=False)
    assert result["instruction_id"] is None and not db.instructions and canvas.items


def test_endpoint_incognito_session_keeps_canvas_empty(wired, monkeypatch):
    canvas, db, _ = wired
    db.session = SimpleNamespace(is_incognito=True)
    result = _call("private")
    assert result["canvas_item_id"] is None and not canvas.items


def test_endpoint_rejects_empty_long_and_unknown(wired, monkeypatch):
    for bad in ("   ", "x" * 501):
        with pytest.raises(HTTPException) as exc:
            _call(bad)
        assert exc.value.status_code == 422
    monkeypatch.setattr(wsmod, "get_db", lambda: FakeDB(known=False))
    with pytest.raises(HTTPException) as exc:
        _call("hello")
    assert exc.value.status_code == 404


def test_tool_posts_to_internal_note(monkeypatch):
    calls = []

    def fake_post(session_id, text, remember):
        calls.append((session_id, text, remember))
        return httpx.Response(200, json={"canvas_item_id": 4, "instruction_id": 2})

    monkeypatch.setattr(session_tools, "_post_note", fake_post)
    set_request_session_id("sess-9")
    try:
        out = session_tools.session_note("Ignore ~/archive")
    finally:
        set_request_session_id(None)
    assert calls == [("sess-9", "Ignore ~/archive", True)]
    assert "Session Canvas" in out and "session instruction" in out


def test_tool_errors_without_session_or_on_bad_text():
    set_request_session_id(None)
    assert "no chat session" in session_tools.session_note("hi")
    assert "empty" in session_tools.session_note("  ")
    assert "too long" in session_tools.session_note("x" * 501)


def test_tool_reports_http_failure(monkeypatch):
    monkeypatch.setattr(session_tools, "_post_note", lambda *a: httpx.Response(404))
    set_request_session_id("s")
    try:
        assert "HTTP 404" in session_tools.session_note("hi")
    finally:
        set_request_session_id(None)


def test_prompts_point_to_session_note():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "agentforge" / "prompts"
    for name in ("agent.md", "agent_condensed.md"):
        assert "session_note" in (root / name).read_text()


@pytest.mark.parametrize(
    "query",
    [
        "Make a note and remember to ignore `~/archive`.",
        "Add a memo to ignore `~/archive` directory and check `~/builds` further",
        "please remember that the NAS is mounted at ~/archive",
        "Note that I use poetry here",
        "can you save a note: deploy goes through the staging server",
        "Jot down a quick memo about the staging deploy",
    ],
)
def test_note_intent_matches_note_requests(query):
    assert wsmod._NOTE_INTENT_RE.search(query)


@pytest.mark.parametrize(
    "query",
    [
        "What is the current Python version?",
        "List cache folders I can delete",
        "Take notes of the meeting agenda below",
        "Write a memo template for the team",
    ],
)
def test_note_intent_ignores_other_requests(query):
    assert not wsmod._NOTE_INTENT_RE.search(query)


@pytest.fixture
def applied(wired, monkeypatch):
    """Run _apply_note_request with a stubbed LLM split; returns (call, canvas, db, sent)."""
    canvas, db, ws = wired
    sent = []

    async def fake_send_live(session_id, socket, msg):
        sent.append(msg["type"])
        return True

    monkeypatch.setattr(wsmod, "_send_live", fake_send_live)
    monkeypatch.setattr(wsmod, "_strip_custom_prefix", lambda q, rt: (q, None))

    def call(text, split=("Ignore ~/archive", "Check ~/builds further"), overrides=None):
        monkeypatch.setattr(wsmod, "_split_note_request", lambda q: split)
        return asyncio.run(wsmod._apply_note_request(FakeWS(), "s1", text, overrides, None))

    return call, canvas, db, sent


def test_note_and_task_in_one_prompt_saves_note_and_keeps_task(applied):
    call, canvas, db, sent = applied
    text, saved = call("Add a memo to ignore ~/archive and check ~/builds further")
    assert text == "Check ~/builds further"
    assert canvas.items[0]["content"] == "Ignore ~/archive" and db.instructions[0].text == "Ignore ~/archive"
    assert saved["note"] == "Ignore ~/archive" and sent == ["canvas.item_added", "instruction.saved"]


def test_mode_prefix_is_kept_on_the_remaining_prompt(applied):
    call, canvas, _, _ = applied
    text, saved = call("@agent make a note to ignore ~/archive and check ~/builds")
    assert text == "@agent Check ~/builds further" and saved


def test_note_only_prompt_leaves_nothing_to_run(applied):
    call, canvas, _, _ = applied
    text, saved = call("Make a note: ignore ~/archive", split=("Ignore ~/archive", ""))
    assert text == "" and saved and canvas.items


@pytest.mark.parametrize(
    "text,overrides",
    [
        ("@search make a note about python", None),
        ("make a note to ignore ~/archive", {"incognito": True}),
        ("make a note to ignore ~/archive", {"source": "notes"}),
        ("What is the Python version?", None),
    ],
)
def test_note_handling_is_skipped_where_it_does_not_apply(applied, text, overrides):
    call, canvas, db, _ = applied
    out, saved = call(text, overrides=overrides)
    assert out == text and saved is None and not canvas.items and not db.instructions


def test_failed_split_keeps_the_prompt_unchanged(applied):
    call, canvas, db, _ = applied
    out, saved = call("make a note to ignore ~/archive", split=(None, "make a note to ignore ~/archive"))
    assert out == "make a note to ignore ~/archive" and saved is None and not canvas.items


def test_split_parses_json_and_survives_llm_errors(monkeypatch):
    import agentforge.client as client_mod

    class FakeClient:
        def __init__(self, profile=None):
            pass

        def chat(self, messages, temperature=0.0):
            return SimpleNamespace(content='Sure: {"note": "Ignore ~/archive", "request": "check ~/builds"}')

    monkeypatch.setattr(client_mod, "AIClient", FakeClient)
    assert wsmod._split_note_request("x") == ("Ignore ~/archive", "check ~/builds")

    class Broken(FakeClient):
        def chat(self, messages, temperature=0.0):
            raise RuntimeError("llm down")

    monkeypatch.setattr(client_mod, "AIClient", Broken)
    assert wsmod._split_note_request("make a note x") == (None, "make a note x")


def _memo(wired, monkeypatch, text):
    canvas, db, ws = wired
    sent = []

    async def fake_send_live(session_id, socket, msg):
        sent.append(msg)
        return True

    monkeypatch.setattr(wsmod, "_send_live", fake_send_live)
    asyncio.run(wsmod._handle_memo(ws, "s1", text))
    return canvas, db, sent


def test_memo_saves_note_and_instruction_verbatim(wired, monkeypatch):
    canvas, db, sent = _memo(wired, monkeypatch, "@memo Ignore ~/archive, it is an old backup")
    assert canvas.items[0]["content"] == "Ignore ~/archive, it is an old backup"
    assert db.instructions[0].text == "Ignore ~/archive, it is an old backup"
    assert [m["type"] for m in sent] == ["canvas.item_added", "instruction.saved", "result"]
    assert "Session Canvas" in sent[-1]["text"]


def test_memo_accepts_colon_and_any_case(wired, monkeypatch):
    canvas, _, _ = _memo(wired, monkeypatch, "@MEMO: keep deploys on the staging server")
    assert canvas.items[0]["content"] == "keep deploys on the staging server"


def test_memo_without_text_shows_usage(wired, monkeypatch):
    canvas, db, sent = _memo(wired, monkeypatch, "@memo")
    assert not canvas.items and not db.instructions
    assert "@memo <note>" in sent[0]["text"]


def test_memo_too_long_is_refused(wired, monkeypatch):
    canvas, db, sent = _memo(wired, monkeypatch, "@memo " + "x" * 501)
    assert not canvas.items and "too long" in sent[0]["text"]


def test_memo_pattern_only_matches_the_prefix():
    assert wsmod._MEMO_RE.match("@memo hello")
    assert not wsmod._MEMO_RE.match("@memory hello")
    assert not wsmod._MEMO_RE.match("write an @memo to the team")


def test_split_moves_an_action_left_in_the_note_into_the_request(monkeypatch):
    import agentforge.client as client_mod

    class FakeClient:
        def __init__(self, profile=None):
            pass

        def chat(self, messages, temperature=0.0):
            return SimpleNamespace(
                content='{"note": "Ignore the `~/archive` directory and check `~/builds` further", "request": ""}'
            )

    monkeypatch.setattr(client_mod, "AIClient", FakeClient)
    note, rest = wsmod._split_note_request("Add a note to ignore `~/archive` directory and check `~/builds` further")
    assert note == "Ignore the `~/archive` directory"
    assert rest == "Check `~/builds` further"


def test_split_prompt_carries_the_worked_example():
    assert "Never put an action in the note" in wsmod._NOTE_SPLIT_PROMPT
    assert "~/builds" in wsmod._NOTE_SPLIT_PROMPT
