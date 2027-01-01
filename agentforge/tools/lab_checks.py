"""Run Tinker Lab's checks on drafts in a temporary copy, and report only what the drafts add.

The tests are code a model wrote and run with the user's permissions. The copy keeps the checkout clean, it
is not a sandbox.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from agentforge.config import get_config

_TIMEOUT_SECONDS = 300
_MAX_FINDINGS = 40
_MAX_MESSAGE_CHARS = 300
_SKIPPED = ("node_modules", ".git", "dist", ".env*")
# The tests are model-written code, so the worker's keys and URLs stay out of their environment.
_KEPT_ENV = ("LANG", "LC_ALL", "TMPDIR", "USER")
_BIOME = re.compile(r"^::(?:error|warning) title=([^,]*),file=([^,]*),line=(\d+)[^:]*(?::[^:]+)*?::(.*)$")
_TSC = re.compile(r"^(?:(.+?)\((\d+),\d+\): )?error (TS\d+: .*)$")


class CheckError(Exception):
    """A check that could not run. Never the same as a pass."""


class _Finding(NamedTuple):
    file: str
    line: str
    # Compared between the two runs, so it holds no line number.
    key: str
    message: str


def node_dir() -> str:
    """The folder of ``node``. A launchd worker does not have the shell's ``PATH``."""
    setting = str(get_config().get("design.node_bin", "") or "").strip()
    for folder in (setting, "/opt/homebrew/bin", "/usr/local/bin"):
        if folder and (Path(folder).expanduser() / "node").is_file():
            return str(Path(folder).expanduser())
    raise CheckError("node was not found. Set design.node_bin in framework-config.yaml.")


def _run(work: Path, tool: str, *args: str) -> subprocess.CompletedProcess:
    env = {name: os.environ[name] for name in _KEPT_ENV if name in os.environ}
    env |= {"PATH": os.pathsep.join((node_dir(), "/usr/bin", "/bin")), "HOME": str(work.parent), "CI": "1"}
    try:
        return subprocess.run(
            [str(work / "node_modules/.bin" / tool), *args],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise CheckError(f"{tool} took more than {_TIMEOUT_SECONDS} seconds.") from exc
    except OSError as exc:
        raise CheckError(f"{tool} could not start ({exc}).") from exc


def _failed(tool: str, result: subprocess.CompletedProcess) -> CheckError:
    output = (result.stderr or result.stdout).strip()[-1000:]
    return CheckError(f"{tool} failed with exit code {result.returncode}. {output}")


def _lint(work: Path) -> list[_Finding]:
    result = _run(work, "biome", "check", "--reporter=github", "--max-diagnostics=1000", ".")
    found = []
    for line in result.stdout.splitlines():
        if match := _BIOME.match(line):
            rule, file, number, message = match.groups()
            found.append(_Finding(file, number, f"{rule}: {message}", f"{rule}: {message}"))
    if result.returncode and not found:
        raise _failed("biome", result)
    return found


def _types(work: Path) -> list[_Finding]:
    result = _run(work, "tsc", "--noEmit", "--pretty", "false")
    found = []
    for line in result.stdout.splitlines():
        if match := _TSC.match(line):
            file, number, message = match.groups()
            found.append(_Finding(file or "tsconfig.json", number or "", message, message))
    if result.returncode and not found:
        raise _failed("tsc", result)
    return found


def _tests(work: Path) -> list[_Finding]:
    with tempfile.TemporaryDirectory(prefix="agentforge-vitest-") as folder:
        report = Path(folder) / "report.json"
        result = _run(work, "vitest", "run", "--reporter=json", f"--outputFile={report}")
        try:
            suites = json.loads(report.read_text())["testResults"]
        except (OSError, ValueError, KeyError) as exc:
            raise _failed("vitest", result) from exc
    found = []
    for suite in suites:
        failed = [test for test in suite.get("assertionResults", []) if test.get("status") == "failed"]
        for test in failed:
            message = (test.get("failureMessages") or [""])[0].strip().split("\n")[0]
            found.append(_Finding(suite["name"], "", test["fullName"], f"{test['fullName']}: {message}"))
        # A file that does not load has no test results of its own.
        if not failed and suite.get("status") == "failed":
            message = suite.get("message", "").strip().split("\n")[0]
            found.append(_Finding(suite["name"], "", message, message or "the test file failed"))
    return found


def _findings(work: Path, tests: bool) -> list[_Finding]:
    found = _lint(work) + _types(work) + (_tests(work) if tests else [])
    # Biome and vitest report absolute paths.
    roots = (f"{work.resolve()}{os.sep}", f"{work}{os.sep}")

    def relative(text: str) -> str:
        for root in roots:
            text = text.replace(root, "")
        return text

    return [_Finding(relative(f.file), f.line, relative(f.key), relative(f.message)) for f in found]


def _new(before: list[_Finding], after: list[_Finding]) -> list[str]:
    known = Counter((f.file, f.key) for f in before)
    new = []
    for finding in after:
        if known[finding.file, finding.key]:
            known[finding.file, finding.key] -= 1
            continue
        place = f"{finding.file}:{finding.line}" if finding.line else finding.file
        new.append(f"{place} {finding.message[:_MAX_MESSAGE_CHARS]}")
    if len(new) > _MAX_FINDINGS:
        new[_MAX_FINDINGS:] = [f"... and {len(new) - _MAX_FINDINGS} more"]
    return new


def _copy_and_call(root: Path, call: Callable[[Path], Any]) -> Any:
    """``call`` gets a copy of the working tree, which is removed afterwards."""
    modules = root / "node_modules"
    if not modules.is_dir():
        raise CheckError(f"{root} has no node_modules. Run npm install there.")
    with tempfile.TemporaryDirectory(prefix="agentforge-lab-") as folder:
        work = Path(folder).resolve() / "lab"
        try:
            shutil.copytree(root, work, symlinks=True, ignore=shutil.ignore_patterns(*_SKIPPED))
            # A clone costs no space on APFS. A link would let a test write into the real folder.
            clone = subprocess.run(["cp", "-cR", str(modules), str(work)], capture_output=True)
            if clone.returncode:
                shutil.copytree(modules, work / "node_modules", symlinks=True, dirs_exist_ok=True)
        except (OSError, shutil.Error) as exc:
            raise CheckError(f"Tinker Lab could not be copied ({exc}).") from exc
        return call(work)


def run_checks(root: Path, files: dict[str, str], *, tests: bool) -> tuple[list[str], dict[str, str]]:
    """Check ``files`` (path relative to ``root`` -> content) in a copy of ``root``.

    Returns what they add compared with the untouched copy, and their content after Biome formatted it.
    """

    def check(work: Path) -> tuple[list[str], dict[str, str]]:
        before = _findings(work, tests)
        for name, content in files.items():
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_bytes(content.encode())
        if files:
            # Its exit code says whether something is left, which the check below lists.
            _run(work, "biome", "check", "--write", *files)
        formatted = {name: (work / name).read_bytes().decode() for name in files}
        return _new(before, _findings(work, tests)), formatted

    return _copy_and_call(root, check)
