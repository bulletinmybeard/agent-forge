"""Ollama backend — wraps the ``ollama`` Python client."""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import AsyncGenerator, Callable, Generator
from typing import TYPE_CHECKING, Any

from chalkbox.logging.bridge import get_logger
from ollama import AsyncClient, Client

from ..typing_utils import callable_name
from ._leaked_calls import extract_leaked_calls
from ._thinking import strip_inline_think
from .base import Backend
from .systemone import SystemOneError, build_systemone_body

if TYPE_CHECKING:
    from ..client import ChatResponse
    from ..config import AIProfile

logger = get_logger(__name__)


def _systemone_kwargs(body: dict[str, Any]) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "model": body["model"],
        "state": body["state"],
        "questions": body["questions"],
    }
    if "images" in body:
        kwargs["images"] = body["images"]
    return kwargs


def _invoke_systemone(client: Any, body: dict[str, Any]) -> Any:
    method = getattr(client, "systemone", None)
    if callable(method):
        return method(**_systemone_kwargs(body))
    # ollama-python <= the version pinned here only speaks /api/chat.
    return client._request_raw("POST", "/v1/systemone", json=body)


async def _ainvoke_systemone(client: Any, body: dict[str, Any]) -> Any:
    method = getattr(client, "systemone", None)
    if callable(method):
        result = method(**_systemone_kwargs(body))
        if inspect.isawaitable(result):
            return await result
        return result
    return await client._request_raw("POST", "/v1/systemone", json=body)


def _systemone_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    json_fn = getattr(raw, "json", None)
    if callable(json_fn):
        data = json_fn()
        if isinstance(data, str):
            data = json.loads(data)
        if isinstance(data, dict):
            return data
    dump = getattr(raw, "model_dump", None)
    if callable(dump):
        data = dump()
        if isinstance(data, dict):
            return data
    raise SystemOneError("systemone returned a non-object")


# Installed ollama.Client.chat() kwargs. extra_body keys outside this set
# (e.g. OpenAI-style ``reasoning_effort``) must not be forwarded — they raise
# TypeError and trip the profile fallback chain.
_OLLAMA_CHAT_KEYS = frozenset(inspect.signature(Client.chat).parameters) - {"self"}
_EFFORT_TO_THINK = {"low": "low", "medium": "medium", "high": "high", "max": "high"}


