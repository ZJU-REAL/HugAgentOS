"""Saving a version merges with saves made since it was loaded; nobody is refused or lost."""
from __future__ import annotations

import pytest

from core.llm import prompt_storage, prompt_versions
from core.llm.prompt_merge import merge_text, merge_version
from tests.prompts.test_prompt_pool_rows import sessions  # noqa: F401


def test_line_edits_in_different_places_merge():
    base = "one\ntwo\nthree\nfour\n"
    mine = "ONE\ntwo\nthree\nfour\n"
    theirs = "one\ntwo\nthree\nFOUR\n"
    assert merge_text(base, mine, theirs) == ("ONE\ntwo\nthree\nFOUR\n", False)


def test_same_line_edits_take_the_later_save_and_report_it():
    base = "one\ntwo\nthree\n"
    text, conflicted = merge_text(base, "one\nMINE\nthree\n", "one\nTHEIRS\nthree\n")
    assert (text, conflicted) == ("one\nMINE\nthree\n", True)


def test_identical_edits_are_not_a_conflict():
    base = "a\nb\n"
    assert merge_text(base, "a\nB\n", "a\nB\n") == ("a\nB\n", False)


def test_insertions_at_different_points_both_survive():
    base = "a\nb\nc\n"
    text, conflicted = merge_text(base, "a\nNEW1\nb\nc\n", "a\nb\nc\nNEW2\n")
    assert (text, conflicted) == ("a\nNEW1\nb\nc\nNEW2\n", False)


def _p(pid, content, **extra):
    return {"part_id": pid, "content": content, **extra}


def test_parts_merge_by_id_including_adds_and_removes():
    base = {"name": "n", "description": "", "parts": [_p("a", "A"), _p("b", "B"), _p("c", "C")]}
    mine = {"name": "n", "description": "", "parts": [_p("a", "A2"), _p("b", "B"), _p("new", "N")]}
    theirs = {"name": "n2", "description": "", "parts": [_p("a", "A"), _p("b", "B2"), _p("c", "C")]}
    result = merge_version(base, mine, theirs)
    assert {p["part_id"]: p["content"] for p in result.parts} == {"a": "A2", "b": "B2", "new": "N"}
    assert result.name == "n2"
    assert result.conflicts == []


def test_removing_a_part_someone_edited_is_reported():
    base = {"parts": [_p("a", "A")]}
    result = merge_version(base, {"parts": []}, {"parts": [_p("a", "A edited")]})
    assert result.parts == []
    assert result.conflicts == [{"part_id": "a", "field": "removed"}]


def test_part_switches_merge_like_fields():
    base = {"parts": [_p("a", "A", is_enabled=True, sort_order=0)]}
    mine = {"parts": [_p("a", "A", is_enabled=False, sort_order=0)]}
    theirs = {"parts": [_p("a", "A", is_enabled=True, sort_order=5)]}
    (part,) = merge_version(base, mine, theirs).parts
    assert (part["is_enabled"], part["sort_order"]) == (False, 5)


def _seed(content_a="A", content_b="B"):
    prompt_storage.insert_version(
        {"kind": "system", "id": "draft", "name": "草稿", "parts": [_p("a", content_a), _p("b", content_b)]},
        updated_by="seed",
    )
    return prompt_versions.get_version("system", "draft")


def _save(loaded, parts, who, **meta):
    return prompt_versions.save_version(
        "system", "draft", parts=parts, base=loaded, base_revision=loaded["revision"],
        updated_by=who, **meta,
    )


def test_two_editors_of_different_parts_both_keep_their_edit(sessions):
    loaded = _seed()
    first = _save(loaded, [_p("a", "A by alice"), _p("b", "B")], "alice")
    assert first["merged"] is False
    second = _save(loaded, [_p("a", "A"), _p("b", "B by bob")], "bob")
    assert second["merged"] is True and second["merged_with"] == "alice"
    assert second["conflicts"] == [] and second["conflict_copy"] is None
    contents = {p["part_id"]: p["content"] for p in second["version"]["parts"]}
    assert contents == {"a": "A by alice", "b": "B by bob"}


def test_same_line_clash_keeps_the_other_text_as_a_copy(sessions):
    loaded = _seed(content_a="intro\nrule\noutro\n")
    _save(loaded, [_p("a", "intro\nALICE\noutro\n"), _p("b", "B")], "alice")
    report = _save(loaded, [_p("a", "intro\nBOB\noutro\n"), _p("b", "B")], "bob")
    assert report["conflicts"] == [{"part_id": "a", "field": "content"}]
    assert report["version"]["parts"][0]["content"] == "intro\nBOB\noutro\n"
    copy = prompt_versions.get_version("system", report["conflict_copy"])
    assert copy["parts"][0]["content"] == "intro\nALICE\noutro\n"
    assert copy["updated_by"] == "alice"
    assert "冲突副本" in copy["name"]


def test_saving_a_version_deleted_meanwhile_recreates_it(sessions):
    loaded = _seed()
    prompt_versions.delete_version("system", "draft")
    report = _save(loaded, [_p("a", "kept")], "bob")
    assert report["recreated"] is True
    assert report["version"]["parts"][0]["content"] == "kept"


def test_old_clients_without_base_still_save(sessions):
    _seed()
    report = prompt_versions.save_version("system", "draft", parts=[_p("a", "plain")])
    assert report["merged"] is False
    assert [p["content"] for p in report["version"]["parts"]] == ["plain"]
    with pytest.raises(KeyError):
        prompt_versions.save_version("system", "missing", parts=[])


def test_seeding_does_not_resurrect_a_deleted_builtin_part_or_bump_the_revision(sessions):
    prompt_versions.seed_from_filesystem()
    loaded = prompt_versions.get_version("system", "default")
    removed = loaded["parts"][0]["part_id"]
    saved = _save_default(loaded, loaded["parts"][1:])
    prompt_versions.seed_from_filesystem()
    after = prompt_versions.get_version("system", "default")
    assert after["revision"] == saved["version"]["revision"]
    assert removed not in {p["part_id"] for p in after["parts"]}


def test_converted_versions_get_missing_builtin_parts_once(sessions):
    prompt_storage.insert_version(
        {"kind": "system", "id": "default", "parts": [_p("system/00_role", "role")]}
    )
    first = prompt_versions.seed_from_filesystem()
    assert any(a.startswith("system/default:") for a in first["added"])
    prompt_versions.mutate_version_parts(
        "system", "default", lambda parts: [p for p in parts if p["part_id"] != "system/40_format"]
    )
    assert prompt_versions.seed_from_filesystem()["added"] == []
    assert "system/40_format" not in {
        p["part_id"] for p in prompt_versions.get_version("system", "default")["parts"]
    }


def _save_default(loaded, parts):
    return prompt_versions.save_version(
        "system", "default", parts=parts, base=loaded, base_revision=loaded["revision"]
    )
