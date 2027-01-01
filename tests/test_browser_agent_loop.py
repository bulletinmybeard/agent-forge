"""@browser reads the page again after each step. The loop guard must let it."""

from __future__ import annotations

from typing import Any

from agentforge.agent import AgentLoop
from agentforge.browser import BROKEN_CONTROL
from agentforge.tools.registry import ToolRegistry
from tests.test_design_agent_loop import Scripted

READ = ("browser_read", {"what": "page"})
NEXT = ("browser_act", {"action": "click", "target": {"text": "Next"}})


def _run(calls, act="Done."):
    done = []

    def browser_read(what: str = "page") -> str:
        """Read the page."""
        done.append("read")
        return "outline"

    def browser_act(action: str, target: dict = "", value: str = "") -> str:  # ty: ignore[invalid-parameter-default]
        """Do a step."""
        done.append("act")
        return act

    def browser_check(kind: str, target: dict = "", expected: str = "") -> str:  # ty: ignore[invalid-parameter-default]
        """Check something."""
        done.append("check")
        return "Check passed."

    registry = ToolRegistry()
    for made in (browser_read, browser_act, browser_check):
        registry.register(made, in_process=True)
    client: Any = Scripted(calls)
    loop = AgentLoop(client, registry, tools=["browser_read", "browser_act", "browser_check"], max_iterations=0)
    ctx = loop.run("test it")
    nudges = [m for m in ctx.messages if "repeating the same tool call" in str(m.get("content"))]
    return done, ctx, nudges


def test_reading_and_checking_again_after_a_step_is_not_a_loop():
    check = ("browser_check", {"kind": "no_console_errors"})
    steps = [("browser_act", {"action": "fill", "target": {"label": "Expression"}, "value": str(n)}) for n in range(4)]
    done, ctx, nudges = _run([call for step in steps for call in (step, READ, check)])
    assert len(done) == 12 and nudges == [] and ctx.result == "done"


def test_the_same_step_may_repeat():
    done, ctx, nudges = _run([NEXT] * 6)
    assert len(done) == 6 and nudges == [] and ctx.result == "done"


def test_endless_repeats_still_end():
    done, ctx, nudges = _run([NEXT, READ] * 40)
    assert nudges and len(done) < 30 and ctx.result != "done"
    done, ctx, nudges = _run([READ] * 6)
    assert nudges and len(done) == 3 and ctx.result != "done"


def test_a_repeat_in_the_middle_of_a_test_does_not_ask_for_the_answer():
    _, ctx, nudges = _run([NEXT, READ, READ, NEXT, READ])
    assert ctx.result == "done" and len(nudges) == 1
    told = nudges[0]["content"]
    assert "next step that is still open" in told and "browser_finish" in told
    assert "Stop calling tools" not in told


def test_a_broken_control_sends_the_model_to_the_next_step():
    def told(answer):
        ctx = _run([NEXT, READ], act=answer)[1]
        return [m for m in ctx.messages if "That control of the site is broken" in str(m.get("content"))]

    assert told("Done.") == []
    (message,) = told(f"The step failed. Not done, {BROKEN_CONTROL}.")
    assert message["role"] == "user" and "next step" in message["content"]


def test_going_around_a_broken_control_by_address_is_answered():
    jump = ("browser_act", {"action": "goto", "value": "https://shop.example.com/step-two"})

    def told(calls, answer):
        ctx = _run(calls, act=answer)[1]
        return [m for m in ctx.messages if "opened an address by hand" in str(m.get("content"))]

    assert told([NEXT, jump, READ], "Done.") == []
    broken = f"Not done, {BROKEN_CONTROL}."
    assert len(told([NEXT, READ, ("browser_act", {"action": "goto", "value": "/a"}), jump], broken)) == 2


def test_a_long_run_is_told_to_come_to_an_end():
    def told(calls):
        return [m for m in _run(calls)[1].messages if "call browser_finish now" in str(m.get("content"))]

    def checks(count):
        return [("browser_check", {"kind": "text", "expected": f"text {number}"}) for number in range(count)]

    assert told(checks(7)) == []
    assert len(told(checks(8))) == 1
    assert len(told(checks(17))) == 2
    assert len(told([("browser_read", {"what": f"page {number}"}) for number in range(30)])) == 1