class OllamaBackend(Backend):
    """Backend that talks to a local or remote Ollama server."""

    def __init__(self, profile: AIProfile) -> None:
        super().__init__(profile)
        kwargs = self._build_client_kwargs()
        self._sync = Client(**kwargs)
        self._async = AsyncClient(**kwargs)

    # -- non-streaming ------------------------------------------------------

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[Callable] | None = None,
        temperature: float | None = None,
        deep_think: bool = False,  # noqa: ARG002 -- Bedrock-only
        keep_alive: bool | None = None,
    ) -> ChatResponse:
        params = self._build_chat_params(messages, False, tools, temperature, keep_alive)
        self._log_request(params)
        response = self._sync.chat(**params)
        return self._wrap_response(response)

    async def achat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[Callable] | None = None,
        temperature: float | None = None,
        deep_think: bool = False,  # noqa: ARG002 -- Bedrock-only
        keep_alive: bool | None = None,
    ) -> ChatResponse:
        params = self._build_chat_params(messages, False, tools, temperature, keep_alive)
        self._log_request(params)
        response = await self._async.chat(**params)
        return self._wrap_response(response)

    # -- streaming ----------------------------------------------------------

    def stream(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[Callable] | None = None,
        temperature: float | None = None,
        deep_think: bool = False,  # noqa: ARG002 -- Bedrock-only
        keep_alive: bool | None = None,
    ) -> Generator[dict, None, None]:
        params = self._build_chat_params(messages, True, tools, temperature, keep_alive)
        self._log_request(params)
        stream = self._sync.chat(**params)
        for chunk in stream:
            yield {
                "content": chunk.message.content or "",
                "thinking": getattr(chunk.message, "thinking", None) or "",
                "done": getattr(chunk, "done", False),
                "raw": chunk,
            }

    async def astream(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[Callable] | None = None,
        temperature: float | None = None,
        deep_think: bool = False,  # noqa: ARG002 -- Bedrock-only
        keep_alive: bool | None = None,
    ) -> AsyncGenerator[dict, None]:
        params = self._build_chat_params(messages, True, tools, temperature, keep_alive)
        self._log_request(params)
        stream = await self._async.chat(**params)
        async for chunk in stream:
            yield {
                "content": chunk.message.content or "",
                "thinking": getattr(chunk.message, "thinking", None) or "",
                "done": getattr(chunk, "done", False),
                "raw": chunk,
            }

    # -- internals ----------------------------------------------------------

    def _build_client_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "host": self._profile.host,
            "timeout": self._profile.timeout,
        }
        if self._profile.headers:
            kwargs["headers"] = self._profile.headers
        return kwargs

    def _build_ollama_options(self, temperature: float | None = None) -> dict[str, Any]:
        p = self._profile
        opts: dict[str, Any] = {
            "temperature": temperature if temperature is not None else p.temperature,
        }
        if p.max_tokens:
            opts["num_predict"] = p.max_tokens
        if p.top_p is not None:
            opts["top_p"] = p.top_p
        if p.top_k is not None:
            opts["top_k"] = p.top_k
        if p.repeat_penalty is not None:
            opts["repeat_penalty"] = p.repeat_penalty
        if p.stop is not None:
            opts["stop"] = p.stop
        return opts

    def _build_chat_params(
        self,
        messages: list[dict],
        stream: bool,
        tools: list[Callable] | None,
        temperature: float | None,
        keep_alive: bool | None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self._profile.model,
            "messages": messages,
            "stream": stream,
            "options": self._build_ollama_options(temperature),
        }

        # keep_alive: per-call > profile > omit
        effective = keep_alive if keep_alive is not None else self._profile.keep_alive
        if effective is not None:
            params["keep_alive"] = 0 if not effective else True

        if tools:
            params["tools"] = [self._func_to_tool_spec(fn) for fn in tools]

        # parse_thinking profiles: ask Ollama to put CoT in message.thinking
        # so it is not treated as the user-visible answer. extra_body can
        # override (think: false / "low" / "high").
        if self._profile.parse_thinking:
            params["think"] = True

        self._apply_extra_body(params)
        return params

    def _apply_extra_body(self, params: dict[str, Any]) -> None:
        """Merge profile extra_body into chat() kwargs the client actually accepts."""
        extra = dict(self._profile.extra_body or {})
        effort = extra.pop("reasoning_effort", None)
        nested = extra.pop("options", None)
        if isinstance(nested, dict):
            params.setdefault("options", {}).update(nested)
        for key, value in extra.items():
            if key not in _OLLAMA_CHAT_KEYS:
                logger.debug("dropping extra_body key %r — not a Client.chat() argument", key)
                continue
            if key == "think" and value == "max":
                value = "high"
            params[key] = value
        if effort is not None and not isinstance(params.get("think"), str):
            mapped = _EFFORT_TO_THINK.get(str(effort).lower())
            if mapped and params.get("think") is not False:
                params["think"] = mapped

    # -- decision models (Clef /v1/systemone) -------------------------------

    def systemone(
        self,
        state: str | dict | list,
        questions: str | dict,
        images: list[str] | None = None,
    ) -> dict[str, Any]:
        """Score ``questions`` against ``state`` in one non-autoregressive pass.

        The installed ``ollama`` client has no ``systemone`` method, so this
        POSTs ``/v1/systemone`` on the same host and auth as ``chat``. A
        future client method is used when it exists.
        """
        body = build_systemone_body(self._profile.model, state, questions, images)
        logger.info(
            "Ollama systemone model=%s questions=%d",
            body["model"],
            len(body["questions"]),
        )
        return _systemone_dict(_invoke_systemone(self._sync, body))

    async def asystemone(
        self,
        state: str | dict | list,
        questions: str | dict,
        images: list[str] | None = None,
    ) -> dict[str, Any]:
        body = build_systemone_body(self._profile.model, state, questions, images)
        logger.info(
            "Ollama systemone model=%s questions=%d",
            body["model"],
            len(body["questions"]),
        )
        return _systemone_dict(await _ainvoke_systemone(self._async, body))

    # -- response wrapping --------------------------------------------------

    def _wrap_response(self, raw: Any) -> ChatResponse:
        from ..client import ChatResponse  # noqa: PLC0415  — avoid circular at import time

        content = raw.message.content or ""
        if not isinstance(content, str):
            content = str(content) if content else ""

        # Ollama thinking models (DeepSeek, Qwen3, …) put the CoT in
        # message.thinking when think is on (default for those models). Older
        # paths only looked for inline <think> tags and dropped the native
        # field — empty content after tools then salvaged raw tool dumps.
        thinking: str | None = None
        native_thinking = getattr(raw.message, "thinking", None)
        if isinstance(native_thinking, str) and native_thinking.strip():
            thinking = native_thinking.strip()

        # Strip real CoT <think> blocks when profile says to — fence-aware so
        # quoted examples in code (e.g. this method's own regex) survive.
        if self._profile.parse_thinking and content:
            content, tag_thinking = strip_inline_think(content)
            if tag_thinking:
                if thinking and tag_thinking not in thinking:
                    thinking = f"{thinking}\n{tag_thinking}"
                elif not thinking:
                    thinking = tag_thinking

        # Extract tool calls (native or fallback from JSON content)
        tool_calls = None
        if hasattr(raw.message, "tool_calls") and raw.message.tool_calls:
            tool_calls = [
                {
                    "name": tc.function.name,
                    "arguments": tc.function.arguments,
                }
                for tc in raw.message.tool_calls
            ]
        elif content:
            tool_calls, content = extract_leaked_calls(content)
            if tool_calls:
                logger.warning("ollama: recovered %d tool call(s) written as text", len(tool_calls))
            else:
                tool_calls = self._extract_tool_calls_from_text(content)

        return ChatResponse(
            content=content,
            thinking=thinking,
            tool_calls=tool_calls,
            raw=raw,
            model=getattr(raw, "model", self._profile.model),
            done_reason=getattr(raw, "done_reason", None),
            total_duration=getattr(raw, "total_duration", None),
            prompt_tokens=getattr(raw, "prompt_eval_count", 0) or 0,
            completion_tokens=getattr(raw, "eval_count", 0) or 0,
        )

    # -- tool spec generation -----------------------------------------------

    @staticmethod
    def _func_to_tool_spec(func: Callable) -> dict:
        """Convert a Python function to an Ollama tool specification."""
        sig = inspect.signature(func)
        doc = inspect.getdoc(func) or ""
        description = doc.split("\n")[0] if doc else callable_name(func)

        type_map = {int: "integer", float: "number", str: "string", bool: "boolean", list: "array", dict: "object"}

        properties: dict[str, dict] = {}
        required: list[str] = []

        for pname, param in sig.parameters.items():
            if pname == "self":
                continue
            ptype = type_map.get(param.annotation, "string")
            properties[pname] = {"type": ptype}

            # Try to pull a one-liner description from the docstring
            for line in doc.split("\n"):
                if pname in line and ":" in line:
                    properties[pname]["description"] = line.split(":", 1)[-1].strip()
                    break

            if param.default is param.empty:
                required.append(pname)

        return {
            "type": "function",
            "function": {
                "name": callable_name(func),
                "description": description,
                "parameters": {"type": "object", "properties": properties, "required": required},
            },
        }

    @staticmethod
    def _extract_tool_calls_from_text(text: str) -> list[dict] | None:
        """Fallback: pull tool calls from JSON in the model's text output."""
        calls = []
        for match in re.finditer(r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", text, re.DOTALL):
            try:
                obj = json.loads(match.group(0))
                # A name alone is not a call: a page's component props are JSON with a name too.
                if isinstance(obj, dict) and "name" in obj and "arguments" in obj:
                    calls.append(
                        {
                            "name": obj["name"],
                            "arguments": obj["arguments"],
                        }
                    )
            except (json.JSONDecodeError, KeyError):
                continue
        return calls or None

    # -- logging ------------------------------------------------------------

    def _log_request(self, params: dict) -> None:
        logger.debug(
            "Chat request — model=%s messages=%d stream=%s tools=%s options=%s",
            params["model"],
            len(params["messages"]),
            params["stream"],
            len(params["tools"]) if params.get("tools") else 0,
            {k: v for k, v in params.get("options", {}).items()},
        )
        # Full per-message dump — only at DEBUG so it doesn't flood INFO logs.
        for i, msg in enumerate(params["messages"]):
            role = msg.get("role", "?")
            content = msg.get("content", "")
            content_len = len(content) if content else 0
            has_tool_calls = "tool_calls" in msg
            has_images = "images" in msg
            logger.debug(
                "  msg[%d] role=%s content_len=%d tool_calls=%s images=%s | %s",
                i,
                role,
                content_len,
                has_tool_calls,
                has_images,
                (content[:200] + "...") if content_len > 200 else content,
            )
