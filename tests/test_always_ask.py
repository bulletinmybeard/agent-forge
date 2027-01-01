import asyncio

from agentforge.tools.lab_tools import lab_apply
from agentforge.tools.registry import AlwaysAsk, ToolRegistry, tool
from web.server.confirm import ConfirmationBroker
from web.server.queue.jobs_common import HttpConfirmationBroker


@tool(confirm="Write {name}?", always_ask=True)
def write_thing(name: str) -> str:
    """Write a thing."""
    return f"wrote {name}"


def registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(write_thing)
    return reg


def test_the_prompt_is_marked_and_a_no_stops_the_tool():
    seen = []
    reg = registry()
    reg.set_confirm_handler(lambda prompt: seen.append(prompt) and False)
    assert reg.execute("write_thing", {"name": "a"}) == "Operation cancelled by user."
    assert isinstance(seen[0], AlwaysAsk)


def test_without_a_handler_it_does_not_run():
    assert registry().execute("write_thing", {"name": "a"}) == "Operation cancelled by user."


def test_lab_apply_always_asks():
    assert lab_apply._confirm_always


def test_auto_accept_does_not_answer_it():
    async def run():
        sent = []
        broker = ConfirmationBroker()
        broker.set_sender(sent.append)
        broker.auto_accept = True
        task = asyncio.create_task(broker.request(AlwaysAsk("Write?")))
        await asyncio.sleep(0)
        assert not task.done()
        assert sent[0]["kind"] == "always" and "auto_accepted" not in sent[0]
        broker.resolve(sent[0]["request_id"], True)
        assert (await task).confirmed

    asyncio.run(run())


def test_the_worker_broker_waits_too(monkeypatch):
    sent = []

    async def nothing(self, *args):
        sent.extend(args)

    async def stop(_seconds):
        raise asyncio.CancelledError

    async def run():
        broker = HttpConfirmationBroker("s1")
        broker.auto_accept = True
        monkeypatch.setattr(HttpConfirmationBroker, "_persist_confirm", nothing)
        monkeypatch.setattr(HttpConfirmationBroker, "_broadcast", nothing)
        monkeypatch.setattr("web.server.queue.jobs_common.asyncio.sleep", stop)
        try:
            decision = await broker.request(AlwaysAsk("Write?"))
        except asyncio.CancelledError:
            decision = None
        assert decision is None, "answered without the user"
        assert any(isinstance(item, dict) and item.get("kind") == "always" for item in sent)

    asyncio.run(run())
