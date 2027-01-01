"""The tools that copy component files between Tinker Lab and a design chat."""

from __future__ import annotations

import pytest

from agentforge.tools import design_tools, lab_checks, lab_tools
from tests.test_design_api import world  # noqa: F401


@pytest.fixture
def lab(world, tmp_path, monkeypatch):  # noqa: F811
    client, db, _ = world
    root = tmp_path / "lab"
    (root / "src/core/components").mkdir(parents=True)
    (root / "src/core/css").mkdir(parents=True)
    (root / "src/core/components/rating.tsx").write_text("export function Rating() { return 1 }\n")
    (root / "src/core/css/rating.css").write_text(".r {}\n")
    monkeypatch.setattr(
        design_tools,
        "_request",
        lambda method, sid, path="", **kwargs: client.request(
            method, f"/internal/sessions/{sid}/design{path}", **kwargs
        ),
    )
    monkeypatch.setattr(design_tools, "get_request_session_id", lambda: "s1")
    monkeypatch.setattr(lab_tools, "_setting", lambda: str(root))
    monkeypatch.setattr(lab_checks, "run_checks", lambda root, files, *, tests: ([], files))
    return root, db


def add_page(db) -> None:
    page = db.get("s1")
    version, drafts = (page["version"], page["components"]) if page else (0, {})
    db.add_version("s1", title="t", html="<p></p>", summary="s", base_version=version, components=drafts)


def change(db, tsx: str, name: str = "rating") -> None:
    from web.server.design import service

    service.save_component("s1", name=name, tsx=tsx, css=".r {}\n", summary="s", base_version=None)


def test_import_reads_both_files(lab):
    _, db = lab
    assert "version 1" in lab_tools.lab_import("rating")
    draft = db.get("s1")["components"]["rating"]
    assert (draft["css"], "return 1" in draft["tsx"]) == (".r {}\n", True)
    assert "rating" in lab_tools.lab_list()


def test_apply_writes_and_can_apply_again(lab):
    root, db = lab
    lab_tools.lab_import("rating")
    for body in ("two", "three"):
        change(db, body)
        assert lab_tools.lab_apply(["rating"]).startswith("Written")
        assert (root / "src/core/components/rating.tsx").read_text() == body


def test_apply_of_a_new_component_says_what_to_export(lab):
    root, db = lab
    change(db, "export function Gauge() {}", name="gauge")
    out = lab_tools.lab_apply(["gauge"])
    assert "export { Gauge } from './gauge'" in out
    assert (root / "src/core/components/gauge.tsx").exists()


def test_apply_refuses_a_changed_file_and_writes_nothing(lab):
    root, db = lab
    lab_tools.lab_import("rating")
    change(db, "draft")
    change(db, "export function Gauge() {}", name="gauge")
    (root / "src/core/components/rating.tsx").write_text("edited by hand")
    out = lab_tools.lab_apply(["gauge", "rating"])
    assert out.startswith("Error:") and "rating.tsx" in out
    assert (root / "src/core/components/rating.tsx").read_text() == "edited by hand"
    assert not (root / "src/core/components/gauge.tsx").exists()


def test_apply_refuses_paths_outside_the_lab(lab, tmp_path):
    root, db = lab
    outside = tmp_path / "outside.tsx"
    outside.write_text("keep")
    (root / "src/core/components/link.tsx").symlink_to(outside)
    for name in ("../x", "index", "link"):
        assert lab_tools.lab_import(name).startswith("Error:")
    change(db, "draft", name="link")
    assert lab_tools.lab_apply(["link"]).startswith("Error:")
    assert outside.read_text() == "keep"


def test_without_the_setting(lab, monkeypatch):
    monkeypatch.setattr(lab_tools, "_setting", lambda: "")
    for out in (lab_tools.lab_list(), lab_tools.lab_import("rating"), lab_tools.lab_apply(["rating"])):
        assert "design.tinker_lab_path" in out


