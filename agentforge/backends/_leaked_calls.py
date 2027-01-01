"""Recover Kimi tool calls that Ollama hands back as plain text.

Only a complete block that ends the reply counts: a cut-off call must not run
half an edit, and markup quoted inside an answer is not a call.
"""

from __future__ import annotations

import json
import re

_OPEN = "<|open|>tools<|sep|>"
_CLOSE = "<|close|>tools<|sep|>"
_CALL_RE = re.compile(r'\s*<\|open\|>call tool="([\w.-]+)"[^<]*<\|sep\|>(.*?)<\|close\|>call<\|sep\|>\s*', re.DOTALL)
_ARGUMENT_RE = re.compile(
    r'\s*<\|open\|>argument key="(\w+)" type="(\w+)"<\|sep\|>(.*?)<\|close\|>argument<\|sep\|>\s*', re.DOTALL
)


def _matches(pattern: re.Pattern[str], text: str) -> list[re.Match[str]] | None:
    """Back-to-back matches covering all of *text*, else ``None``."""
    found, end = [], 0
    while match := pattern.match(text, end):
        found.append(match)
        end = match.end()
    return found if found and end == len(text) else None


def extract_leaked_calls(content: str) -> tuple[list[dict] | None, str]:
    """Return ``(tool_calls, content without the block)``; unchanged content if none."""
    text = content.rstrip()
    start = text.find(_OPEN)
    if start < 0 or not text.endswith(_CLOSE):
        return None, content

    calls = []
    for call in _matches(_CALL_RE, text[start + len(_OPEN) : -len(_CLOSE)]) or []:
        body = call[2]
        arguments = _matches(_ARGUMENT_RE, body) if body.strip() else []
        if arguments is None:
            return None, content
        try:
            values = {a[1]: a[3] if a[2] == "string" else json.loads(a[3]) for a in arguments}
        except json.JSONDecodeError:
            return None, content
        calls.append({"name": call[1], "arguments": values})

    return (calls, text[:start].rstrip()) if calls else (None, content)
