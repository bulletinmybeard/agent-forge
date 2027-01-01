"""Mode prefix detection for chat and REST query paths.

Parses @-aliases at the start of a prompt (or anywhere for RAG aliases) and
returns the cleaned query plus the forced mode name.
"""

from __future__ import annotations

import re

from agentforge.mode_prefixes import RAG_SEARCH_ALIASES, RAG_SEARCH_MODE

STICKY_MODES = frozenset(
    (
        "web_search",
        "logs",
        "sql",
        "scheduler",
        "monitor",
        "research",
        "coding",
        "review",
        "plan",
        "build",
        "film",
    )
)


def classifier_last_mode(last_mode: str, overrides: dict | None) -> str:
    """Mode the classifier treats as the previous turn's.

    The WebUI's "Sticky @chat" sends ``overrides["sticky_chat"]``: each prompt is
    routed fresh from chat, with no follow-up stickiness to the last routed mode.
    Pops the flag so it does not reach the runner as an override.
    """
    if isinstance(overrides, dict) and overrides.pop("sticky_chat", False):
        return "chat"
    return last_mode


def client_wants_classification(overrides: dict | None) -> bool:
    """True when a pinned client (af) asked to have each prompt classified: ``overrides["route"] == "auto"``.

    Pops the flag so it does not reach the runner as an override.
    """
    return isinstance(overrides, dict) and overrides.pop("route", None) == "auto"


CHAT_ALIASES = {"@chat"}
AGENT_ALIASES = {"@agent"}
SEARCH_ALIASES = RAG_SEARCH_ALIASES
WEB_SEARCH_ALIASES = {"@search"}
LOGS_ALIASES = {"@logs"}
DISCOVER_ALIASES = {"@discover"}
SQL_ALIASES = {"@sql"}
PIPELINE_ALIASES = {"@pipeline"}
SCHEDULER_ALIASES = {"@scheduler"}
MONITOR_ALIASES = {"@monitor"}
REVIEW_ALIASES = {"@review"}
RESEARCH_ALIASES = {"@research"}
CODING_ALIASES = {"@coding", "@code"}
PLAN_ALIASES = {"@plan"}
BUILD_ALIASES = {"@build"}
FILM_ALIASES = {"@film", "@movie", "@movies"}
CONNECTOR_ALIASES = {"@conn", "@connector"}
# RAG aliases that can appear anywhere in the query (not just at the start)
ANYWHERE_ALIASES = RAG_SEARCH_ALIASES

_PREFIX_GROUPS: list[tuple[set[str], str]] = [
    (CHAT_ALIASES, "chat"),
    (SQL_ALIASES, "sql"),
    (AGENT_ALIASES, "agent"),
    (WEB_SEARCH_ALIASES, "web_search"),
    (LOGS_ALIASES, "logs"),
    (SEARCH_ALIASES, RAG_SEARCH_MODE),
    (DISCOVER_ALIASES, "discover"),
    (PIPELINE_ALIASES, "pipeline"),
    (REVIEW_ALIASES, "review"),
    (RESEARCH_ALIASES, "research"),
    (SCHEDULER_ALIASES, "scheduler"),
    (MONITOR_ALIASES, "monitor"),
    (CODING_ALIASES, "coding"),
    (PLAN_ALIASES, "plan"),
    (BUILD_ALIASES, "build"),
    (FILM_ALIASES, "film"),
]


_TEXT_TRANSFORM_RE = re.compile(
    r"\b(?:reformat|rewrite|rephrase|paraphrase|proofread|translate|format)\b"
    r"|\b(?:convert|turn)\b.{0,40}\binto\b",
    re.IGNORECASE,
)
_DISK_REQUEST_RE = re.compile(
    r"\b(?:read|open|edit|write|save|delete|remove|rename|move|copy|run|execute|inspect|cat|stat|grep)\b"
    r"|\b(?:on\s+disk|in\s+place)\b"
    r"|\b(?:the|this|that)\s+file\b",
    re.IGNORECASE,
)
_SUPPLIED_TEXT_RE = re.compile(
    r"\b(?:below|following|pasted|here)\b"
    r"|\b(?:this|the|these)\s+(?:list|text|paths?|lines?|paragraph)\b",
    re.IGNORECASE,
)
_PATH_TOKEN_RE = re.compile(r"(?:~/|/Users/|/home/|/opt/|/var/|/tmp/|/etc/)[^\s`\"')\]]+")


