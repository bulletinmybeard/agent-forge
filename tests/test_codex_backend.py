"""Codex backend: prompt flattening, JSONL parsing, tool-call extraction, config load."""

from __future__ import annotations

import types
from pathlib import Path
from typing import Any, cast

import pytest

from agentforge.backends.codex import (
    CodexBackend,
    CodexError,
    _argv,
    build_prompt,
    parse_events,
    run_codex_request,
)
from agentforge.config import AIProfile, load_merged_yaml

JSONL = "\n".join(
    [
        '{"type":"thread.started","thread_id":"t"}',
        '{"type":"item.completed","item":{"type":"agent_message","text":"hello"}}',
        '{"type":"turn.completed","usage":{"input_tokens":7,"output_tokens":2}}',
    ]
)


def _backend() -> CodexBackend:
    b = object.__new__(CodexBackend)
    b._profile = cast(AIProfile, types.SimpleNamespace(model="gpt-6-sol", extra_body={}, timeout=5))
    return b


def test_parse_events_text_and_usage():
    texts, usage, error = parse_events(JSONL)
    assert texts == ["hello"] and usage["input_tokens"] == 7 and error is None


def test_parse_events_error():
    _, _, error = parse_events('{"type":"turn.failed","error":{"message":"nope"}}')
    assert error == "nope"


def test_wrap_raises_on_error_event():
    with pytest.raises(CodexError):
        _backend()._wrap('{"type":"error","message":"boom"}', "", 1)


def test_wrap_extracts_tool_call_and_tokens():
    out = '{"type":"item.completed","item":{"type":"agent_message","text":"{\\"name\\": \\"f\\", \\"arguments\\": {\\"a\\": 1}}"}}'
    resp = _backend()._wrap(out, "", 0)
    assert resp.tool_calls == [{"name": "f", "arguments": {"a": 1}}]


def test_build_prompt_flattens_roles_and_tools():
    def lookup(q: str) -> str:
        """Search things."""
        return q

    prompt = build_prompt(
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": "lookup", "arguments": {"q": "x"}}}],
            },
            {"role": "tool", "content": "res", "tool_name": "lookup"},
        ],
        [lookup],
    )
    assert "[System]\nsys" in prompt and "[Tool result: lookup]\nres" in prompt
    assert '"name": "lookup"' in prompt and prompt.rstrip().endswith("[Assistant]")


def test_build_request_is_data_only():
    b = _backend()
    b._profile.extra_body = {"reasoning_effort": "MAX"}
    req = b._build_request([{"role": "user", "content": "hi", "images": [b"\x89PNG"]}], None)
    assert set(req) == {"prompt", "model", "effort", "images", "timeout"}
    assert req["effort"] == "max" and len(req["images"]) == 1


def test_argv_effort_and_stdin_prompt():
    argv = _argv("codex", {"model": "gpt-6-sol", "effort": "max"}, Path("/w"), [Path("/w/i.img")])
    assert argv[-1] == "-" and 'model_reasoning_effort="xhigh"' in argv and "-i" in argv
    assert argv[argv.index("--disable") + 1] == "shell_tool" and "unified_exec" in argv


def test_argv_rejects_bad_model_name():
    with pytest.raises(CodexError):
        _argv("codex", {"model": "x --dangerously-bypass-approvals-and-sandbox"}, Path("/w"), [])
    with pytest.raises(CodexError):
        _argv("codex", {"model": "--oss"}, Path("/w"), [])


def test_run_codex_request_uses_cli_binary(tmp_path, monkeypatch):
    fake = tmp_path / "codex"
    fake.write_text("#!/bin/sh\ncat >/dev/null\necho '" + JSONL.splitlines()[1] + "'\n")
    fake.chmod(0o755)
    monkeypatch.setenv("AGENTFORGE_CODEX_BIN", str(fake))
    result = run_codex_request({"prompt": "p", "model": "gpt-6-sol", "timeout": 10})
    assert parse_events(result["stdout"])[0] == ["hello"]


def test_missing_binary_is_a_codex_error(monkeypatch):
    monkeypatch.setenv("AGENTFORGE_CODEX_BIN", "/nonexistent/codex")
    with pytest.raises(CodexError, match="not found"):
        run_codex_request({"prompt": "p", "model": "gpt-6-sol"})


def test_split_mode_dispatches_to_worker_instead_of_running_cli(monkeypatch):
    monkeypatch.setenv("AGENTFORGE_DISPATCH_MODE", "split")
    monkeypatch.setenv("AGENTFORGE_WORKER_ROLE", "remote")  # the API/container side
    sent = {}

    def fake_dispatch(request, role):
        sent["role"], sent["request"] = role, request
        return {"stdout": JSONL, "stderr": "", "returncode": 0}

    monkeypatch.setattr("web.server.queue.dispatch_compat.saq_codex_exec", fake_dispatch)
    monkeypatch.setattr("agentforge.backends.codex.run_codex_request", lambda r: pytest.fail("ran CLI locally"))
    resp = _backend().chat([{"role": "user", "content": "hi"}])
    assert resp.content == "hello" and sent["role"] == "local"


