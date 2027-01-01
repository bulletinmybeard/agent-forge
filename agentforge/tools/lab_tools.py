"""Copy component files between a Tinker Lab checkout and the drafts of a ``@design`` chat.

The tools run on the worker that has the checkout. File contents go to and from the
web process directly, so the model never retypes a file.
"""

import hashlib
import re
from pathlib import Path
from typing import TYPE_CHECKING

from agentforge.config import get_config
from agentforge.design.drafts import SHOWCASE
from agentforge.tools import lab_checks

from .design_tools import _call, _DesignToolError
from .registry import tool

if TYPE_CHECKING:
    from .registry import ToolRegistry

_FOLDERS = {"tsx": "src/core/components", "css": "src/core/css", "test": "tests/components"}
_SUFFIXES = {"tsx": "tsx", "css": "css", "test": "test.tsx"}
_NAME = re.compile(r"[a-z][a-z0-9-]{0,63}")
_CSS_IMPORT = re.compile(r"""^\s*import\s+(?:[^'"\n]*\bfrom\s+)?['"]([^'"\n]+\.css)['"]""", re.M)
_EXPORTED = re.compile(r"^\s*export\s+(?:function|const|class)\s+([A-Z]\w*)", re.M)


class _LabError(Exception):
    pass


def _setting() -> str:
    return str(get_config().get("design.tinker_lab_path", "") or "").strip()


def _is_component(name: str) -> bool:
    return name == SHOWCASE or (name != "index" and bool(_NAME.fullmatch(name)))


def _root() -> Path:
    setting = _setting()
    if not setting:
        raise _LabError("Error: design.tinker_lab_path is not set in framework-config.yaml.")
    root = Path(setting).expanduser().resolve()
    if not (root / _FOLDERS["tsx"]).is_dir():
        raise _LabError(f"Error: {root} has no {_FOLDERS['tsx']} folder.")
    return root


def _file(root: Path, name: str, kind: str) -> Path:
    if not _is_component(name):
        raise _LabError(f'Error: "{name}" is not a component file name.')
    folder = root / _FOLDERS[kind]
    path = folder / f"{name}.{_SUFFIXES[kind]}"
    # A link could point anywhere.
    if path.is_symlink() or path.resolve().parent != folder:
        raise _LabError(f"Error: {path.name} is not a plain file in {_FOLDERS[kind]}.")
    return path


def _read(path: Path) -> str | None:
    return path.read_bytes().decode() if path.is_file() else None


def _sha(content: str | None) -> str | None:
    return None if content is None else hashlib.sha256(content.encode()).hexdigest()


def _paths(root: Path, name: str) -> dict[str, Path]:
    """The files of a component. The showcase has no test of its own."""
    return {kind: _file(root, name, kind) for kind in _FOLDERS if not (name == SHOWCASE and kind == "test")}


def _missing_styles(root: Path, name: str, draft: dict) -> list[str]:
    """CSS imports that would break the build. The canvas ignores them, so only writing shows it."""
    folder = root / _FOLDERS["tsx"]
    own = root / _FOLDERS["css"] / f"{name}.css"
    missing = []
    for target in _CSS_IMPORT.findall(draft["tsx"]):
        path = (folder / target).resolve()
        if target.startswith(".") and not path.is_file() and not (draft["css"] and path == own):
            missing.append(target)
    return missing


def _not_shown(root: Path, draft: dict, before: str | None, showcase: str | None) -> list[str]:
    """New components that the /components page does not use."""
    if showcase is None:
        return []
    added = set(_EXPORTED.findall(draft["tsx"])) - set(_EXPORTED.findall(before or ""))
    # All capitals is a constant, not a component.
    return sorted(name for name in added if not name.isupper() and not re.search(rf"<{name}\b", showcase))


def _drafts() -> dict:
    response = _call("GET")
    return {} if response.status_code == 404 else response.json().get("components") or {}


def _save_draft(name: str, content: dict, sha: dict, summary: str, amend: bool = False) -> int:
    body = {"name": name, "sha": sha, "summary": summary, "base_version": None, "amend": amend}
    body.update({kind: content.get(kind) or "" for kind in _FOLDERS})
    response = _call("POST", "/component", json=body)
    if response.status_code == 404:
        raise _LabError("Error: the chat was not found.")
    return response.json()["version"]


@tool()
def lab_list() -> str:
    """List the component files of Tinker Lab, the names lab_import takes."""
    try:
        root = _root()
    except _LabError as exc:
        return str(exc)
    names = sorted(path.stem for path in (root / _FOLDERS["tsx"]).glob("*.tsx"))
    return "\n".join(name for name in names if _is_component(name)) or "No component files."


@tool()
def lab_read(name: str, part: str = "tsx") -> str:
    """Read a file of a Tinker Lab component without making a draft. Use it to see how a component works.

    name: File name without extension, from lab_list, for example controls.
    part: tsx, css or test.
    """
    if part not in _FOLDERS:
        return f"Error: part is one of {', '.join(_FOLDERS)}."
    try:
        content = _read(_file(_root(), name, part))
    except _LabError as exc:
        return str(exc)
    except (OSError, UnicodeDecodeError) as exc:
        return f"Error: {name} could not be read ({exc})."
    return f'Error: there is no component file "{name}" with that part.' if content is None else content


@tool()
def lab_import(name: str) -> str:
    """Copy a component file and its styles from Tinker Lab into a draft of this design. Replaces that draft.

    name: File name without extension, from lab_list, for example controls.
    """
    try:
        root = _root()
        content = {kind: _read(path) for kind, path in _paths(root, name).items()}
        if content["tsx"] is None:
            return f'Error: there is no component file "{name}". lab_list shows them.'
        sha = {kind: _sha(text) for kind, text in content.items()}
        version = _save_draft(name, content, sha, f"Imported {name}")
    except (_LabError, _DesignToolError) as exc:
        return str(exc)
    except (OSError, UnicodeDecodeError) as exc:
        return f"Error: {name} could not be read ({exc})."
    return f'Imported {name} as a draft, version {version}. Read it with design_get and file "{name}".'


