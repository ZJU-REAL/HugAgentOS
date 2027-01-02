"""Harness 4.7 execution-manifest contracts."""

from __future__ import annotations

import json

import pytest
from core.foundation.harness.execution_manifest import (
    CanonicalDocument,
    EvidenceSource,
    PromptManifestBuilder,
    stable_hash,
)


def _tool_schema(*, enum_order=("fast", "safe")):
    return {
        "type": "function",
        "function": {
            "name": "inspect_workspace",
            "description": "Inspect the active workspace without changing it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": list(enum_order)},
                    "path": {"type": "string"},
                },
                "required": ["path"],
            },
        },
    }


def _manifest(*, context=None, schema=None, base="You are a careful assistant.", version="v7"):
    builder = PromptManifestBuilder(context=context or {})
    builder.add_prompt_section(
        "system/base",
        base,
        origin="prompt-pack:system",
        trust="platform",
        priority=10,
        cache_class="stable_prefix",
        budget=2048,
        version=version,
    )
    builder.add_prompt_section(
        "runtime/project",
        "secret project instruction after the stable prefix",
        origin="workspace:project-1",
        trust="workspace",
        priority=900,
        cache_class="workspace",
        budget=512,
        version="project-revision-2",
        reference="project:project-1",
        sensitive=True,
    )
    builder.add_tool_definition(
        schema or _tool_schema(),
        EvidenceSource(origin="builtin", trust="platform", priority=100, cache_class="stable"),
        permission_policy={"decision": "allow", "source": "jx_trusted"},
        recovery_policy={"strategy": "runtime_default"},
    )
    return builder.build(
        final_prompt=base + "\n\nsecret project instruction after the stable prefix"
    )


def test_manifest_hashes_full_content_but_persists_no_sensitive_plaintext():
    def build(last):
        return _manifest(
            context={
                "workspace_id": "ws-1",
                "project_id": "project-1",
                "project_instructions": "x" * 200 + last,
                "uploaded_files": [{"name": "private-a.txt", "file_id": "private-file"}],
                "project": {"secret": "omega"},
            }
        )

    manifest = build("A")
    assert manifest.context_hash != build("B").context_hash
    payload = manifest.to_dict()
    section = payload["prompt_manifest"]["sections"][1]
    expected = {
        "id": "runtime/project",
        "origin": "workspace:project-1",
        "trust": "workspace",
        "priority": 900,
        "cache_class": "workspace",
        "budget": 512,
        "version": "project-revision-2",
    }
    assert expected.items() <= section.items()
    assert section["token_estimate"] > 0 and len(section["content_hash"]) == 64
    encoded = json.dumps(payload, ensure_ascii=False)
    assert "ws-1" in encoded and "project-1" in encoded
    for private in ("secret project instruction", "omega", "x" * 200, "private-a.txt"):
        assert private not in encoded


def test_tool_manifest_hashes_name_description_schema_permission_and_recovery():
    baseline = _manifest()
    function = _tool_schema()["function"]
    function["parameters"] = dict(reversed(function["parameters"].items()))
    function = dict(reversed(function.items()))
    reordered = _manifest(schema={"function": function, "type": "function"})
    changed = _manifest(schema=_tool_schema(enum_order=("safe", "fast")))

    assert baseline.tool_manifest_hash == reordered.tool_manifest_hash
    assert baseline.aggregate_hash == reordered.aggregate_hash
    assert baseline.tool_manifest_hash != changed.tool_manifest_hash
    assert baseline.prompt_hash == changed.prompt_hash
    assert baseline.context_hash == changed.context_hash


def test_final_context_manifest_is_immutable_sanitized_and_part_of_aggregate_hash():
    base = _manifest(context={"workspace_id": "ws-1"})
    context_manifest = {
        "schema_version": "harness.context.v1",
        "included": [{"item_id": "user:1", "content_hash": "a" * 64, "origin": "user:chat"}],
        "excluded": [],
    }

    with pytest.raises(TypeError):
        base.context_refs["workspace_id"] = "tampered"
    request = base.with_context_manifest(CanonicalDocument.of_json_data(context_manifest))

    assert request.base_context_hash == base.context_hash
    assert request.context_manifest_hash == stable_hash(context_manifest)
    assert request.context_hash != base.context_hash
    assert request.aggregate_hash != base.aggregate_hash
    assert request.to_dict()["context_manifest"] == context_manifest
    with pytest.raises(TypeError):
        request.context_document.view["included"][0]["origin"] = "tampered"


def test_golden_manifest_snapshot():
    manifest = _manifest(context={"workspace_id": "ws-1", "project_id": "project-1"})
    assert manifest.schema_version == "harness.execution-manifest.v1"
    assert (
        manifest.aggregate_hash
        == "6673d5a0ed937252f0c7d836e7243e0ee4969df2a0ce418171f8db0cb8c1cf56"
    )
