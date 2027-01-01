"""The checks that run in a copy of Tinker Lab, with shell scripts standing in for the tools."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentforge.tools import lab_checks

# Each fake reports one finding per line that holds its marker.
TSC = """#!/bin/sh
code=0
for n in $(grep -n LINEBAD src/a.ts 2>/dev/null | cut -d: -f1); do
  echo "src/a.ts($n,1): error TS1: bad type"; code=2
done
exit $code
"""
BIOME = """#!/bin/sh
if [ "$2" = "--write" ]; then
  shift 2
  for f in "$@"; do sed 's/UNFORMATTED/formatted/' "$f" > "$f.new" && mv "$f.new" "$f"; done
  exit 0
fi
if grep -q LINT src/a.ts 2>/dev/null; then
  echo "::warning title=lint/x,file=$PWD/src/a.ts,line=1,col=1::careless"
fi
"""
VITEST = """#!/bin/sh
for a in "$@"; do case "$a" in --outputFile=*) out=${a#*=};; esac; done
status=passed
grep -q FAILS src/a.ts 2>/dev/null && status=failed
cat > "$out" <<JSON
{"testResults": [{"name": "$PWD/tests/a.test.ts", "status": "$status", "message": "",
  "assertionResults": [{"status": "$status", "fullName": "adds up", "failureMessages": ["nope"]}]}]}
JSON
[ "$status" = passed ]
"""


@pytest.fixture
def fake_lab(tmp_path, monkeypatch):
    root = tmp_path / "lab"
    (root / "src").mkdir(parents=True)
    (root / "src/a.ts").write_text("fine\n")
    (root / ".env").write_text("SECRET=fake\n")
    bin_dir = root / "node_modules/.bin"
    bin_dir.mkdir(parents=True)
    for name, script in (("tsc", TSC), ("biome", BIOME), ("vitest", VITEST)):
        (bin_dir / name).write_text(script)
        (bin_dir / name).chmod(0o755)
    monkeypatch.setattr(lab_checks, "node_dir", lambda: "/usr/bin")
    return root


def check(root, files=None, tests=False):
    return lab_checks.run_checks(root, files or {}, tests=tests)


def test_only_new_findings_are_reported(fake_lab):
    (fake_lab / "src/a.ts").write_text("LINEBAD\n")
    findings, _ = check(fake_lab, {"src/a.ts": "LINEBAD\nLINEBAD\n"})
    assert len(findings) == 1 and findings[0].startswith("src/a.ts:")


def test_lint_warnings_count_and_paths_are_relative(fake_lab):
    findings, _ = check(fake_lab, {"src/a.ts": "LINT\n"})
    assert findings == ["src/a.ts:1 lint/x: careless"]


def test_formatted_content_comes_back_and_the_checkout_is_left_alone(fake_lab):
    _, files = check(fake_lab, {"src/a.ts": "UNFORMATTED\n", "tests/b.ts": "x\n"})
    assert files == {"src/a.ts": "formatted\n", "tests/b.ts": "x\n"}
    assert (fake_lab / "src/a.ts").read_text() == "fine\n" and not (fake_lab / "tests").exists()


def test_tests_run_only_when_asked(fake_lab):
    assert check(fake_lab, {"src/a.ts": "FAILS\n"})[0] == []
    assert check(fake_lab, {"src/a.ts": "FAILS\n"}, tests=True)[0] == ["tests/a.test.ts adds up: nope"]


@pytest.mark.parametrize("name", ["tsc", "biome", "vitest"])
def test_a_tool_that_crashes_is_an_error(fake_lab, name):
    (fake_lab / "node_modules/.bin" / name).write_text("#!/bin/sh\nexit 3\n")
    with pytest.raises(lab_checks.CheckError):
        check(fake_lab, tests=True)


def test_without_node_modules(tmp_path, monkeypatch):
    monkeypatch.setattr(lab_checks, "node_dir", lambda: "/usr/bin")
    with pytest.raises(lab_checks.CheckError, match="node_modules"):
        check(tmp_path)


def test_env_files_are_not_copied(fake_lab):
    (fake_lab / "node_modules/.bin/tsc").write_text(
        '#!/bin/sh\n[ -f .env ] && { echo "src/a.ts(1,1): error TS1: env copied"; exit 2; }\nexit 0\n'
    )
    (fake_lab / "node_modules/.bin/tsc").chmod(0o755)
    # Seen in both runs it would cancel out, so look at the raw run.
    assert lab_checks._copy_and_call(fake_lab, lambda work: (work / ".env").exists()) is False


def test_the_tools_do_not_get_the_worker_environment(fake_lab, monkeypatch):
    monkeypatch.setenv("FAKE_API_KEY", "not-a-real-key")
    (fake_lab / "node_modules/.bin/tsc").write_text(
        '#!/bin/sh\n[ -z "$FAKE_API_KEY" ] || exit 2\n[ "$HOME" != "' + str(Path.home()) + '" ] || exit 2\n'
    )
    (fake_lab / "node_modules/.bin/tsc").chmod(0o755)
    assert check(fake_lab)[0] == []
