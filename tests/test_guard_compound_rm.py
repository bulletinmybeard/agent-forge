"""A safe-looking first word must not hide a later `rm`; `rm -v -- file` must survive the flag rewrite."""

from unittest.mock import patch

import pytest

from agentforge.tools import shell as shell_module
from agentforge.tools.command_guard import CommandGuard
from agentforge.tools.shell import shell


def _classify(command: str) -> tuple[str, str]:
    guard = CommandGuard()
    with (
        patch("agentforge.tools.command_guard._is_enabled", return_value=True),
        patch("agentforge.tools.command_guard._is_fast_path_enabled", return_value=True),
    ):
        return guard.classify(command), guard.last_source


@pytest.mark.parametrize(
    "command",
    [
        """ls -1 *.pdf | grep -E 'x' | while IFS= read -r f; do rm -v -- "$f"; done""",
        "echo hi; rm important.txt",
        "cat x && rm -v -- y",
        "rm somefile",
        "ls | xargs rm",
        "echo $(rm x)",
        "rmdir old",
    ],
)
def test_any_removal_needs_confirmation(command):
    assert _classify(command) == ("destructive", "deny-list")


@pytest.mark.parametrize("command", ["ls -la", "ls -1 *.pdf | grep x | wc -l", "git status && git log -3"])
def test_plain_read_only_pipelines_keep_the_fast_path(command):
    assert _classify(command) == ("safe", "fast-path")


@pytest.mark.parametrize("command", ["ls | while read f; do echo $f; done", "ls; mv a b", "echo `date`"])
def test_a_part_that_is_not_on_the_safe_list_leaves_the_fast_path(command):
    guard = CommandGuard()
    with (
        patch("agentforge.tools.command_guard._is_enabled", return_value=True),
        patch("agentforge.tools.command_guard._is_fast_path_enabled", return_value=True),
        patch.object(guard, "_get_client", side_effect=RuntimeError("no model in tests")),
        patch("agentforge.tools.command_guard._is_fail_open", return_value=True),
    ):
        guard.classify(command)
    assert guard.last_source != "fast-path"


def test_rm_double_dash_is_not_mangled(tmp_path, monkeypatch):
    monkeypatch.setattr(shell_module, "_fix_platform_compat", lambda command: (command, ""))
    (tmp_path / "a.pdf").write_text("x")
    (tmp_path / "b.pdf").write_text("x")
    out = shell('ls -1 *.pdf | while IFS= read -r f; do rm -v -- "$f"; done', cwd=str(tmp_path))
    assert "illegal option" not in out and "usage" not in out
    assert not list(tmp_path.glob("*.pdf"))


def test_rm_recursive_still_gets_force(tmp_path, monkeypatch):
    monkeypatch.setattr(shell_module, "_fix_platform_compat", lambda command: (command, ""))
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "f").write_text("x")
    shell("rm -r -- d", cwd=str(tmp_path))
    assert not (tmp_path / "d").exists()
