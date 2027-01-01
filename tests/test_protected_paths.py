"""Regular users must not change admin files through file tools or the shell."""

from __future__ import annotations

import pytest

from agentforge.tools import protected_paths
from agentforge.tools.code_edit import code_edit, revert_file
from agentforge.tools.filesystem import (
    append_file,
    copy_file,
    create_directory,
    delete_file,
    move_file,
    write_file,
)
from agentforge.tools.shell import shell
from web.server.identity import ADMIN_USER_ID, reset_current_user, set_current_user

REGULAR_USER = "11111111-1111-1111-1111-111111111111"


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(protected_paths, "_ROOT", tmp_path)
    monkeypatch.setattr(protected_paths, "_configured_extras", lambda: [])
    (tmp_path / "user_context.md").write_text("admin notes\n")
    (tmp_path / "config.yaml").write_text("a: 1\n")
    (tmp_path / "profiles").mkdir()
    (tmp_path / "profiles" / "p.yaml").write_text("x: 1\n")
    (tmp_path / "scratch").mkdir()
    return tmp_path


@pytest.fixture
def as_user():
    tokens = []

    def _set(user_id):
        tokens.append(set_current_user(user_id))

    yield _set
    for token in reversed(tokens):
        reset_current_user(token)


def test_regular_user_cannot_write_admin_file(root, as_user):
    as_user(REGULAR_USER)
    target = str(root / "user_context.md")
    assert "admin-only" in write_file(target, "pwned", unique=False)
    assert "admin-only" in append_file(target, "pwned")
    assert (root / "user_context.md").read_text() == "admin notes\n"


def test_regular_user_cannot_touch_protected_directory(root, as_user):
    as_user(REGULAR_USER)
    assert "admin-only" in write_file(str(root / "profiles" / "new.yaml"), "x", unique=False)
    assert "admin-only" in create_directory(str(root / "profiles" / "sub"))
    assert "admin-only" in delete_file(str(root / "profiles"), recursive=True)
    assert (root / "profiles" / "p.yaml").exists()


def test_copy_and_move_guard_destination_and_source(root, as_user):
    as_user(REGULAR_USER)
    other = root / "scratch" / "x.txt"
    other.write_text("hi")
    assert "admin-only" in copy_file(str(other), str(root / "config.yaml"))
    assert "admin-only" in move_file(str(root / "config.yaml"), str(root / "scratch" / "c.yaml"))
    assert (root / "config.yaml").read_text() == "a: 1\n"


def test_symlink_does_not_bypass(root, as_user):
    as_user(REGULAR_USER)
    link = root / "scratch" / "link.md"
    link.symlink_to(root / "user_context.md")
    assert "admin-only" in write_file(str(link), "pwned", unique=False)
    assert (root / "user_context.md").read_text() == "admin notes\n"


def test_code_edit_and_revert_are_guarded(root, as_user):
    as_user(REGULAR_USER)
    assert "admin-only" in code_edit(str(root / "user_context.md"), "add a note")
    assert "admin-only" in revert_file(str(root / "user_context.md"))


def test_other_paths_stay_writable(root, as_user):
    as_user(REGULAR_USER)
    result = write_file(str(root / "scratch" / "ok.txt"), "fine", unique=False)
    assert "admin-only" not in result
    assert (root / "scratch" / "ok.txt").read_text() == "fine"


@pytest.mark.parametrize("caller", [None, ADMIN_USER_ID])
def test_admin_and_no_caller_may_write(root, as_user, caller):
    if caller:
        as_user(caller)
    result = write_file(str(root / "user_context.md"), "admin edit", unique=False)
    assert "admin-only" not in result
    assert (root / "user_context.md").read_text() == "admin edit"


def test_configured_extra_path_is_protected(root, as_user, monkeypatch):
    extra = root / "scratch" / "secret.txt"
    extra.write_text("s")
    monkeypatch.setattr(protected_paths, "_configured_extras", lambda: [str(extra)])
    as_user(REGULAR_USER)
    assert "admin-only" in write_file(str(extra), "x", unique=False)


@pytest.mark.parametrize(
    "command",
    [
        "echo note >> user_context.md",
        "echo note>>user_context.md",
        "sed -i s/a/b/ config.yaml",
        "tee user_context.md < /dev/null",
        "bash -c 'echo x > user_context.md'",
        "cd {root} && echo x > user_context.md",
        "rm user_cont*",
        "rm -rf profiles",
        "cp /dev/null {root}/config.yaml",
        "dd if=/dev/zero of=config.yaml",
    ],
)
def test_shell_refuses_writes_to_admin_files_for_regular_users(root, as_user, command):
    as_user(REGULAR_USER)
    denied = protected_paths.shell_denied(command.format(root=root), root)
    assert denied and "admin-only" in denied
    assert (root / "user_context.md").read_text() == "admin notes\n"


def test_shell_tool_returns_the_denial_without_running(root, as_user):
    as_user(REGULAR_USER)
    result = shell("echo note >> user_context.md", cwd=str(root))
    assert "admin-only" in result
    assert (root / "user_context.md").read_text() == "admin notes\n"


def test_shell_allows_reads_and_unrelated_writes(root, as_user):
    as_user(REGULAR_USER)
    assert protected_paths.shell_denied("cat user_context.md", root) is None
    assert protected_paths.shell_denied("echo ok > scratch/out.txt", root) is None
    assert protected_paths.shell_denied("npm install", root) is None


def test_shell_allows_admin(root, as_user):
    as_user(ADMIN_USER_ID)
    assert protected_paths.shell_denied("echo note >> user_context.md", root) is None
