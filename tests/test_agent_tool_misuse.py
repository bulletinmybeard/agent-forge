from __future__ import annotations

import pytest

from agentforge.tools.shell import _detect_agent_tool_misuse


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("ssh remote-server 'uptime; df -h'", "ssh(host="),
        ("ssh -o ConnectTimeout=5 myserver uptime", "ssh(host="),
        ("health_check myserver", "health_check(host="),
    ],
)
def test_remote_tools_get_their_real_call_shown(command, expected):
    message = _detect_agent_tool_misuse(command)
    assert message is not None
    assert message.startswith("BLOCKED:")
    assert expected in message
    assert "parent_id" not in message


def test_other_agent_tools_keep_the_generic_message():
    assert "parent_id" in (_detect_agent_tool_misuse("find_files --root .") or "")


def test_plain_commands_pass():
    assert _detect_agent_tool_misuse("ls -la") is None