def _instruction_preamble(query: str) -> str:
    """Text before the pasted body. A blank line splits the two."""
    return re.split(r"\n\s*\n", query, maxsplit=1)[0]


def instruction_for_routing(query: str) -> str:
    """The request the router should classify.

    Text under a blank line is pasted data (a note, a list, a log). Mode
    regexes and ``classify_intent`` both use this, so words in the paste
    do not pick the mode.
    """
    preamble = _instruction_preamble(query or "").strip()
    return preamble or (query or "").strip()


def is_supplied_text_transform(query: str) -> bool:
    """True when the message already contains the text to rewrite.

    Disk verbs and the transform request are judged on the preamble only.
    The pasted body may say "run" or "cron job" without turning the prompt
    into a filesystem or scheduler task. A verb in the preamble that reads
    or changes a file stays with the normal classifier.
    """
    if not query:
        return False
    preamble = _instruction_preamble(query)
    if not _TEXT_TRANSFORM_RE.search(preamble):
        return False
    if _DISK_REQUEST_RE.search(preamble):
        return False
    if len(_PATH_TOKEN_RE.findall(query)) >= 2:
        return True
    return _SUPPLIED_TEXT_RE.search(query) is not None


# Naming or drafting from text already in the message. "Suggest git branch
# names from this title" is not a request to run `git branch`.
_INLINE_ASK_RE = re.compile(
    r"\b(?:suggest|propose|brainstorm|draft|write|generate)\b"
    r"|\bcome\s+up\s+with\b|\bgive\s+me\b|\bthink\s+of\b"
    r"|\bwhat(?:'s|\s+is|\s+would\s+be)\s+a\s+good\b",
    re.IGNORECASE,
)
# Wording the model can produce without tools. With one of these in the
# instruction, a source marker is not needed: "give me 3 branch names for
# AT-4989 ..." carries the ticket inline.
_INLINE_ARTIFACT_RE = re.compile(
    r"\bbranch\s+names?\b"
    r"|\bcommit\s+(?:messages?|subjects?|titles?)\b"
    r"|\b(?:pr|mr|pull\s+request|merge\s+request)\s+(?:titles?|descriptions?)\b"
    r"|\bchangelog\s+entr(?:y|ies)\b"
    r"|\b(?:names?|titles?|slugs?|taglines?|headlines?|subject\s+lines?)\s+(?:for|from)\b",
    re.IGNORECASE,
)
_INLINE_SOURCE_RE = re.compile(
    r"\bfrom\s+this\b|\b(?:below|following|pasted)\b|:\s*\S|[`\"]",
    re.IGNORECASE,
)
_WRITE_ASK_RE = re.compile(r"\bwrite\s+(?:me\s+)?(?:an?|some|\d+)\b", re.IGNORECASE)
# "Write a file" / "give me the files" / "generate the patch". Checked on the
# ask, before "write a" is stripped: that strip hides the only disk verb, and
# the ticket key hides the rest of the sentence.
_FILE_REQUEST_RE = re.compile(
    r"\b(?:write(?:\s+me)?|generate|give\s+me)\b"
    r"(?:\s+\w+){0,3}\s+"
    r"(?:the\s+|an?\s+)?"
    r"(?:files?|patch(?:es)?|scripts?|director(?:y|ies)|folders?)\b",
    re.IGNORECASE,
)
# Jira-style key. Case-sensitive so "utf-8" or "python-3" do not count.
_TICKET_KEY_RE = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")
_INLINE_EXECUTE_RE = re.compile(
    r"\b(?:create|checkout|check\s+out|push|switch|apply|delete|remove|run|execute)\b"
    r"|\bgit\s+(?:checkout|switch|commit|push|pull|add|reset|status|log|diff)\b",
    re.IGNORECASE,
)