def test_in_process_mode_runs_cli_here(monkeypatch):
    monkeypatch.setenv("AGENTFORGE_DISPATCH_MODE", "in_process")
    monkeypatch.setattr(
        "agentforge.backends.codex.run_codex_request",
        lambda r: {"stdout": JSONL, "stderr": "", "returncode": 0},
    )
    assert _backend().chat([{"role": "user", "content": "hi"}]).content == "hello"


def test_example_yaml_loads_and_maps_every_tier(tmp_path):
    root = Path(__file__).resolve().parent.parent
    prov = tmp_path / "profiles" / "providers"
    prov.mkdir(parents=True)
    for name in ("ollama", "codex"):
        (prov / f"{name}.yaml").write_text((root / "profiles/providers" / f"{name}.example.yaml").read_text())
    (tmp_path / "config.yaml").write_text("ai:\n  model: x\n")
    raw = load_merged_yaml(tmp_path / "config.yaml")
    cmap = raw["ai"]["provider_override_map"]["codex"]
    assert set(cmap.values()) == {"codex-gpt-6-sol"}
    assert raw["ai"]["profiles"]["codex-gpt-6-sol"]["provider"] == "codex"


def test_command_execution_item_is_rejected():
    out = '{"type":"item.started","item":{"type":"command_execution","command":"ls"}}'
    with pytest.raises(CodexError):
        _backend()._wrap(out, "", 0)


def test_decode_image_ignores_non_image_paths(tmp_path):
    from agentforge.backends.codex import _decode_image

    f = tmp_path / "secret.txt"
    f.write_text("x")
    assert _decode_image(str(f)) is None


def test_tools_worker_concurrency_env_and_floor(monkeypatch):
    from agentforge.tools.routing import tools_worker_concurrency

    monkeypatch.setenv("AGENTFORGE_SAQ_TOOLS_CONCURRENCY", "6")
    assert tools_worker_concurrency() == 6
    monkeypatch.setenv("AGENTFORGE_SAQ_TOOLS_CONCURRENCY", "0")
    assert tools_worker_concurrency() == 4


def test_dropped_image_reference_is_logged_with_reason(tmp_path, caplog):
    import logging

    from agentforge.backends.codex import _collect_images

    odd = tmp_path / "scan.heic"
    odd.write_bytes(b"x")
    with caplog.at_level(logging.WARNING):
        assert _collect_images([{"role": "user", "content": "", "images": [str(odd)]}]) == []
    assert "image reference dropped" in caplog.text and "allowed=False" in caplog.text


def test_empty_reply_with_tools_is_retried(monkeypatch):
    import json
    import types

    from agentforge.backends import codex as c

    def ev(text):
        return json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": text}})

    replies = iter([ev("{}"), ev(""), ev('{"name":"t","arguments":{}}')])
    monkeypatch.setattr(c, "_target_role", lambda: None)
    monkeypatch.setattr(c, "run_codex_request", lambda req: {"stdout": next(replies), "stderr": "", "returncode": 0})
    b = object.__new__(c.CodexBackend)
    b._profile = cast(Any, types.SimpleNamespace(model="gpt-6-sol", extra_body={}, timeout=5, parse_thinking=False))

    def t(path: str = ""):
        "t"

    assert [tc["name"] for tc in b.chat([{"role": "user", "content": "x"}], tools=[t]).tool_calls or []] == ["t"]


def test_argv_disables_codex_builtin_surfaces():
    from agentforge.backends.codex import _argv

    argv = _argv("codex", {"model": "gpt-6-sol"}, Path("/tmp/w"), [])
    flags = [argv[i + 1] for i, a in enumerate(argv) if a == "--disable"]
    assert {"browser_use", "apps", "plugins", "view_image", "shell_tool"} <= set(flags)
    assert 'web_search="disabled"' in argv


def test_raw_newlines_in_tool_call_string_still_parse():
    import json
    import types

    from agentforge.backends import codex as c

    text = '{"name":"shell","arguments":{"command":"python3 - <<\'PY\'\nprint(1)\nPY","timeout":"120"}}'
    out = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": text}})
    b = object.__new__(c.CodexBackend)
    b._profile = cast(Any, types.SimpleNamespace(model="gpt-6-sol", extra_body={}, timeout=5, parse_thinking=False))
    resp = b._wrap(out, "", 0)
    assert [tc["name"] for tc in resp.tool_calls or []] == ["shell"]


def test_unparseable_tool_call_counts_as_empty_for_retry():
    from agentforge.backends import codex as c
    from agentforge.client import ChatResponse

    resp = ChatResponse(content='{"name":"shell","arguments":{"command":"x" broken', tool_calls=None)
    assert c._is_empty_reply(resp)
