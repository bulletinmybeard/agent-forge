"""Logins and files: only what the user typed, and no password reset on their behalf."""

from __future__ import annotations

import base64
import json
import re
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

NO_RESET = (
    "Not done. This is a password reset, and a login was already tried. Never reset a password, whatever the login "
    "answered. Report that the login did not work, finish the run and let the user decide."
)
ASK_FOR_IT = (
    "Not done. This is a login, and the user did not give you this value. Never make up a user name or password, "
    "also not to test a wrong login. Use browser_secret for this field, for a user name as well. The user types it."
)
TWICE = (
    "Not done. This login was already refused twice. A third try can lock the account, so it is neither entered nor "
    "sent again, and the user is not asked again. Report that the login did not work and finish the run."
)

_GAP = r"[\W_]*"
_RESET = re.compile(
    rf"(forgot(ten)?|reset(ting)?|recover|lost|restore|request|new|change){_GAP}(your|my|the|a|new)?{_GAP}pass(word|code|wd)?\b"
    rf"|(forgot(ten)?|reset|recover|lost|restore){_GAP}(your|my|the)?{_GAP}(pwd|pw|login|credentials|account|access)\b"
    rf"|(pass(word|wd)?|pwd|pw|account|credentials?){_GAP}(forgot(ten)?|reset|recovery?|lost|help)"
    rf"|passwor[td]{_GAP}(vergessen|zur(ü|ue)cksetzen|anfordern|wiederherstellen|neu)"
    rf"|wachtwoord{_GAP}(vergeten|herstellen|resetten)|mot{_GAP}de{_GAP}passe{_GAP}oubli"
    rf"|(trouble|problems?|can.?t|cannot){_GAP}(sign|log)(g?ing)?{_GAP}in\b",
    re.I,
)
_RESET_PATH = re.compile(r"(^|/)(forgot(ten)?|recover(y)?|reset)([/.]|$)", re.I)
_NOT = re.compile(r"\b(not|never|no|don.?t|do not|without|avoid|nicht|nie|niemals|kein\w*|ohne)\b[^.!?\n]{0,60}$", re.I)
_ADDRESS = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+|\b(?:[a-z0-9-]+\.)+[a-z]{2,}(?:[:/]\S*)?", re.I)
_BEFORE = r"(?:user ?names?|users?|benutzer(?:name)?|log ?in|e-?mail|pass(?:word|wort)?|pw|credentials|account|as|als|with|mit)"
_PASSWORD_KEY = re.compile(r"pass|pwd|secret|\bpin\b", re.I)
_USER_KEY = re.compile(r"user|login|e-?mail|account", re.I)


def is_reset(text: str) -> bool:
    return bool(_RESET.search(unquote(str(text))))


def is_reset_address(url: str) -> bool:
    """Such an address does not always name the password."""
    path = urlsplit(str(url)).path
    return is_reset(path) or bool(_RESET_PATH.search(path))


def asked_for_reset(message: str) -> bool:
    """Whether the user wants the reset itself tested. "Never reset the password" is no such wish."""
    return any(not _NOT.search(message[: match.start()]) for match in _RESET.finditer(message))


def typed_by_user(value: str, texts: list[str]) -> bool:
    """Whether the user gave this as a login. "test" in "test the login" is not one."""
    if not value:
        return True
    text = "\n".join(texts)
    exact = re.escape(value)
    whole = rf"(?<![\w@.-]){exact}(?![\w@-])"
    if not re.fullmatch(r"[^\W\d_]+", value):
        # A demo login can stand in an address as well, but then not as the host.
        return bool(re.search(whole, text if "@" in value else _ADDRESS.sub(" ", text)))
    text = _ADDRESS.sub(" ", text)
    end = r"(?=\s*(?:$|[\n.,;:/|)!?]|(?:and|und|with|mit|on|auf|password|passwort)\b))"
    return any(
        re.search(pattern, text, flags)
        for pattern, flags in (
            (rf"([\"'`“„]){exact}[\"'`”“]", 0),
            (rf"\b(?i:{_BEFORE})\s*(?:[:=]|is\b|ist\b)?\s*{whole}{end}", 0),
            (rf"{whole}\s*[/:|]\s*\S", 0),
            (rf"\S\s*[/:|]\s*{whole}", 0),
        )
    )


def names_file(path: str, texts: list[str]) -> bool:
    """Whether the user wrote this path, whole and as it is."""
    if not path.startswith(("/", "~/")):
        return False
    whole = rf"(?<![^\s\"'`“„(<=:]){re.escape(path)}(?![^\s\"'`”“)>,;:.!?]|[.:][^\s])"
    return any(re.search(whole, text) for text in texts)


def _pairs(data: Any) -> list[tuple[str, str]]:
    if isinstance(data, dict):
        return [
            pair
            for key, value in data.items()
            for pair in (_pairs(value) if isinstance(value, dict | list) else [(str(key), str(value))])
        ]
    return [pair for item in data for pair in _pairs(item)] if isinstance(data, list) else []


def sent_logins(url: str, headers: dict | None = None, body: str = "") -> list[str]:
    """User names and passwords in a request. Without a password in it, nothing is a login."""
    at = urlsplit(url)
    found = [unquote(part) for part in (at.username, at.password) if part]
    for name, value in (headers or {}).items():
        kind, _, data = str(value).partition(" ")
        if str(name).lower() == "authorization" and kind.lower() == "basic":
            try:
                found += base64.b64decode(data + "==").decode().split(":", 1)
            except ValueError:
                found.append(data)
    pairs = parse_qsl(at.query)
    try:
        pairs += _pairs(json.loads(body)) if body else []
    except ValueError:
        pairs += parse_qsl(body)
    if any(_PASSWORD_KEY.search(key) for key, _ in pairs):
        found += [value for key, value in pairs if _PASSWORD_KEY.search(key) or _USER_KEY.search(key)]
    return [value for value in found if value]
