"""The component catalogue: what a ``@design`` page may use.

The web UI owns it (``src/design/catalogue.js``) and sends it with every
``@design`` prompt, so the model is only offered components that UI can render.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any

MAX_CATALOGUE_BYTES = 65_536
MAX_DEPTH = 6
PROP_TYPES = frozenset({"string", "number", "boolean", "enum", "array", "object"})

_NAME = re.compile(r"[A-Za-z][A-Za-z0-9]{0,63}")
_PROP = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")


def _parse_props(raw: object, path: str, depth: int) -> dict[str, dict]:
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: props must be an object")
    out = {}
    for key, spec in raw.items():
        if not isinstance(key, str) or not _PROP.fullmatch(key):
            raise ValueError(f"{path}: bad prop name")
        out[key] = _parse_spec(spec, f"{path}.{key}", depth)
    return out


def _parse_limits(raw: dict) -> dict[str, int]:
    return {key: raw[key] for key in ("min", "max") if type(raw.get(key)) is int}


def _parse_spec(raw: object, path: str, depth: int) -> dict[str, Any]:
    if depth > MAX_DEPTH:
        raise ValueError(f"{path}: nested too deep")
    if not isinstance(raw, dict) or raw.get("type") not in PROP_TYPES:
        raise ValueError(f"{path}: unknown prop type")
    kind = raw["type"]
    spec: dict[str, Any] = {"type": kind}
    if raw.get("required") is True:
        spec["required"] = True
    if kind == "enum":
        values = raw.get("values")
        if not isinstance(values, list) or not values or not all(isinstance(value, str) for value in values):
            raise ValueError(f"{path}: an enum needs text values")
        spec["values"] = list(values)
    elif kind == "string":
        spec.update(_parse_limits(raw))
    elif kind == "array":
        spec["items"] = _parse_spec(raw.get("items"), f"{path}[]", depth + 1)
        spec.update(_parse_limits(raw))
        if isinstance(raw.get("unique"), str):
            spec["unique"] = raw["unique"]
    elif kind == "object" and "props" in raw:
        spec["props"] = _parse_props(raw["props"], path, depth + 1)
    elif kind == "object" and "each" in raw:
        spec["each"] = _parse_spec(raw["each"], f"{path}.*", depth + 1)
    return spec


def parse_catalogue(raw: object) -> dict[str, dict]:
    """Return a checked copy of a catalogue, or raise ``ValueError``."""
    if not isinstance(raw, dict) or not raw:
        raise ValueError("the catalogue must be a non-empty object")
    try:
        size = len(json.dumps(raw, ensure_ascii=False).encode())
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("the catalogue is not plain JSON") from exc
    if size > MAX_CATALOGUE_BYTES:
        raise ValueError(f"the catalogue is over {MAX_CATALOGUE_BYTES} bytes")
    out = {}
    for name, entry in raw.items():
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise ValueError("bad component name")
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("use"), str)
            or not isinstance(entry.get("example"), dict)
        ):
            raise ValueError(f"{name}: needs use, props, and example")
        parsed = {
            "use": entry["use"],
            "props": _parse_props(entry.get("props"), name, 1),
            "example": entry["example"],
        }
        needs = entry.get("needs")
        if needs is not None:
            if not isinstance(needs, list) or not all(isinstance(key, str) for key in needs):
                raise ValueError(f"{name}: needs must be a list of prop names")
            parsed["needs"] = list(needs)
        if isinstance(entry.get("body"), str):
            parsed["body"] = entry["body"]
        out[name] = parsed
    return out


def _limits_text(spec: dict[str, Any], unit: str) -> str:
    low, high = spec.get("min"), spec.get("max")
    if high is None:
        return ", not empty" if low else ""
    return f", {low} to {high} {unit}" if low else f", at most {high} {unit}"


def _type_text(spec: dict[str, Any]) -> str:
    kind = spec["type"]
    if kind == "string":
        return "string" + _limits_text(spec, "characters")
    if kind == "enum":
        return " | ".join(spec["values"])
    if kind == "array":
        return f"list of {_type_text(spec['items'])}{_limits_text(spec, 'entries')}"
    if kind == "object" and "props" in spec:
        return "{" + _props_text(spec["props"]) + "}"
    if kind == "object" and "each" in spec:
        return f"object of {_type_text(spec['each'])}"
    return kind


def _props_text(props: dict[str, dict]) -> str:
    return ", ".join(
        f"{key} ({_type_text(spec)}{', required' if spec.get('required') else ''})" for key, spec in props.items()
    )


def _tag(name: str, entry: dict) -> str:
    props = html.escape(json.dumps(entry["example"], ensure_ascii=False, separators=(",", ":")), quote=False)
    props = props.replace("'", "&#39;")
    return f"<tinker-component name=\"{name}\" props='{props}'>{entry.get('body', '')}</tinker-component>"


def render_catalogue(catalogue: dict[str, dict]) -> str:
    """The catalogue as prompt text: usage, props, and a tag to copy for each component."""
    return "\n\n".join(
        f"### {name}\n{entry['use']}\nProps: {_props_text(entry['props'])}\n{_tag(name, entry)}"
        for name, entry in catalogue.items()
    )