def _plan(names: list) -> tuple[Path, list]:
    """The drafts to write with their files, after every guard that needs no tool run."""
    if isinstance(names, str):
        names = [names]
    root = _root()
    drafts = _drafts()
    planned = []
    names = [str(name) for name in names]
    showcase = drafts[SHOWCASE]["tsx"] if SHOWCASE in names and SHOWCASE in drafts else None
    if showcase is None:
        showcase = _read(_file(root, SHOWCASE, "tsx"))
    for name in names:
        if name not in drafts:
            raise _LabError(f'Error: there is no draft "{name}". Drafts: {", ".join(drafts) or "none"}.')
        draft = drafts[name]
        paths = _paths(root, name)
        before = {kind: _read(path) for kind, path in paths.items()}
        changed = [paths[kind].name for kind in paths if _sha(before[kind]) != draft["sha"].get(kind)]
        if changed:
            raise _LabError(
                f"Error: nothing written. {', '.join(changed)} in Tinker Lab differs from what the draft "
                f'"{name}" was made from. lab_import takes the file again and replaces the draft.'
            )
        if missing := _missing_styles(root, name, draft):
            raise _LabError(
                f'Error: nothing written. The draft "{name}" imports {", ".join(missing)}, which does not exist. '
                f"Styles belong in the draft's css and are imported as '../css/{name}.css', or not at all."
            )
        if name != SHOWCASE and (unshown := _not_shown(root, draft, before["tsx"], showcase)):
            raise _LabError(
                f"Error: nothing written. {', '.join(unshown)} has no item on the /components page. "
                f'lab_import "{SHOWCASE}", add one with design_edit, and apply "{SHOWCASE}" together with "{name}".'
            )
        planned.append((name, draft, paths, before))
    return root, planned


def _files(planned: list) -> dict[str, str]:
    """What writing would put where, relative to the checkout."""
    files = {}
    for name, draft, _paths_, before in planned:
        for kind in before:
            if draft.get(kind) or before[kind] is not None:
                files[f"{_FOLDERS[kind]}/{name}.{_SUFFIXES[kind]}"] = draft.get(kind, "")
    return files


def _checked(names: list, *, tests: bool) -> tuple[list, list[str]]:
    """Run the checks, and keep the formatted content in the drafts so that later edits match it."""
    root, planned = _plan(names)
    findings, formatted = lab_checks.run_checks(root, _files(planned), tests=tests)
    for name, draft, _paths_, before in planned:
        new = {
            kind: formatted.get(f"{_FOLDERS[kind]}/{name}.{_SUFFIXES[kind]}", draft.get(kind, "")) for kind in before
        }
        if any(new[kind] != draft.get(kind, "") for kind in before):
            draft.update(new)
            _save_draft(name, draft, draft["sha"], f"Formatted {name}", amend=True)
    return planned, findings


def _report(findings: list[str]) -> str:
    return "\n".join(["Error: nothing written.", *findings])


@tool()
def lab_check(names: list) -> str:
    """Format, lint and typecheck drafts in a copy of Tinker Lab. Writes nothing there. Use it before lab_apply.

    names: Draft names to check together, for example ["rating", "Sheet"].
    """
    try:
        _, findings = _checked(names, tests=False)
    except (_LabError, _DesignToolError) as exc:
        return str(exc)
    except lab_checks.CheckError as exc:
        return f"Error: {exc}"
    except (OSError, UnicodeDecodeError) as exc:
        return f"Error: could not check ({exc})."
    return _report(findings) if findings else "Clean."


@tool(
    confirm="Run the tests for {names}, including ones the model wrote, on this Mac, "
    "and write the files into Tinker Lab if everything is clean?",
    always_ask=True,
)
def lab_apply(names: list) -> str:
    """Check and test drafts, and write them into Tinker Lab when clean. Only when the user asks for it.

    names: Draft names to write, for example ["rating", "Sheet"].
    """
    try:
        planned, findings = _checked(names, tests=True)
        if findings:
            return _report(findings)
        notes = []
        for name, draft, paths, before in planned:
            sha = {}
            for kind, path in paths.items():
                # A component without styles gets no empty CSS file.
                content = draft.get(kind, "")
                content = content if content or before[kind] is not None else None
                if content is not None:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(content.encode())
                sha[kind] = _sha(content)
            _save_draft(name, draft, sha, f"Wrote {name} to Tinker Lab", amend=True)
            if before["tsx"] is None and name != SHOWCASE:
                exported = ", ".join(_EXPORTED.findall(draft["tsx"]))
                note = f"Add to {_FOLDERS['tsx']}/index.tsx: export {{ {exported} }} from './{name}'"
                imported = f"../css/{name}.css" in _CSS_IMPORT.findall(draft["tsx"])
                notes.append(note + (f" and import '../css/{name}.css'" if draft["css"] and not imported else ""))
    except (_LabError, _DesignToolError) as exc:
        return str(exc)
    except lab_checks.CheckError as exc:
        return f"Error: {exc}"
    except (OSError, UnicodeDecodeError) as exc:
        return f"Error: could not write ({exc})."
    return "\n".join([f"Written to Tinker Lab: {', '.join(name for name, *_ in planned)}.", *notes])


def register_lab_tools(registry: "ToolRegistry") -> int:
    tools = [lab_list, lab_read, lab_import, lab_check, lab_apply]
    for func in tools:
        registry.register(func, category="Design")
    return len(tools)
