"""@agent calls every registered tool. The other profiles keep their lists."""

from typing import Any, cast

from web.server.ws_endpoint import SearchRuntime


def test_agent_profile_is_the_live_registry():
    class Registry:
        def list_tools(self) -> list[str]:
            return ["ors_geocode", "shell"]

    rt = SearchRuntime.__new__(SearchRuntime)
    rt.registry = cast(Any, Registry())
    rt.agent_profiles = {
        "agent": ["shell"],
        "pipeline": ["read_file"],
        "thinker": ["shell", "decide"],
    }

    assert rt.tools_for_profile("agent") == ["ors_geocode", "shell"]
    assert rt.tools_for_profile("pipeline") == ["read_file"]
    assert rt.tools_for_profile("thinker") == ["shell", "decide"]


def test_agent_profile_without_a_registry_uses_the_stored_list():
    rt = SearchRuntime.__new__(SearchRuntime)
    rt.registry = None
    rt.agent_profiles = {"agent": ["shell"]}

    assert rt.tools_for_profile("agent") == ["shell"]
