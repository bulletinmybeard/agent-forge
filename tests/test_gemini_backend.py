"""Gemini (agy) backend: stream-json parsing, guard check, argv/stdin shape, dispatch, example config."""

from __future__ import annotations

import json
import types
from pathlib import Path
from typing import cast

import pytest

import agentforge.backends.gemini as g
from agentforge.backends.gemini import GeminiBackend, GeminiError, parse_events
from agentforge.config import AIProfile, load_merged_yaml


def _result(text: str = "hello", status: str = "SUCCESS", **extra) -> str:
    body = {"status": status, "response": text + "\n", "usage": {"input_tokens": 7, "output_tokens": 2}, **extra}
    return json.dumps({"event": "result", "result": body})


def _tool_step(name: str = "run_command") -> str:
    step = {"step_type": "tool", "state": "ACTIVE", "tool_name": name}
    return json.dumps({"event": "step_update", "step_update": step})


def _backend() -> GeminiBackend:
    b = object.__new__(GeminiBackend)
    b._profile = cast(
        AIProfile, types.SimpleNamespace(model="gemini-4-hydrogen-low", extra_body={}, timeout=5, parse_thinking=False)
    )
    return b


@pytest.fixture(autouse=True)
def _reset_guard_cache(monkeypatch):
    monkeypatch.setattr(g, "_guard_cache", None)
    monkeypatch.delenv(g.ALLOW_UNGUARDED_ENV, raising=False)


def test_parse_events_text_usage_and_trailing_newline():
    text, usage, error, tools = parse_events(_result("hi"))
    assert (text, usage["input_tokens"], error, tools) == ("hi", 7, None, [])


def test_parse_events_error_status_and_tool_steps():
    _, _, error, _ = parse_events(_result(status="ERROR", error="bad model"))
    assert error == "bad model"
    assert parse_events(_tool_step("view_file") + "\n" + _result())[3] == ["view_file"]


def test_wrap_extracts_tool_call_and_raises_on_missing_result():
    call = '{"name":"f","arguments":{"a":1}}'
    resp = _backend()._wrap({"stdout": _result(call), "stderr": "", "returncode": 0, "guarded": True})
    assert resp.tool_calls == [{"name": "f", "arguments": {"a": 1}}] and resp.prompt_tokens == 7
    with pytest.raises(GeminiError, match="without a result"):
        _backend()._wrap({"stdout": "", "stderr": "boom", "returncode": 1})


def test_tool_step_voids_response_only_when_unguarded():
    out = _tool_step() + "\n" + _result()
    with pytest.raises(GeminiError, match="disallowed action"):
        _backend()._wrap({"stdout": out, "stderr": "", "returncode": 0, "guarded": False})
    assert _backend()._wrap({"stdout": out, "stderr": "", "returncode": 0, "guarded": True}).content == "hello"


def test_argv_uses_stdin_stream_json_and_rejects_bad_model():
    argv = g._argv("agy", {"model": "gemini-4-hydrogen-high"})
    assert "--print=" in argv and argv[argv.index("--model") + 1] == "gemini-4-hydrogen-high"
    assert argv[argv.index("--input-format") + 1] == "stream-json"
    with pytest.raises(GeminiError, match="invalid gemini model"):
        g._argv("agy", {"model": "x; rm -rf /"})


def test_stdin_payload_is_text_only_with_image_mentions(tmp_path):
    img = tmp_path / "image-0.png"
    payload = json.loads(g._stdin_payload({"prompt": "p"}, [img]))
    assert payload["event"] == "user" and list(payload["message"]) == ["content"]
    assert payload["message"]["content"].endswith(f"[Attached images]\n@{img}")
    assert json.loads(g._stdin_payload({"prompt": "p"}))["message"]["content"] == "p"


def test_stage_writes_images_into_workdir_and_env_points_at_it():
    workdir, paths = g._stage({"prompt": "p", "media": [{"mime_type": "image/jpeg", "data": "QUJD"}]})
    try:
        assert paths == [workdir / "image-0.jpg"] and paths[0].read_bytes() == b"ABC"
        assert g._env(workdir)[g.WORKDIR_ENV] == str(workdir) and g._env(workdir)[g.GUARD_ENV] == "1"
    finally:
        import shutil

        shutil.rmtree(workdir, ignore_errors=True)


