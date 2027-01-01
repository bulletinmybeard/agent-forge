from agentforge.backends.ollama import OllamaBackend

_extract = OllamaBackend._extract_tool_calls_from_text


def test_component_props_in_a_page_are_not_tool_calls():
    page = """<tinker-component name="Slider" props='{"name":"fishCount","label":"Fish"}'></tinker-component>"""
    assert _extract(page) is None


def test_a_call_written_as_json_is_still_read():
    assert _extract('{"name": "git_status", "arguments": {}}') == [{"name": "git_status", "arguments": {}}]