# A command for the assistant after the supplied text: "... and create it",
# "Then push the branch." The object is a pronoun or the thing just named,
# so a title verb ("AT-1 Create contact page") does not match.
_TRAILING_EXECUTE_RE = re.compile(
    r"(?:\band\b|\bthen\b|[.;!]\s)\s*(?:also\s+|then\s+)?"
    r"(?:"
    r"(?:create|checkout|push|switch\s+to|apply|delete|remove|run|execute|commit|open)"
    r"\s+(?:it|them|that|this|one|the\s+(?:branch|commit|pr|mr|pull\s+request|merge\s+request|change|patch|diff|file))\b"
    r"|check\s+(?:it|them|that|this|one)\s+out\b"
    r")",
    re.IGNORECASE,
)


def _instruction_before_source(preamble: str) -> str | None:
    """Text before the inline source, or None when the message has no source.

    The ticket or paragraph after "from this" or a colon is data. Words in
    it ("edit", "link", "page") are not a request to touch a file.
    """
    starts = [m.start() for m in (_INLINE_SOURCE_RE.search(preamble), _TICKET_KEY_RE.search(preamble)) if m]
    if not starts:
        return None
    return preamble[: min(starts)]


def is_inline_generation(query: str) -> bool:
    """True when the user wants wording from text already in the message.

    A branch name, commit message, or title suggested from a ticket in the
    prompt does not need git or the filesystem. An execute verb in the
    instruction ("create the branch") stays with the classifier. Verbs inside
    the supplied title do not.

    Needs an ask verb plus either a source marker (colon, quote, "from this",
    a ticket key) or a named artifact ("branch names", "commit message").
    """
    if not query:
        return False
    preamble = _instruction_preamble(query)
    ask = _instruction_before_source(preamble)
    if ask is None:
        if not _INLINE_ARTIFACT_RE.search(preamble):
            return False
        ask = preamble
    if not _INLINE_ASK_RE.search(ask):
        return False
    if _FILE_REQUEST_RE.search(ask):
        return False
    # "Write a commit message" is the ask, not a file write.
    disk_check = _WRITE_ASK_RE.sub(" ", ask)
    if _DISK_REQUEST_RE.search(disk_check) or _INLINE_EXECUTE_RE.search(ask):
        return False
    if _TRAILING_EXECUTE_RE.search(preamble[len(ask) :]):
        return False
    return True


_HOW_TO_RE = re.compile(
    r"^\s*(?:"
    r"how\s+(?:do|can|should|would|could)\s+(?:i|you|we|one)\b"
    r"|how\s+to\b"
    r"|what(?:'s|\s+is|\s+are)\s+the\s+differences?\b"
    r"|explain\b"
    r"|why\s+(?:does|do|is|are|would|should)\b"
    r"|what\s+does\b.*\bmean\b"
    r"|when\s+should\b"
    r")",
    re.IGNORECASE,
)
# "How do I free space on this machine" asks about live state. Leave those
# to the keyword rules and the LLM.
_LIVE_STATE_RE = re.compile(
    r"\bon\s+(?:this|my|the)\s+(?:machine|server|host|box|mac|laptop|cluster)\b"
    r"|\b(?:right\s+now|currently|at\s+the\s+moment)\b"
    r"|\bfor\s+me\b",
    re.IGNORECASE,
)


def is_how_to_question(query: str) -> bool:
    """True for "how do I X" / "explain X" questions answerable from knowledge.

    "How do I delete a remote git branch?" names `git` and `delete`, which
    the agent keyword rule would count as a command. The user wants the
    answer, not the action. Paths and live-state phrases stay out.
    """
    if not query:
        return False
    instruction = instruction_for_routing(query)
    if not _HOW_TO_RE.search(instruction):
        return False
    if _PATH_TOKEN_RE.search(instruction) or _LIVE_STATE_RE.search(instruction):
        return False
    return True


_MD_LINK_REQUEST_RE = re.compile(r"markdown\s+links?", re.IGNORECASE)
_LIST_ITEM_RE = re.compile(r"^\s*[-*+]\s+(.*\S)\s*$")
_GROUPED_FILES_RE = re.compile(r"^(?P<directory>(?:~/|/).+?/)\s*\((?P<files>[^)]+)\)\s*$")
_SKIP_LABEL_PARTS = frozenset({".claude", ".local", "docs", "www", "projects", "Users"})


