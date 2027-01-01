"""Codex backend — drives the ``codex exec`` CLI (ChatGPT subscription auth).

The API/containers never run ``codex`` themselves. The backend builds a plain
request dict (prompt, model, effort, images — no argv) and sends it over SAQ to
the worker role that owns the CLI: ``codex_exec`` in ``tool_routing.yaml``,
``local`` by default, i.e. the Mac worker where ``codex`` is installed and
logged in. The worker rebuilds the argv itself (:func:`run_codex_request`).
In ``in_process`` dispatch mode, or when this process already has that role,
the CLI runs in-process.

Codex is an agent CLI, not a chat API, so it is pinned to plain chat:
read-only sandbox, throwaway working dir, no session persistence, and any
tool/command item in the event stream voids the response. AgentForge keeps its
own agent loop and tools; they are described in the prompt and the model
answers with the same ``{"name": ..., "arguments": {...}}`` JSON that the
Ollama text fallback already parses.

Known limits: no token streaming (``codex exec`` emits whole messages), and
``temperature`` / ``max_tokens`` / sampling params are ignored by the CLI.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import AsyncGenerator, Callable, Generator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from chalkbox.logging.bridge import get_logger

from ..config import get_request_effort
from ._thinking import strip_inline_think
from ..typing_utils import callable_name
from .base import Backend
from .ollama import OllamaBackend

if TYPE_CHECKING:
    from ..client import ChatResponse
    from ..config import AIProfile

logger = get_logger(__name__)

CODEX_BIN_ENV = "AGENTFORGE_CODEX_BIN"
_EFFORT_MAP = {"low": "low", "medium": "medium", "high": "high", "max": "xhigh"}
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,100}$")
_ALLOWED_ITEMS = {"agent_message", "reasoning"}
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}

_CHAT_PREAMBLE = (
    "You are the model behind another application's chat. Your own sandbox tools "
    "(shell, file edits, apply_patch) are disabled here: never use them. "
    "The application has its own tools; when the user asks for an action such as "
    "writing a file or running a command, perform it by calling one of the "
    "application's tools listed below, if one exists. Do not claim you were "
    "forbidden from using tools. Without a suitable tool, answer from the conversation."
)

_TOOL_INSTRUCTIONS = (
    "Application tools you CAN call. To call one, reply with ONLY a JSON object "
    '{"name": "<tool>", "arguments": {...}} (one object per call, no prose around it). '
    "Pass file paths exactly as the user wrote them (e.g. ~/Downloads); the application resolves them. "
    "Tool results arrive as 'Tool result' turns; then continue or give the final answer. "
    "If no tool is needed, answer normally. "
    "These tools are connected and working: never say a tool is unavailable or that you lack access. "
    "If the instructions below ask for a 'structured tool_call', this JSON object is that format."
)

_TOOL_REMINDER = (
    "[Reminder] The tools listed above are available. If the request needs one, reply with ONLY the "
    'JSON {"name": ..., "arguments": {...}} and nothing else.'
)


_DISABLED_FEATURES = (
    "browser_use",
    "browser_use_external",
    "in_app_browser",
    "apps",
    "plugins",
    "image_generation",
    "view_image",
)

_EMPTY_RETRIES = 2


def _looks_like_tool_call(text: str) -> bool:
    t = text.lstrip()
    return t.startswith('{"name"') and '"arguments"' in t


def _lenient_tool_calls(text: str) -> list[dict[str, Any]] | None:
    """Parse a bare ``{"name","arguments"}`` reply the strict extractor rejected.

    Models put raw newlines inside the ``command`` string of multi-line shell calls;
    ``strict=False`` accepts those.
    """
    if not _looks_like_tool_call(text):
        return None
    try:
        obj = json.loads(text.strip(), strict=False)
    except ValueError:
        return None
    if isinstance(obj, dict) and isinstance(obj.get("name"), str) and isinstance(obj.get("arguments"), dict):
        return [{"name": obj["name"], "arguments": obj["arguments"]}]
    return None


def _is_empty_reply(resp: ChatResponse) -> bool:
    """Empty, ``{}`` or a tool call that would not parse: none is a usable answer."""
    if resp.tool_calls:
        return False
    text = (resp.content or "").strip()
    return text in ("", "{}") or _looks_like_tool_call(text)


class CodexError(RuntimeError):
    """``codex exec`` failed or reported an error event."""


# -- backend ----------------------------------------------------------------


class CodexBackend(Backend):
    """Backend that sends ``codex exec`` runs to the worker that has the CLI."""

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[Callable] | None = None,
        temperature: float | None = None,  # noqa: ARG002 -- CLI has no sampling flags
        deep_think: bool = False,  # noqa: ARG002 -- Bedrock-only
        keep_alive: bool | None = None,  # noqa: ARG002 -- Ollama-only
    ) -> ChatResponse:
        request = self._build_request(messages, tools)
        role = _target_role()
        if role is None:
            result = run_codex_request(request)
        else:
            from web.server.queue.dispatch_compat import saq_codex_exec  # noqa: PLC0415

            result = saq_codex_exec(request, role)
        resp = self._wrap(result["stdout"], result["stderr"], result["returncode"])
        for attempt in range(_EMPTY_RETRIES if tools else 0):
            if not _is_empty_reply(resp):
                break
            logger.warning("codex: empty reply with tools, retry %d/%d", attempt + 1, _EMPTY_RETRIES)
            result = run_codex_request(request) if role is None else saq_codex_exec(request, role)
            resp = self._wrap(result["stdout"], result["stderr"], result["returncode"])
        return resp

    async def achat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[Callable] | None = None,
        temperature: float | None = None,  # noqa: ARG002
        deep_think: bool = False,  # noqa: ARG002
        keep_alive: bool | None = None,  # noqa: ARG002
    ) -> ChatResponse:
        request = self._build_request(messages, tools)
        role = _target_role()
        if role is None:
            result = await arun_codex_request(request)
        else:
            from web.server.queue.dispatch_compat import asaq_codex_exec  # noqa: PLC0415

            result = await asaq_codex_exec(request, role)
        resp = self._wrap(result["stdout"], result["stderr"], result["returncode"])
        for attempt in range(_EMPTY_RETRIES if tools else 0):
            if not _is_empty_reply(resp):
                break
            logger.warning("codex: empty reply with tools, retry %d/%d", attempt + 1, _EMPTY_RETRIES)
            result = (
                await arun_codex_request(request) if role is None else await asaq_codex_exec(request, role)
            )
            resp = self._wrap(result["stdout"], result["stderr"], result["returncode"])
        return resp

    # Single chunk: the CLI has no token stream.

    def stream(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[Callable] | None = None,
        temperature: float | None = None,
        deep_think: bool = False,
        keep_alive: bool | None = None,
    ) -> Generator[dict, None, None]:
        resp = self.chat(messages, tools=tools, temperature=temperature, deep_think=deep_think, keep_alive=keep_alive)
        yield {"content": resp.content, "thinking": "", "done": True, "raw": resp.raw}

    async def astream(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[Callable] | None = None,
        temperature: float | None = None,
        deep_think: bool = False,
        keep_alive: bool | None = None,
    ) -> AsyncGenerator[dict, None]:
        resp = await self.achat(
            messages, tools=tools, temperature=temperature, deep_think=deep_think, keep_alive=keep_alive
        )
        yield {"content": resp.content, "thinking": "", "done": True, "raw": resp.raw}

    def _build_request(self, messages: list[dict[str, Any]], tools: list[Callable] | None) -> dict[str, Any]:
        """JSON-safe payload for the worker. Images are read here, never on the worker."""
        # Profile pin wins; else the session's effort level drives the CLI's reasoning.
        effort = (self._profile.extra_body or {}).get("reasoning_effort") or get_request_effort()
        prompt = build_prompt(messages, tools)
        images = [base64.b64encode(data).decode() for data in _collect_images(messages)]
        logger.info(
            "codex request: model=%s messages=%d prompt_chars=%d image_refs=%d images_sent=%d "
            "attached_blocks=%d tools=%d",
            self._profile.model,
            len(messages),
            len(prompt),
            sum(len(m.get("images") or []) for m in messages),
            len(images),
            prompt.count("--- Attached file:") + prompt.count("### Attached document:"),
            len(tools or []),
        )
        if tools and len(tools) <= 60:
            logger.info("codex request tools: %s", ", ".join(callable_name(fn) for fn in tools))
        return {
            "prompt": prompt,
            "model": self._profile.model,
            "effort": str(effort).lower() if effort is not None else None,
            "images": images,
            "timeout": int(self._profile.timeout),
        }

    def _wrap(self, stdout: str, stderr: str, returncode: int) -> ChatResponse:
        from ..client import ChatResponse  # noqa: PLC0415  — avoid circular at import time

        texts, usage, error = parse_events(stdout)
        if error:
            raise CodexError(error)
        if returncode != 0 and not texts:
            tail = (stderr or stdout).strip()[-500:]
            raise CodexError(f"codex exec exited {returncode}: {tail}")

        content = texts[-1] if texts else ""
        thinking: str | None = None
        if getattr(self._profile, "parse_thinking", False) and content:
            content, thinking = strip_inline_think(content)
        tool_calls = OllamaBackend._extract_tool_calls_from_text(content) if content else None
        if not tool_calls and content:
            tool_calls = _lenient_tool_calls(content)
        logger.info(
            "codex reply: chars=%d tool_calls=%s head=%r",
            len(content),
            [tc["name"] for tc in tool_calls] if tool_calls else None,
            content[:400] if _looks_like_tool_call(content) else content[:120],
        )
        return ChatResponse(
            content=content,
            thinking=thinking,
            tool_calls=tool_calls,
            raw={"events": stdout},
            model=self._profile.model,
            done_reason="stop",
            prompt_tokens=int(usage.get("input_tokens", 0) or 0),
            completion_tokens=int(usage.get("output_tokens", 0) or 0),
        )


# -- where the CLI runs ------------------------------------------------------


def _target_role() -> str | None:
    """Role that owns the CLI, or ``None`` to run it in this process."""
    from ..tools.routing import dispatch_mode, get_role_for_tool, my_role  # noqa: PLC0415

    if dispatch_mode() == "in_process":
        return None
    role = get_role_for_tool("codex_exec")
    return None if role == my_role() else role


def _binary() -> str:
    return os.environ.get(CODEX_BIN_ENV) or shutil.which("codex") or "codex"


def _argv(binary: str, request: dict[str, Any], workdir: Path, image_paths: list[Path]) -> list[str]:
    """Build the CLI argv from validated request fields only (worker side)."""
    model = str(request.get("model") or "")
    if not _MODEL_RE.match(model):
        raise CodexError(f"invalid codex model name: {model!r}")
    argv = [
        binary,
        "exec",
        "--skip-git-repo-check",
        "--ephemeral",
        "--ignore-user-config",
        "--json",
        "-s",
        "read-only",
        "-C",
        str(workdir),
        "-m",
        model,
        # Codex's own shell is never wanted here (AgentForge has its own tools).
        # Off, the model can't burn extra internal turns on `pwd` and friends.
        "--disable",
        "shell_tool",
        "--disable",
        "unified_exec",
    ]
    # Codex's own browser/computer control (cua_repl), apps, plugins, image tools and web search
    # are off too: AgentForge has its own tools, and these act on the host outside its guards.
    for feature in _DISABLED_FEATURES:
        argv += ["--disable", feature]
    argv += ["-c", 'web_search="disabled"']
    mapped = _EFFORT_MAP.get(str(request.get("effort") or ""))
    if mapped:
        argv += ["-c", f'model_reasoning_effort="{mapped}"']
    for path in image_paths:
        argv += ["-i", str(path)]
    argv.append("-")  # prompt from stdin: avoids argv size limits
    return argv


def _stage(request: dict[str, Any]) -> tuple[Path, list[Path]]:
    logger.info(
        "codex exec: model=%s prompt_chars=%d images=%d",
        request.get("model"),
        len(request.get("prompt") or ""),
        len(request.get("images") or []),
    )
    workdir = Path(tempfile.mkdtemp(prefix="agentforge-codex-"))
    paths: list[Path] = []
    for b64 in request.get("images") or []:
        path = workdir / f"image-{len(paths)}.img"
        path.write_bytes(base64.b64decode(b64))
        paths.append(path)
    return workdir, paths


def run_codex_request(request: dict[str, Any]) -> dict[str, Any]:
    """Run ``codex exec`` for *request* on THIS host. Returns stdout/stderr/returncode."""
    timeout = int(request.get("timeout") or 600)
    workdir, images = _stage(request)
    try:
        proc = subprocess.run(  # noqa: S603
            _argv(_binary(), request, workdir, images),
            input=request["prompt"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise CodexError(f"codex exec timed out after {timeout}s") from exc
    except FileNotFoundError as exc:
        raise CodexError(f"codex binary not found on this host ({_binary()}); set {CODEX_BIN_ENV}") from exc
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return {"stdout": proc.stdout, "stderr": proc.stderr, "returncode": proc.returncode}


async def arun_codex_request(request: dict[str, Any]) -> dict[str, Any]:
    """Async twin of :func:`run_codex_request`."""
    timeout = int(request.get("timeout") or 600)
    workdir, images = _stage(request)
    try:
        proc = await asyncio.create_subprocess_exec(
            *_argv(_binary(), request, workdir, images),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(request["prompt"].encode()), timeout=timeout)
        except asyncio.TimeoutError as exc:
            proc.kill()
            await proc.wait()
            raise CodexError(f"codex exec timed out after {timeout}s") from exc
        except asyncio.CancelledError:
            proc.kill()
            raise
    except FileNotFoundError as exc:
        raise CodexError(f"codex binary not found on this host ({_binary()}); set {CODEX_BIN_ENV}") from exc
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return {
        "stdout": out.decode(errors="replace"),
        "stderr": err.decode(errors="replace"),
        "returncode": proc.returncode or 0,
    }


# -- request / response shaping ----------------------------------------------


def _collect_images(messages: list[dict[str, Any]]) -> list[bytes]:
    out: list[bytes] = []
    for msg in messages:
        for img in msg.get("images") or []:
            data = img if isinstance(img, bytes) else _decode_image(img)
            if data is not None:
                out.append(data)
            else:
                logger.warning("codex: image reference dropped (%s)", _describe_image_ref(img))
    return out


def _describe_image_ref(value: Any) -> str:
    """Short, non-sensitive description of an image reference for logs."""
    if isinstance(value, bytes):
        return f"{len(value)} raw bytes"
    if not isinstance(value, str):
        return f"unsupported type {type(value).__name__}"
    if len(value) < 300 and not value.isascii():
        return "non-ascii path"
    if len(value) < 300:
        path = Path(value)
        try:
            exists = path.is_file()
        except OSError:
            exists = False
        return f"path suffix={path.suffix.lower() or '(none)'!r} exists={exists} allowed={path.suffix.lower() in _IMAGE_SUFFIXES}"
    return f"string of {len(value)} chars that is not valid base64"


def _decode_image(value: Any) -> bytes | None:
    """Image from the Ollama-shaped message: base64 string or existing image-file path."""
    if not isinstance(value, str):
        return None
    path = Path(value)
    try:
        # Paths come from server-side attachments; only ever read image files.
        if path.suffix.lower() in _IMAGE_SUFFIXES and path.is_file():
            return path.read_bytes()
    except OSError:
        pass
    try:
        return base64.b64decode(value, validate=True)
    except ValueError:
        logger.warning("codex: dropping image that is neither base64 nor a file path")
        return None


def parse_events(stdout: str) -> tuple[list[str], dict[str, Any], str | None]:
    """Pull agent messages, usage and the first error out of ``--json`` JSONL."""
    texts: list[str] = []
    usage: dict[str, Any] = {}
    error: str | None = None
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        etype = event.get("type")
        if etype in ("item.started", "item.completed"):
            kind = (event.get("item") or {}).get("type")
            if kind not in _ALLOWED_ITEMS and error is None:
                # Prompt-only pinning can be talked out of; refuse the result.
                error = f"codex attempted a disallowed action ({kind}); response discarded"
        if etype == "item.completed":
            item = event.get("item") or {}
            if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                texts.append(item["text"])
        elif etype == "turn.completed":
            usage = event.get("usage") or {}
        elif etype in ("turn.failed", "error") and error is None:
            err = event.get("error")
            error = (err.get("message") if isinstance(err, dict) else None) or event.get("message") or str(event)
    return texts, usage, error


def build_prompt(messages: list[dict[str, Any]], tools: list[Callable] | None) -> str:
    """Flatten Ollama-shaped messages (and tool specs) into one prompt."""
    parts: list[str] = [_CHAT_PREAMBLE]
    if tools:
        specs = [OllamaBackend._func_to_tool_spec(fn)["function"] for fn in tools]
        parts.append(_TOOL_INSTRUCTIONS + "\n\nTools:\n" + json.dumps(specs, separators=(",", ":")))

    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content") or ""
        if role == "system":
            parts.append(f"[System]\n{content}")
        elif role == "assistant":
            rendered = content
            for call in msg.get("tool_calls") or []:
                fn = call.get("function", call) if isinstance(call, dict) else {}
                rendered += "\n" + json.dumps({"name": fn.get("name"), "arguments": fn.get("arguments", {})})
            parts.append(f"[Assistant]\n{rendered.strip()}")
        elif role == "tool":
            name = msg.get("tool_name") or msg.get("name") or "tool"
            parts.append(f"[Tool result: {name}]\n{content}")
        else:
            parts.append(f"[User]\n{content}")
    if tools:
        parts.append(_TOOL_REMINDER)
    parts.append("[Assistant]")
    return "\n\n".join(parts)
