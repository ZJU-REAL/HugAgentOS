"""Saving a version merges with saves made since it was loaded; nobody is refused or lost."""
from __future__ import annotations

import pytest

from core.agent.prompt_pool import storage as prompt_storage
from core.agent.prompt_pool import versions as prompt_versions
from core.agent.prompt_pool.merge import merge_text, merge_version
from tests.prompts.test_prompt_pool_rows import sessions  # noqa: F401


@pytest.mark.parametrize(
    "base, mine, theirs, merged, conflicted",
    [
        ("one\ntwo\nthree\n", "ONE\ntwo\nthree\n", "one\ntwo\nTHREE\n", "ONE\ntwo\nTHREE\n", False),
        ("one\ntwo\nthree\n", "one\nMINE\nthree\n", "one\nTHEIRS\nthree\n", "one\nMINE\nthree\n", True),
        ("a\nb\n", "a\nB\n", "a\nB\n", "a\nB\n", False),
        ("a\nb\nc\n", "a\nNEW1\nb\nc\n", "a\nb\nc\nNEW2\n", "a\nNEW1\nb\nc\nNEW2\n", False),
    ],
)
def test_text_merges_line_by_line(base, mine, theirs, merged, conflicted):
    assert merge_text(base, mine, theirs) == (merged, conflicted)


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