def markdown_path_links(query: str) -> str | None:
    """Turn a pasted path list into Markdown links, or None if that is not the ask.

    The label is the project directory (the segment after ``projects/``).
    A trailing ``(a.md, b.md)`` on one bullet becomes one link per file.
    Paths are copied as written, including a leading ``~/``.
    """
    if not is_supplied_text_transform(query) or not _MD_LINK_REQUEST_RE.search(query):
        return None
    lines: list[str] = []
    for raw in query.splitlines():
        item = _LIST_ITEM_RE.match(raw)
        if not item:
            continue
        body = item.group(1).strip()
        if len(body) >= 2 and body[0] == "`" and body[-1] == "`":
            body = body[1:-1].strip()
        grouped = _GROUPED_FILES_RE.match(body)
        if grouped:
            directory = grouped.group("directory")
            files = [part.strip().strip("`") for part in grouped.group("files").split(",")]
            paths = [directory + name for name in files if name]
            grouped_files = True
        elif body.startswith("~/") or body.startswith("/"):
            paths = [body]
            grouped_files = False
        else:
            continue
        for path in paths:
            lines.append(f"- [{_project_label(path, grouped=grouped_files)}]({path})")
    if len(lines) < 2:
        return None
    return "```markdown\n" + "\n".join(lines) + "\n```"


def _project_label(path: str, *, grouped: bool) -> str:
    parts = [part for part in path.split("/") if part]
    filename = ""
    if parts and "." in parts[-1]:
        filename = parts[-1].rsplit(".", 1)[0]
        parts = parts[:-1]
    project = ""
    if "projects" in parts:
        idx = parts.index("projects")
        if idx + 1 < len(parts):
            project = parts[idx + 1]
    if not project:
        for part in reversed(parts):
            if part not in _SKIP_LABEL_PARTS and not part.startswith("."):
                project = part
                break
    if grouped and filename:
        return f"{project}/{filename}" if project else filename
    return project or filename or path


def strip_mode_prefix(query: str) -> tuple[str, str | None]:
    """Detect mode aliases in the query and strip them.

    Start-of-query aliases (@agent, @search, @logs, etc.) are checked first.
    Anywhere aliases (@qdrant / @docs / @find) can appear at any position.

    Returns (cleaned_query, forced_mode).
    forced_mode is "chat", "agent", "search", "web_search", "logs", "discover",
    "review", or None.
    """
    stripped = query.lstrip()
    lower = stripped.lower()

    for aliases, mode in _PREFIX_GROUPS:
        for alias in aliases:
            if lower.startswith(alias):
                rest = stripped[len(alias) :].lstrip()
                return rest, mode

    for alias in sorted(ANYWHERE_ALIASES, key=len, reverse=True):
        if alias in lower:
            idx = lower.index(alias)
            rest = (stripped[:idx] + stripped[idx + len(alias) :]).strip()
            return rest, RAG_SEARCH_MODE

    return query, None


# Clients that skip classification and start in one mode. A different
# leading @ still wins (see pinned_client_mode).
# afemail: the mail app does not put @afemail on the question.
# cli: af. Bare prompts are @agent.
_CLIENT_SOURCE_MODES: dict[str, str] = {
    "afemail": "custom:afemail",
    "cli": "agent",
}

# Custom agents a client app is pinned to. The LLM router never offers them:
# their own client reaches them without classification.
CLIENT_PINNED_AGENT_IDS: frozenset[str] = frozenset(
    mode.split(":", 1)[1] for mode in _CLIENT_SOURCE_MODES.values() if mode.startswith("custom:")
)


def pinned_client_mode(
    source: str | None,
    forced_mode: str | None,
    custom_mode: str | None,
    query: str,
) -> str | None:
    """Mode a dedicated client always uses, or None to keep classification.

    An explicit built-in prefix (``@search``, ``@agent``, ...) or a different
    custom alias wins. A leading ``@`` that matched nothing stays unclassified
    so the unknown-prefix error card still fires.
    """
    pinned = _CLIENT_SOURCE_MODES.get((source or "").strip().lower())
    if not pinned:
        return None
    if forced_mode and forced_mode != pinned:
        return None
    if custom_mode and custom_mode != pinned:
        return None
    if query.lstrip().startswith("@") and not custom_mode and not forced_mode:
        return None
    return pinned
