"""Declared dependency closure fails closed without installing anything."""

from __future__ import annotations

from types import SimpleNamespace

from features.desktop.capabilities import agents, dependency, plugins, readiness, registry, runtime, skill_candidates
from tests.features.desktop.capabilities._cloud_identity import publish_local_skill
from tests.features.desktop.capabilities.runtime_recovery_support import durable_index  # noqa: F401


def plugin(name, components, **extra):
    plugins.publish_local_plugin(
        {"slug": name, "name": name, "components": components, **extra}, owner_user_id=None
    )
    return registry.get("plugin:local:" + name)


def check(inst, **context):
    inspector = dependency.Inspector(dependency.Context(**context))
    inspector.visit({"kind": inst.kind, "id": inst.key}, inst.profile_id)
    return inspector.report()


def test_required_optional_unknown_and_cycle(index_db, caps_root):
    first = plugin("first", {"plugins": ["second"]})
    plugin("second", {"plugins": ["first"]})
    report = check(first)
    assert not report["ready"] and report["errors"][0]["reason"] == "dependency_cycle"
    assert report["errors"][0]["dependency_chain"] == [
        "plugin:local:first", "plugin:local:second", "plugin:local:first",
    ]
    optional = plugin("optional", {"skills": [{"id": "missing", "required": False}]})
    report = check(optional)
    assert report["ready"] and len(report["warnings"]) == 1
    unknown = plugin("unknown", {"hooks": [{"id": "unimplemented", "required": True}]})
    report = check(unknown)
    assert not report["ready"] and report["errors"][0]["reason"] == "dependency_kind_unsupported"


def test_version_platform_and_unknown_legacy_plugin(index_db, caps_root):
    publish_local_skill("dep", body="dep", owner=None, version="1.0")
    parent = plugin(
        "parent", {"skills": [{"id": "dep", "version_constraint": ">=2"}]}, platforms=["windows"], execution_plane="cloud"
    )
    report = check(parent, platform_name="linux")
    assert {item["reason"] for item in report["errors"]} == {
        "platform_incompatible", "version_mismatch", "execution_plane_incompatible",
    }
    legacy = plugin("empty", {})
    assert check(legacy)["errors"][0]["reason"] == "legacy_components_unknown"


def test_agent_binding_preflight_uses_authorized_sets(index_db, caps_root):
    agents.publish_local_agent(
        {
            "agent_id": "writer", "name": "Writer",
            "mcp_server_ids": ["search"], "kb_ids": ["private-kb"], "model_provider_id": "private-model",
        }
    )
    inst = registry.get("agent:local:writer")
    report = check(inst, available_mcp={"search"}, available_kb=set(), available_models=set())
    assert not report["ready"]
    assert {e["dependency_chain"][-1] for e in report["errors"]} == {"kb:private-kb", "model:private-model"}
    report = check(
        inst, available_mcp={"search"}, available_kb={"private-kb"}, available_models={"private-model"}
    )
    assert report["ready"]
    assert report["nodes"][0]["platform_check"] == "not_declared"


def test_runtime_dependency_metadata_never_claims_unverified_packages(index_db, caps_root):
    body = "---\nname: dep\ndescription: test\ndependencies:\n  npm: [unknown-npm-package]\n---\nbody"
    publish_local_skill("dep", body=body, owner=None)
    inst = registry.get("skill:local:dep")
    report = check(inst, runtime_versions={})
    assert report["errors"][0]["reason"] == "runtime_dependency_unverified"
    assert check(inst, runtime_versions={"npm:unknown-npm-package": "1.0"})["ready"]


def test_private_component_cannot_become_ready_for_another_owner(index_db, caps_root):
    publish_local_skill("private", body="private")
    parent = plugin("parent", {"skills": ["private"]})
    assert not check(parent, user_id="other")["ready"]
    assert check(parent, user_id="owner")["ready"]




def test_plugin_closure_replay_keeps_original_definition_revision(
    durable_index, caps_root, isolated_local_skills
):
    for name in ("first", "second"):
        publish_local_skill(name, body=name, owner=None)
    original = plugin("pack", {"skills": ["first"]}, version="1")
    run = runtime.prepare("plugin-run", "u", skill_ids=["first"], plugin_ids=["pack"])
    runtime.preflight(run, plugin_ids=["pack"])
    plugin("pack", {"skills": ["second"]}, version="2")
    replay = runtime.preflight(runtime.get("plugin-run"), plugin_ids=["pack"])
    assert {node["install_id"] for node in replay.dependency_report["nodes"]} == {
        "plugin:local:pack", "skill:local:first",
    }
    pinned_plugin = next(
        node for node in replay.dependency_report["nodes"] if node["install_id"] == "plugin:local:pack"
    )
    assert pinned_plugin["revision"] == original.resolved_revision
    assert runtime.references("plugin", "local", "pack", original.resolved_revision) == ["plugin-run"]
    plugins.remove_local_plugin("pack")
    assert registry.get("plugin:local:pack").state == "removed"
    # 插件被卸载之后不能再当作可用：重建视图时，靠它成立的技能一并被摘掉。
    runtime.rebuild(replay)
    assert runtime.get("plugin-run").unavailable["first"] == "permission_denied"