def test_build_request_is_data_only_and_sniffs_image_type(tmp_path):
    png = tmp_path / "a.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\nxx")
    req = _backend()._build_request([{"role": "user", "content": "q", "images": [str(png)]}], None)
    assert req["media"][0]["mime_type"] == "image/png" and set(req) == {"prompt", "model", "media", "timeout"}


def test_guard_listed_json_and_fallback():
    assert g._guard_listed(json.dumps([{"name": "agentforge-guard", "enabled": True}]))
    assert g._guard_listed(json.dumps({"plugins": [{"name": "agentforge-guard"}]}))
    assert not g._guard_listed(json.dumps([{"name": "agentforge-guard", "enabled": False}]))
    assert not g._guard_listed(json.dumps([{"name": "other"}]))
    assert not g._guard_listed("No plugins installed.")


def _fake_agy(tmp_path: Path, plugins: str) -> Path:
    """Fake CLI: `plugin list --json` prints *plugins*; a run echoes env/cwd facts back in the result."""
    fake = tmp_path / "agy"
    fake.write_text(
        "#!/bin/sh\n"
        f"if [ \"$1\" = plugin ]; then echo '{plugins}'; exit 0; fi\n"
        "cat > /dev/null\n"
        'printf \'{"event":"result","result":{"status":"SUCCESS","response":"guard=%s cwd=%s","usage":{}}}\\n\' '
        '"$AGENTFORGE_GEMINI_GUARD" "$(basename "$(pwd)")"\n'
    )
    fake.chmod(0o755)
    return fake


def test_run_refuses_without_guard_plugin(tmp_path, monkeypatch):
    monkeypatch.setenv(g.GEMINI_BIN_ENV, str(_fake_agy(tmp_path, "[]")))
    with pytest.raises(GeminiError, match="agy plugin install"):
        g.run_gemini_request({"prompt": "p", "model": "gemini-4-hydrogen-low"})


def test_run_with_guard_sets_env_and_throwaway_cwd(tmp_path, monkeypatch):
    monkeypatch.setenv(g.GEMINI_BIN_ENV, str(_fake_agy(tmp_path, '[{"name":"agentforge-guard"}]')))
    result = g.run_gemini_request({"prompt": "p", "model": "gemini-4-hydrogen-low", "timeout": 20})
    text = parse_events(result["stdout"])[0]
    assert result["guarded"] is True and text is not None
    assert "guard=1" in text and "cwd=agentforge-gemini-" in text


def test_allow_unguarded_override_marks_result_unguarded(tmp_path, monkeypatch):
    monkeypatch.setenv(g.GEMINI_BIN_ENV, str(_fake_agy(tmp_path, "[]")))
    monkeypatch.setenv(g.ALLOW_UNGUARDED_ENV, "1")
    assert g.run_gemini_request({"prompt": "p", "model": "gemini-4-hydrogen-low"})["guarded"] is False


def test_missing_binary_is_a_gemini_error(monkeypatch):
    monkeypatch.setenv(g.GEMINI_BIN_ENV, "/nonexistent/agy")
    monkeypatch.setenv(g.ALLOW_UNGUARDED_ENV, "1")
    with pytest.raises(GeminiError, match="not found"):
        g.run_gemini_request({"prompt": "p", "model": "gemini-4-hydrogen-low"})


def test_split_mode_dispatches_to_worker_instead_of_running_cli(monkeypatch):
    monkeypatch.setenv("AGENTFORGE_DISPATCH_MODE", "split")
    monkeypatch.setenv("AGENTFORGE_WORKER_ROLE", "remote")
    sent = {}

    def fake_dispatch(request, role):
        sent["role"] = role
        return {"stdout": _result("hi"), "stderr": "", "returncode": 0, "guarded": True}

    monkeypatch.setattr("web.server.queue.dispatch_compat.saq_gemini_exec", fake_dispatch)
    monkeypatch.setattr(g, "run_gemini_request", lambda r: pytest.fail("ran CLI locally"))
    assert _backend().chat([{"role": "user", "content": "hi"}]).content == "hi" and sent["role"] == "local"