def test_apply_after_going_back_to_an_older_version(lab):
    from web.server.design import service

    root, db = lab
    lab_tools.lab_import("rating")
    add_page(db)
    change(db, "two")
    lab_tools.lab_apply(["rating"])
    service.revert("s1", version=2)
    assert lab_tools.lab_apply(["rating"]).startswith("Written")
    assert "return 1" in (root / "src/core/components/rating.tsx").read_text()


def test_apply_refuses_a_css_import(lab):
    root, db = lab
    change(db, "import './gauge.css'\nexport function Gauge() {}", name="gauge")
    out = lab_tools.lab_apply(["gauge"])
    assert out.startswith("Error:") and "gauge" in out and ".css" in out
    assert not (root / "src/core/components/gauge.tsx").exists()


def test_apply_accepts_css_imports_that_will_resolve(lab):
    root, db = lab
    change(db, "import '../css/rating.css'\nimport '../css/gauge.css'\nexport function Gauge() {}", name="gauge")
    assert lab_tools.lab_apply(["gauge"]).startswith("Written")


def showcase(root, text: str = "export function ComponentSheet() { return <Rating /> }\n"):
    (root / "src/core/components/Sheet.tsx").write_text(text)


def test_the_showcase_can_be_imported_and_written(lab):
    root, db = lab
    showcase(root)
    assert "Sheet" in lab_tools.lab_list()
    assert "Imported Sheet" in lab_tools.lab_import("Sheet")
    change(db, "changed", name="Sheet")
    assert lab_tools.lab_apply(["Sheet"]).startswith("Written")
    assert (root / "src/core/components/Sheet.tsx").read_text() == "changed"


def test_a_new_component_needs_a_showcase_item(lab):
    root, db = lab
    showcase(root)
    lab_tools.lab_import("Sheet")
    change(db, "export function Gauge() {}", name="gauge")
    out = lab_tools.lab_apply(["gauge"])
    assert out.startswith("Error:") and "Gauge" in out and "Sheet" in out
    assert not (root / "src/core/components/gauge.tsx").exists()
    change(db, "export function ComponentSheet() { return <Gauge /> }", name="Sheet")
    assert lab_tools.lab_apply(["gauge", "Sheet"]).startswith("Written")


def test_changing_an_existing_component_needs_no_new_item(lab):
    root, db = lab
    showcase(root, "nothing shown")
    lab_tools.lab_import("rating")
    change(db, "export function Rating() { return 2 }")
    assert lab_tools.lab_apply(["rating"]).startswith("Written")


def rating_test(root, text: str):
    (root / "tests/components").mkdir(parents=True, exist_ok=True)
    (root / "tests/components/rating.test.tsx").write_text(text)


def test_import_and_apply_carry_the_test_file(lab):
    root, db = lab
    rating_test(root, "old test")
    lab_tools.lab_import("rating")
    assert db.get("s1")["components"]["rating"]["test"] == "old test"
    change(db, "export function Rating() { return 2 }")
    lab_tools.lab_apply(["rating"])
    assert (root / "tests/components/rating.test.tsx").read_text() == "old test"


def test_apply_refuses_a_changed_test_file(lab):
    root, db = lab
    rating_test(root, "old test")
    lab_tools.lab_import("rating")
    rating_test(root, "edited by hand")
    assert "rating.test.tsx" in lab_tools.lab_apply(["rating"])


def test_a_draft_saved_without_a_test_part_still_applies(lab):
    root, db = lab
    lab_tools.lab_import("rating")
    page = db.get("s1")
    old = {"rating": {key: page["components"]["rating"][key] for key in ("tsx", "css")}}
    old["rating"]["sha"] = {k: v for k, v in page["components"]["rating"]["sha"].items() if k != "test"}
    db.add_version("s1", title="t", html="<p></p>", summary="s", base_version=page["version"], components=old)
    assert lab_tools.lab_apply(["rating"]).startswith("Written")
    assert not (root / "tests/components/rating.test.tsx").exists()


