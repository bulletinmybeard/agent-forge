"""file_write.auto_accept_paths: writes inside listed folders skip the confirm prompt."""

from __future__ import annotations

from types import SimpleNamespace

import agentforge.tools.auto_accept_paths as aap
from agentforge.agent import AgentLoop


class _Reg:
    def __init__(self):
        self.diffs: list[dict] = []
        self.prompts: list[str] = []

    def supports_preview_confirm(self) -> bool:
        return True

    def emit_file_diff(self, payload: dict) -> None:
        self.diffs.append(payload)

    def run_confirm(self, prompt: str):
        self.prompts.append(prompt)
        return False


def _write(monkeypatch, tmp_path, path: str, roots: list[str]):
    monkeypatch.setenv("AGENTFORGE_SNAPSHOT_DIR", str(tmp_path / "snaps"))
    monkeypatch.setattr(aap, "configured_roots", lambda: roots)
    reg = _Reg()
    agent = AgentLoop(client=SimpleNamespace(), registry=reg)  # ty: ignore[invalid-argument-type]
    agent._dispatch_tool = lambda name, args, **kw: f"Wrote to {args.get('path')}"  # ty: ignore[invalid-assignment]
    result = agent._preview_confirm_write("write_file", {"path": path, "content": "x = 1\n"})
    return result, reg


def test_write_inside_listed_folder_skips_the_prompt(monkeypatch, tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    result, reg = _write(monkeypatch, tmp_path, str(scratch / "dupcheck.py"), [str(scratch)])
    assert result.startswith("Wrote to")
    assert reg.prompts == []
    assert [d["action"] for d in reg.diffs] == ["proposed", "written"]


def test_write_outside_listed_folders_still_asks(monkeypatch, tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    result, reg = _write(monkeypatch, tmp_path, str(tmp_path / "elsewhere.py"), [str(scratch)])
    assert len(reg.prompts) == 1
    assert [d["action"] for d in reg.diffs] == ["proposed"]


def test_dotdot_and_symlink_escapes_do_not_count(tmp_path):
    scratch = tmp_path / "scratch"
    outside = tmp_path / "outside"
    scratch.mkdir()
    outside.mkdir()
    (scratch / "link").symlink_to(outside)
    roots = [str(scratch)]
    assert aap.auto_accepts_write(str(scratch / "sub" / "a.py"), roots)
    assert not aap.auto_accepts_write(str(scratch / ".." / "outside" / "a.py"), roots)
    assert not aap.auto_accepts_write(str(scratch / "link" / "a.py"), roots)
    assert not aap.auto_accepts_write(str(scratch), roots), "the folder itself is not a file inside it"


def test_root_slash_is_ignored(tmp_path):
    assert not aap.auto_accepts_write(str(tmp_path / "a.py"), ["/"])


def test_missing_key_defaults_to_tmp_and_empty_list_disables(monkeypatch):
    monkeypatch.setattr(aap, "get_config", lambda: SimpleNamespace(get=lambda key: None))
    assert aap.configured_roots() == ["/tmp"]
    monkeypatch.setattr(aap, "get_config", lambda: SimpleNamespace(get=lambda key: []))
    assert aap.configured_roots() == []
