"""Runtime Binder and asset bundles: a bound bundle never drifts, and binding never fails a turn."""

import pytest

from core.evolution import contract as C
from core.evolution.constants import (
    ASSET_MEMORY,
    ASSET_MODEL,
    ASSET_PROMPT,
    ASSET_SKILL,
)
from core.evolution.cycle import runtime_binding as rb
from core.harness.execution_manifest import CanonicalDocument, PromptManifestBuilder


@pytest.fixture(autouse=True)
def resolvers(monkeypatch):
    """Asset resolvers return nothing unless a test replaces one: ``resolvers(_skill_refs=...)``."""

    def replace(**functions):
        for name, function in functions.items():
            monkeypatch.setattr(rb, name, function)

    replace(
        _prompt_refs=lambda *a, **kw: [],
        _ontology_refs=lambda *a, **kw: [],
        _skill_refs=lambda *a, **kw: [],
    )
    rb.reset_for_tests()
    yield replace
    rb.reset_for_tests()


def _boom(*_args, **_kwargs):
    raise RuntimeError("boom")


def _ref(asset_id, version="v1"):
    return C.AssetRef(kind=ASSET_SKILL, asset_id=asset_id, version=version)


def _manifest(prompt, context, **section):
    builder = PromptManifestBuilder(context=context)
    builder.add_prompt_section(
        "system/base",
        prompt,
        priority=10,
        cache_class="stable_prefix",
        **{
            "origin": "prompt-version:system-v1",
            "trust": "admin",
            "version": "system-v1",
            **section,
        },
    )
    return builder.build(final_prompt=prompt)


# Bundle identity


def test_bundle_id_depends_on_versions_not_on_loader_order():
    bundle = C.build_bundle([_ref("s1"), _ref("s2")])
    assert C.build_bundle([_ref("s2"), _ref("s1")]).bundle_id == bundle.bundle_id
    assert C.build_bundle([_ref("s1"), _ref("s2", "v2")]).bundle_id != bundle.bundle_id
    # Duplicates collapse and refs without an asset id are dropped.
    assert C.build_bundle([_ref("s1"), _ref("s1"), _ref("")]).refs == (_ref("s1"),)


def test_a_bundle_cannot_be_mutated_through_any_alias():
    source = {"aggregate_hash": "manifest-v1", "context_refs": {"workspace_id": "ws-1"}}
    ref = C.AssetRef(kind=ASSET_SKILL, asset_id="s1", detail={"policy": {"allowed": ["read"]}})
    bundle = C.build_bundle([ref], execution_manifest=source)
    original_id = bundle.bundle_id

    source["context_refs"]["workspace_id"] = "mutated-input"
    bundle.to_dict()["execution_manifest"]["context_refs"]["workspace_id"] = "mutated-output"
    with pytest.raises(TypeError):
        bundle.execution_manifest["aggregate_hash"] = "tampered"
    with pytest.raises(TypeError):
        bundle.execution_manifest["context_refs"]["workspace_id"] = "tampered"
    with pytest.raises(TypeError):
        bundle.refs[0].detail["policy"]["allowed"][0] = "write"

    assert bundle.execution_manifest["context_refs"]["workspace_id"] == "ws-1"
    assert bundle.bundle_id == original_id
    assert C.compute_bundle_id(list(bundle.refs), bundle.execution_manifest) == original_id


def test_memory_policy_ref_names_each_layer():
    """Attribution must distinguish "L3 offered nothing" from "L3 was off"."""
    layers = rb._memory_refs(True, "ws-1")[0].detail["layers"]
    assert set(layers) == {"profile", "fact", "graph"}
    assert "enabled" in layers["graph"] and "dedup_min_score" in layers["fact"]

    # With the user switch off, every layer reads disabled regardless of env.
    off = rb._memory_refs(False, "ws-1")[0].detail
    assert off["enabled"] is False and off["layers"]["graph"]["enabled"] is False