def test_the_test_part_is_kept_edited_and_shown(lab):
    from web.server.design import service

    _, db = lab
    add_page(db)
    service.save_component("s1", name="rating", tsx="a", css="", test="expect(1)", summary="s", base_version=None)
    change(db, "b")
    assert db.get("s1")["components"]["rating"]["test"] == "expect(1)"
    service.edit("s1", edits=[("expect(1)", "expect(2)", "rating")], summary="s", base_version=3)
    assert db.get("s1")["components"]["rating"]["test"] == "expect(2)"
    assert "--- rating.test.tsx\nexpect(2)" in design_tools.design_get(file="rating")


def results(monkeypatch, findings=(), formatted=None):
    seen = []

    def run_checks(root, files, *, tests):
        seen.append(tests)
        return list(findings), {name: formatted or content for name, content in files.items()}

    monkeypatch.setattr(lab_checks, "run_checks", run_checks)
    return seen


def test_apply_writes_nothing_when_a_check_finds_something(lab, monkeypatch):
    root, db = lab
    lab_tools.lab_import("rating")
    change(db, "export function Rating() { return 2 }")
    seen = results(monkeypatch, ["a:1 bad"])
    out = lab_tools.lab_apply(["rating"])
    assert out.startswith("Error: nothing written") and "a:1 bad" in out and seen == [True]
    assert "return 1" in (root / "src/core/components/rating.tsx").read_text()


def test_apply_writes_the_formatted_content(lab, monkeypatch):
    root, db = lab
    lab_tools.lab_import("rating")
    change(db, "ugly")
    results(monkeypatch, formatted="neat")
    lab_tools.lab_apply(["rating"])
    assert (root / "src/core/components/rating.tsx").read_text() == "neat"
    assert db.get("s1")["components"]["rating"]["tsx"] == "neat"


def test_check_runs_no_tests_and_writes_nothing(lab, monkeypatch):
    root, db = lab
    lab_tools.lab_import("rating")
    change(db, "ugly")
    seen = results(monkeypatch, formatted="neat")
    assert lab_tools.lab_check(["rating"]) == "Clean." and seen == [False]
    assert db.get("s1")["components"]["rating"]["tsx"] == "neat"
    assert "return 1" in (root / "src/core/components/rating.tsx").read_text()


def test_a_check_that_cannot_run_is_an_error(lab, monkeypatch):
    def broken(root, files, *, tests):
        raise lab_checks.CheckError("node was not found.")

    lab_tools.lab_import("rating")
    monkeypatch.setattr(lab_checks, "run_checks", broken)
    for out in (lab_tools.lab_check(["rating"]), lab_tools.lab_apply(["rating"])):
        assert out == "Error: node was not found."


def versions(db) -> list[int]:
    return [item["version"] for item in db.history("s1")]


def test_drafts_saved_before_the_first_page_share_one_version(lab):
    from web.server.design import service

    _, db = lab
    change(db, "one")
    change(db, "two")
    service.edit("s1", edits=[("two", "three", "rating")], summary="s", base_version=1)
    assert versions(db) == [1]
    assert db.get("s1")["components"]["rating"]["tsx"] == "three"


def test_formatting_and_writing_add_no_version(lab, monkeypatch):
    _, db = lab
    lab_tools.lab_import("rating")
    change(db, "ugly")
    before = versions(db)
    results(monkeypatch, formatted="neat")
    lab_tools.lab_check(["rating"])
    lab_tools.lab_apply(["rating"])
    assert versions(db) == before
    assert db.get("s1")["components"]["rating"]["tsx"] == "neat"


def test_read_returns_the_file_without_making_a_draft(lab):
    assert lab_tools.lab_read("rating") == (lab[0] / "src/core/components/rating.tsx").read_text()
    assert lab_tools.lab_read("rating", "css") == ".r {}\n"
    assert lab_tools._drafts() == {}


def test_read_of_a_missing_file_says_so(lab):
    assert "no component file" in lab_tools.lab_read("nothing")
