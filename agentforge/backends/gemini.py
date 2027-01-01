"""Gemini backend — drives the Antigravity CLI (``agy``, Google account auth).

Same shape as the Codex backend: the API/containers never run ``agy``. The
backend builds a plain request dict (prompt, model, images) and sends it over
SAQ to the worker role that owns the CLI (``gemini_exec`` in
``tool_routing.yaml``, ``local`` by default). The worker rebuilds the argv and
runs ``agy`` in a throwaway working directory. ``in_process`` dispatch mode, or
a process that already has the role, runs it in-process.

``agy`` is an agent CLI with ~60 built-in tools (shell, file edits, browser,
web). Those are not wanted: AgentForge keeps its own agent loop and tools,
described in the prompt, and the model answers with the usual
``{"name": ..., "arguments": {...}}`` JSON. ``agy`` has no flag to turn its
tools off, so the lockdown is a ``PreToolUse`` hook plugin
(``backends/gemini_guard``) that denies every tool call while
``AGENTFORGE_GEMINI_GUARD`` is set. Without that plugin installed the backend
refuses to run (override: ``AGENTFORGE_GEMINI_ALLOW_UNGUARDED=1``, in which
case any tool step voids the response, after it already ran).

Effort is part of the model id (``gemini-4-hydrogen-low`` ... ``-xhigh``), so
the effort maps pick a profile; there is no reasoning-effort flag.
Known limits: no token streaming, sampling params are ignored.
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
import time
from collections.abc import AsyncGenerator, Callable, Generator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from chalkbox.logging.bridge import get_logger

from ..typing_utils import callable_name
from ._thinking import strip_inline_think
from .base import Backend
from .codex import (
    _collect_images,
    _is_empty_reply,
    _lenient_tool_calls,
    _looks_like_tool_call,
    build_prompt,
)
from .ollama import OllamaBackend

if TYPE_CHECKING:
    from ..client import ChatResponse

logger = get_logger(__name__)

GEMINI_BIN_ENV = "AGENTFORGE_AGY_BIN"
GUARD_ENV = "AGENTFORGE_GEMINI_GUARD"
WORKDIR_ENV = "AGENTFORGE_GEMINI_WORKDIR"
ALLOW_UNGUARDED_ENV = "AGENTFORGE_GEMINI_ALLOW_UNGUARDED"
GUARD_PLUGIN = "agentforge-guard"
GUARD_DIR = Path(__file__).parent / "gemini_guard"

_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,100}$")
_EMPTY_RETRIES = 2
_GUARD_CACHE_TTL = 60.0
_guard_cache: tuple[float, bool] | None = None


class GeminiError(RuntimeError):
    """``agy`` failed, was refused by the guard check, or reported an error."""


# -- backend ----------------------------------------------------------------


class GeminiBackend(Backend):
    """Backend that sends ``agy`` runs to the worker that has the CLI."""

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

        def run() -> dict[str, Any]:
            if role is None:
                return run_gemini_request(request)
            from web.server.queue.dispatch_compat import saq_gemini_exec  # noqa: PLC0415

            return saq_gemini_exec(request, role)

        resp = self._wrap(run())
        for attempt in range(_EMPTY_RETRIES if tools else 0):
            if not _is_empty_reply(resp):
                break
            logger.warning("gemini: empty reply with tools, retry %d/%d", attempt + 1, _EMPTY_RETRIES)
            resp = self._wrap(run())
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

        async def run() -> dict[str, Any]:
            if role is None:
                return await arun_gemini_request(request)
            from web.server.queue.dispatch_compat import asaq_gemini_exec  # noqa: PLC0415

            return await asaq_gemini_exec(request, role)

        resp = self._wrap(await run())
        for attempt in range(_EMPTY_RETRIES if tools else 0):
            if not _is_empty_reply(resp):
                break
            logger.warning("gemini: empty reply with tools, retry %d/%d", attempt + 1, _EMPTY_RETRIES)
            resp = self._wrap(await run())
        return resp

    # Single chunk: the CLI result is only available once the turn ends.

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
        prompt = build_prompt(messages, tools)
        media = []
        for data in _collect_images(messages):
            media.append({"mime_type": _sniff_mime(data), "data": base64.b64encode(data).decode()})
        logger.info(
            "gemini request: model=%s messages=%d prompt_chars=%d image_refs=%d images_sent=%d "
            "attached_blocks=%d tools=%d",
            self._profile.model,
            len(messages),
            len(prompt),
            sum(len(m.get("images") or []) for m in messages),
            len(media),
            prompt.count("--- Attached file:") + prompt.count("### Attached document:"),
            len(tools or []),
        )
        if tools and len(tools) <= 60:
            logger.info("gemini request tools: %s", ", ".join(callable_name(fn) for fn in tools))
        return {
            "prompt": prompt,
            "model": self._profile.model,
            "media": media,
            "timeout": int(self._profile.timeout),
        }

    def _wrap(self, result: dict[str, Any]) -> ChatResponse:
        from ..client import ChatResponse  # noqa: PLC0415  — avoid circular at import time

        text, usage, error, tool_steps = parse_events(result["stdout"])
        if error:
            raise GeminiError(error)
        if tool_steps:
            if not result.get("guarded"):
                raise GeminiError(f"gemini attempted a disallowed action ({tool_steps[0]}); response discarded")
            logger.warning("gemini: guard denied built-in tool call(s): %s", ", ".join(tool_steps))
        if text is None:
            tail = (result.get("stderr") or result["stdout"]).strip()[-500:]
            raise GeminiError(f"agy exited {result.get('returncode')} without a result: {tail}")

        content = text
        thinking: str | None = None
        if getattr(self._profile, "parse_thinking", False) and content:
            content, thinking = strip_inline_think(content)
        tool_calls = OllamaBackend._extract_tool_calls_from_text(content) if content else None
        if not tool_calls and content:
            tool_calls = _lenient_tool_calls(content)
        logger.info(
            "gemini reply: chars=%d tool_calls=%s head=%r",
            len(content),
            [tc["name"] for tc in tool_calls] if tool_calls else None,
            content[:400] if _looks_like_tool_call(content) else content[:120],
        )
        return ChatResponse(
            content=content,
            thinking=thinking,
            tool_calls=tool_calls,
            raw={"events": result["stdout"]},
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
    role = get_role_for_tool("gemini_exec")
    return None if role == my_role() else role


def _binary() -> str:
    return os.environ.get(GEMINI_BIN_ENV) or shutil.which("agy") or str(Path.home() / ".local/bin/agy")


def _argv(binary: str, request: dict[str, Any]) -> list[str]:
    """Build the CLI argv from validated request fields only (worker side)."""
    model = str(request.get("model") or "")
    if not _MODEL_RE.match(model):
        raise GeminiError(f"invalid gemini model name: {model!r}")
    return [
        binary,
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--model",
        model,
        "--disable-slash-commands",
        "--print=",  # prompt arrives as NDJSON on stdin: avoids argv size limits
    ]


def _stdin_payload(request: dict[str, Any], image_paths: list[Path] | None = None) -> str:
    """One NDJSON user turn. stream-json takes text only; images ride along as ``@path`` mentions."""
    content = request["prompt"]
    if image_paths:
        content += "\n\n[Attached images]\n" + "\n".join(f"@{path}" for path in image_paths)
    return json.dumps({"event": "user", "message": {"content": content}}) + "\n"


def _guard_listed(output: str) -> bool:
    """True if ``agy plugin list --json`` shows the guard plugin, enabled."""
    try:
        data = json.loads(output)
    except ValueError:
        return GUARD_PLUGIN in output and "disabled" not in output.lower()
    stack: list[Any] = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if node.get("name") == GUARD_PLUGIN:
                return node.get("enabled", True) is not False
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return False


def _guard_active(binary: str) -> bool:
    """Whether the guard plugin is installed; cached briefly (``agy`` startup is not free)."""
    global _guard_cache  # noqa: PLW0603
    now = time.monotonic()
    if _guard_cache and now - _guard_cache[0] < _GUARD_CACHE_TTL:
        return _guard_cache[1]
    try:
        proc = subprocess.run(  # noqa: S603
            [binary, "plugin", "list", "--json"], capture_output=True, text=True, timeout=30, check=False
        )
        active = _guard_listed(proc.stdout)
    except (OSError, subprocess.TimeoutExpired):
        active = False
    _guard_cache = (now, active)
    return active


def _require_guard(binary: str) -> bool:
    """Return whether the guard is active; raise unless running unguarded was explicitly allowed."""
    if _guard_active(binary):
        return True
    if os.environ.get(ALLOW_UNGUARDED_ENV) == "1":
        logger.warning("gemini: guard plugin missing, running UNGUARDED (%s=1)", ALLOW_UNGUARDED_ENV)
        return False
    raise GeminiError(
        f"agy guard plugin '{GUARD_PLUGIN}' is not installed on this host; agy's own shell/file/browser tools "
        f"would run unchecked. Install once: agy plugin install {GUARD_DIR}"
    )


def _env(workdir: Path) -> dict[str, str]:
    return {**os.environ, GUARD_ENV: "1", WORKDIR_ENV: str(workdir)}


_MIME_SUFFIX = {"image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}


def _stage(request: dict[str, Any]) -> tuple[Path, list[Path]]:
    """Throwaway working dir plus the request's images written into it (the guard allows reading only these)."""
    logger.info(
        "gemini exec: model=%s prompt_chars=%d images=%d",
        request.get("model"),
        len(request.get("prompt") or ""),
        len(request.get("media") or []),
    )
    workdir = Path(tempfile.mkdtemp(prefix="agentforge-gemini-")).resolve()
    paths: list[Path] = []
    for item in request.get("media") or []:
        suffix = _MIME_SUFFIX.get(str(item.get("mime_type")), ".png")
        path = workdir / f"image-{len(paths)}{suffix}"
        path.write_bytes(base64.b64decode(str(item.get("data") or "")))
        paths.append(path)
    return workdir, paths