# Binding


@pytest.mark.parametrize(
    "failing",
    [
        ["_skill_refs"],
        ["_prompt_refs", "_ontology_refs", "_memory_refs", "_workflow_refs", "_skill_refs"],
    ],
    ids=["one", "all"],
)
def test_binding_survives_failing_resolvers_and_says_so(resolvers, failing):
    resolvers(**{name: _boom for name in failing})
    assert rb.bind_runtime_assets(run_id="run-1", skill_ids=["s1"]).partial is True


def test_bundle_for_run_keeps_workspace_policy_and_sanitized_execution_manifest():
    context = {
        "workspace_id": "workspace-7",
        "project_instructions": "do not persist this plaintext",
    }
    manifest = _manifest("private system prompt", context, sensitive=True)
    rb.bind_runtime_assets(run_id="run-7", workspace_id="workspace-7", execution_manifest=manifest)
    restored = rb.resolve_bundle_for_run("run-7")
    assert restored.first_of_kind(ASSET_MEMORY).asset_id == "policy:workspace-7"
    assert restored.execution_manifest["aggregate_hash"] == manifest.aggregate_hash
    assert "private system prompt" not in str(restored.to_dict())
    assert "do not persist this plaintext" not in str(restored.to_dict())


def test_manifest_required_marks_missing_or_failed_manifest_partial():
    class BrokenManifest:
        to_dict = _boom

    for run_id, manifest in (("run-missing", None), ("run-broken", BrokenManifest())):
        bundle = rb.bind_runtime_assets(
            run_id=run_id, execution_manifest=manifest, manifest_required=True
        )
        assert bundle.partial is True and bundle.execution_manifest == {}


def test_binder_uses_rendered_prompt_versions_not_a_new_active_pointer(resolvers):
    """A publish between rendering and binding must not be recorded as what ran."""
    resolvers(_prompt_refs=_boom)
    manifest = _manifest("rendered before concurrent publish", {"workspace_id": "ws-race"})
    bundle = rb.bind_runtime_assets(
        run_id="run-prompt-race", execution_manifest=manifest, manifest_required=True
    )
    assert bundle.partial is False
    (prompt,) = bundle.of_kind(ASSET_PROMPT)
    assert (prompt.asset_id, prompt.version) == ("system/base", "system-v1")
    assert prompt.detail["content_hash"] == manifest.prompt_sections[0].content_hash


def test_a_mid_run_publish_never_changes_the_bound_bundle(resolvers):
    live = {"version": "v1"}
    resolvers(_skill_refs=lambda *a, **kw: [_ref("s1", live["version"])])
    base_manifest = PromptManifestBuilder(context={}).build(final_prompt="system")
    bound = rb.bind_runtime_assets(
        run_id="run-4", skill_ids=["s1"], execution_manifest=base_manifest
    )
    live["version"] = "v2"
    assert rb.resolve_bundle_for_run("run-4").bundle_id == bound.bundle_id
    assert rb.get_bundle(bound.bundle_id) is not None

    # Rebinding a later request's manifest keeps the frozen refs and moves the run index.
    context = CanonicalDocument.of_json_data(
        {"schema_version": "harness.context.v1", "included": [], "excluded": []}
    )
    rebound = rb.rebind_execution_manifest(
        run_id="run-4",
        base_bundle=bound,
        execution_manifest=base_manifest.with_context_manifest(context),
    )
    assert rebound.first_of_kind(ASSET_SKILL).version == "v1"
    assert rebound.execution_manifest["context_manifest_hash"]
    assert rb.resolve_bundle_for_run("run-4").bundle_id == rebound.bundle_id


def test_model_ref_captured_so_runs_across_providers_are_comparable():
    bundle = rb.bind_runtime_assets(
        run_id="run-5", model_name="some-model", model_provider_id="prov-1"
    )
    assert bundle.first_of_kind(ASSET_MODEL).version == "some-model"
