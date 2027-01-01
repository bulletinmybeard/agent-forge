"""@chat is told how to draw, only for clients that can show the picture."""

from agentforge.config import set_request_tinker
from web.server.ws_endpoint import _strip_wrapping_fence, _with_pictures


def test_web_clients_get_the_picture_instructions():
    set_request_tinker(True)
    out = _with_pictures("Hello")
    assert out.startswith("Hello\n")
    assert "```svg" in out
    assert "viewBox" in out


def test_other_clients_do_not():
    set_request_tinker(False)
    try:
        assert _with_pictures("Hello") == "Hello"
    finally:
        set_request_tinker(True)


def test_a_reply_that_is_only_a_picture_keeps_its_fence():
    reply = "```svg\n<svg viewBox='0 0 1 1'></svg>\n```"
    assert _strip_wrapping_fence(reply) == reply