def test_extra_requirements_list_and_extension_constraints_survive_projection(index_db, caps_root):
    agents.publish_local_agent(
        {
            "agent_id": "contract", "name": "Contract",
            "extra_config": {"capability_requirements": [{"kind": "mcp", "id": "search"}]},
            "platforms": ["windows"],
            "extensions": {"python_version": ">=4", "future_hook": {"required": False}},
        }
    )
    report = check(registry.get("agent:local:contract"), available_mcp=set(), platform_name="linux")
    assert {error["reason"] for error in report["errors"]} == {
        "platform_incompatible", "not_authorized_or_missing", "runtime_constraint_unverified",
    }
    assert [error["reason"] for error in report["warnings"]] == ["dependency_kind_unsupported"]




def test_catalog_skill_with_missing_connector_is_dropped_not_fatal(
    durable_index, caps_root, isolated_local_skills
):
    """One unusable menu item must not make the whole assistant unusable."""
    plain = "---\nname: plain\ndescription: Plain\n---\nbody"
    needy = "---\nname: needy\ndescription: Needy\nmcp_servers: absent_server\n---\nBODY_CANARY"
    for name, body in (("plain", plain), ("needy", needy)):
        publish_local_skill(name, body=body, owner=None)
    run = runtime.prepare("catalog-run", "u", skill_ids=["plain", "needy"])
    runtime.preflight(run, available_mcp=[])
    report = runtime.get("catalog-run").dependency_report
    # The report is persisted, so it must never carry skill text.
    assert report["ready"] and "BODY_CANARY" not in str(report)
    assert [row["skill_id"] for row in report["unavailable_skills"]] == ["needy"]
    assert {node["install_id"] for node in report["nodes"]} == {"skill:local:plain"}
    usable = runtime.prepare("connected-run", "u", skill_ids=["needy"])
    assert not runtime.preflight(usable, available_mcp=["absent_server"]).unavailable


def test_snapshot_missing_or_removed_skill_is_rejected(index_db, caps_root):
    component = publish_local_skill("gone", body="dep", owner=None)
    binding = {"gone": {"install_id": "skill:local:gone", "revision": component.revision}}
    registry.mark_removed("skill:local:gone")
    for snapshot in [{}, {r.install_id: r for r in registry.list_installations(include_removed=True)}]:
        inspector = dependency.Inspector(dependency.Context(bindings=binding, installations=snapshot))
        inspector.visit({"kind": "skill", "id": "gone"}, "local")
        assert not inspector.report()["ready"]


def test_parallel_root_checks_retain_all_path_constraints(index_db, caps_root, monkeypatch):
    first = plugin("cycle-a", {"plugins": ["cycle-b"]})
    plugin("cycle-b", {"plugins": ["cycle-a"]})
    roots = [({"kind": "plugin", "id": first.key, "required": i % 2 == 0}, "local") for i in range(8)]
    context = dependency.Context(
        installations={r.install_id: r for r in registry.list_installations(include_removed=True)}
    )
    serial = dependency.Inspector(context)
    for entry, profile in roots:
        serial.visit(entry, profile)
    monkeypatch.setattr(dependency, "os", SimpleNamespace(name="nt"))
    parallel = dependency.Inspector(context)
    parallel.visit_roots(roots)
    assert parallel.report() == serial.report()




def test_parallel_eligibility_and_catalog_match_serial(
    durable_index, caps_root, monkeypatch, isolated_local_skills
):
    for i in range(8):
        body = f"---\nname: item-{i}\n" + ("mcp_servers: absent-server\n" if i == 7 else "") + "---\nbody"
        publish_local_skill(f"item-{i}", body=body, owner=None)
    candidates = skill_candidates.candidates("u")
    serial = readiness.eligible_skill_candidates(candidates, "u")
    monkeypatch.setattr(readiness, "os", SimpleNamespace(name="nt"))
    assert readiness.eligible_skill_candidates(candidates, "u") == serial
    names = [f"item-{i}" for i in range(8)]
    run = runtime.prepare("catalog", "u", skill_ids=names)
    report = runtime.preflight(run, available_models=set()).dependency_report
    assert [row["skill_id"] for row in report["unavailable_skills"]] == ["item-7"]