def test_empty_reply_with_tools_is_retried(monkeypatch):
    monkeypatch.setenv("AGENTFORGE_DISPATCH_MODE", "in_process")
    replies = iter([_result("{}"), _result(""), _result('{"name":"t","arguments":{}}')])
    monkeypatch.setattr(
        g, "run_gemini_request", lambda r: {"stdout": next(replies), "stderr": "", "returncode": 0, "guarded": True}
    )

    def t(path: str = ""):
        "t"

    resp = _backend().chat([{"role": "user", "content": "x"}], tools=[t])
    assert [tc["name"] for tc in resp.tool_calls or []] == ["t"]


def test_example_yaml_loads_and_effort_maps_match_the_tier_map(tmp_path):
    root = Path(__file__).resolve().parent.parent
    prov = tmp_path / "profiles" / "providers"
    prov.mkdir(parents=True)
    for name in ("ollama", "gemini"):
        (prov / f"{name}.yaml").write_text((root / "profiles/providers" / f"{name}.example.yaml").read_text())
    (tmp_path / "config.yaml").write_text("ai:\n  model: x\n")
    ai = load_merged_yaml(tmp_path / "config.yaml")["ai"]
    tier_map = ai["provider_override_map"]["gemini"]
    assert set(tier_map.values()) <= set(ai["profiles"])
    assert all(ai["profiles"][name]["provider"] == "gemini" for name in set(tier_map.values()))
    assert {"low", "high"} == set(ai["_effort_maps_by_provider"]["gemini"])
    assert all(set(m) == set(tier_map) for m in ai["_effort_maps_by_provider"]["gemini"].values())


def test_guard_plugin_files_are_in_sync():
    hooks = json.loads((g.GUARD_DIR / "hooks.json").read_text())
    assert hooks[g.GUARD_PLUGIN]["PreToolUse"][0]["hooks"][0]["command"] == "./scripts/guard.sh"
    assert json.loads((g.GUARD_DIR / "plugin.json").read_text())["name"] == g.GUARD_PLUGIN
    assert (g.GUARD_DIR / "scripts" / "guard.sh").stat().st_mode & 0o111


def test_guard_script_allows_only_staged_image_reads(tmp_path):
    import subprocess
    import sys

    script = g.GUARD_DIR / "scripts" / "guard.py"
    env = {**__import__("os").environ, g.GUARD_ENV: "1", g.WORKDIR_ENV: str(tmp_path)}

    def decision(payload: dict) -> str:
        out = subprocess.run(
            [sys.executable, str(script)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        ).stdout
        return json.loads(out)["decision"]

    assert (
        decision(
            {"toolCall": {"name": "read_file", "args": {"Path": str(tmp_path / "image-0.png")}}, "cwd": str(tmp_path)}
        )
        == "allow"
    )
    assert decision({"toolCall": {"name": "read_file", "args": {"Path": "/etc/hosts"}}}) == "deny"
    assert decision({"toolCall": {"name": "read_file", "args": {"Path": str(tmp_path / ".." / "x.png")}}}) == "deny"
    assert (
        decision({"toolCall": {"name": "run_command", "args": {"CommandLine": f"cat {tmp_path}/image-0.png"}}})
        == "deny"
    )
    assert decision({"toolCall": {"name": "read_file", "args": {"Path": str(tmp_path / "notes.txt")}}}) == "deny"
    assert decision({"toolCall": "not a dict"}) == "deny"
    img = str(tmp_path / "image-0.png")
    assert decision({"toolCall": {"name": "read_file", "args": {"Path": img, "Other": "../../etc/hosts"}}}) == "deny"
    assert decision({"toolCall": {"name": "read_file", "args": {"Path": "image-0.png"}}}) == "deny"
    assert decision({"toolCall": {"name": "read_file", "args": {"Path": img, "Nested": {"a": "/etc/hosts"}}}}) == "deny"
    assert decision({"toolCall": {"name": "read_file", "args": {"Path": img, "StartLine": 1}}}) == "allow"