def run_gemini_request(request: dict[str, Any]) -> dict[str, Any]:
    """Run ``agy`` for *request* on THIS host. Returns stdout/stderr/returncode/guarded."""
    timeout = int(request.get("timeout") or 600)
    binary = _binary()
    guarded = _require_guard(binary)
    argv = _argv(binary, request)
    workdir, images = _stage(request)
    try:
        proc = subprocess.run(  # noqa: S603
            argv,
            input=_stdin_payload(request, images),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            cwd=workdir,
            env=_env(workdir),
        )
    except subprocess.TimeoutExpired as exc:
        raise GeminiError(f"agy timed out after {timeout}s") from exc
    except FileNotFoundError as exc:
        raise GeminiError(f"agy binary not found on this host ({binary}); set {GEMINI_BIN_ENV}") from exc
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return {"stdout": proc.stdout, "stderr": proc.stderr, "returncode": proc.returncode, "guarded": guarded}


async def arun_gemini_request(request: dict[str, Any]) -> dict[str, Any]:
    """Async twin of :func:`run_gemini_request`."""
    timeout = int(request.get("timeout") or 600)
    binary = _binary()
    guarded = await asyncio.to_thread(_require_guard, binary)
    argv = _argv(binary, request)
    workdir, images = _stage(request)
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=workdir,
            env=_env(workdir),
        )
        try:
            out, err = await asyncio.wait_for(
                proc.communicate(_stdin_payload(request, images).encode()), timeout=timeout
            )
        except asyncio.TimeoutError as exc:
            proc.kill()
            await proc.wait()
            raise GeminiError(f"agy timed out after {timeout}s") from exc
        except asyncio.CancelledError:
            proc.kill()
            raise
    except FileNotFoundError as exc:
        raise GeminiError(f"agy binary not found on this host ({binary}); set {GEMINI_BIN_ENV}") from exc
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return {
        "stdout": out.decode(errors="replace"),
        "stderr": err.decode(errors="replace"),
        "returncode": proc.returncode or 0,
        "guarded": guarded,
    }


# -- response shaping ----------------------------------------------------------


def _sniff_mime(data: bytes) -> str:
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data.startswith(b"GIF8"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def parse_events(stdout: str) -> tuple[str | None, dict[str, Any], str | None, list[str]]:
    """Pull the final text, usage, first error and built-in tool steps out of ``stream-json``.

    The text is ``None`` when no ``result`` event arrived.
    """
    text: str | None = None
    usage: dict[str, Any] = {}
    error: str | None = None
    tool_steps: list[str] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = event.get("event")
        if kind == "step_update":
            step = event.get("step_update") or {}
            if step.get("step_type") == "tool" and step.get("state") == "ACTIVE":
                tool_steps.append(str(step.get("tool_name") or "tool"))
        elif kind == "result":
            result = event.get("result") or {}
            usage = result.get("usage") or {}
            if result.get("status") != "SUCCESS":
                error = str(result.get("error") or f"agy status {result.get('status')}")
            else:
                text = str(result.get("response") or "").rstrip("\n")
    return text, usage, error, tool_steps
