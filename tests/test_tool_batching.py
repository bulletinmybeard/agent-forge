"""Fewer shell round-trips: a bare cat is a full file read, and a streak of
single shell calls gets one nudge to batch the rest.
"""

import io

from agentforge.agent import _single_shell_batch_nudge
from agentforge.tools import shell as sh
from agentforge.tools.shell import _bare_cat_path, shell


def test_bare_cat_path_is_one_file_only():
    assert _bare_cat_path("cat README.md") == "README.md"
    assert _bare_cat_path('cat "my file.md"') == "my file.md"
    assert _bare_cat_path("cat -- README.md") == "README.md"
    assert _bare_cat_path("cat README.md | head -5") is None
    assert _bare_cat_path("cat README.md && ls") is None
    assert _bare_cat_path("cat > out.md") is None
    assert _bare_cat_path("cat -n README.md") is None
    assert _bare_cat_path("head -5 README.md") is None


def test_cat_of_one_file_returns_the_whole_file(tmp_path):
    target = tmp_path / "README.md"
    target.write_text("alpha\nbeta\n")
    output = shell(f"cat {target}")
    assert "alpha" in output
    assert "beta" in output
    assert "1 │" in output
    assert "otherwise do not read the file again." in output


def test_cat_uses_the_shell_cwd(tmp_path):
    (tmp_path / "notes.txt").write_text("from-cwd\n")
    output = shell("cat notes.txt", cwd=str(tmp_path))
    assert "from-cwd" in output


def test_piped_cat_still_runs_in_the_shell(monkeypatch):
    monkeypatch.setattr(sh, "_validate_command", lambda command: None)
    monkeypatch.setattr(sh.subprocess, "Popen", lambda *_a, **_k: _Proc("piped\n"))
    output = shell("cat README.md | head -5")
    assert "piped" in output
    assert "Full file above" not in output


def test_single_shell_nudge_fires_twice_per_streak():
    assert _single_shell_batch_nudge(1) is None
    assert _single_shell_batch_nudge(2) is None
    first = _single_shell_batch_nudge(3)
    assert first is not None
    assert "one shell call" in first
    assert "read_file" in first
    assert _single_shell_batch_nudge(4) is None
    assert _single_shell_batch_nudge(8) is not None
    assert _single_shell_batch_nudge(9) is None


class _Proc:
    pid = 42

    def __init__(self, out: str):
        self.stdout = io.StringIO(out)
        self.stderr = io.StringIO("")
        self.stdin = None

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0
