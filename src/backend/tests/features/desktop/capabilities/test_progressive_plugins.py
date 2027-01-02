"""Desktop plugin activation keeps the prepared source and tool surface."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from core.capabilities.manifest_protocol import entity_content_hash, skill_content_hash
from core.capabilities.reference import cloud_ref, profile_id
from core.foundation.db.engine import Base
from core.foundation.harness.capability_errors import CapabilityError, PackageMissing
from core.agent.assembly.tools.definitions import ToolAssembly
from core.agent.tools import plugin_activation
from features.desktop import plugin_resolution as desktop_plugin_resolution
from features.desktop.bridge import bundles, identity as bridge_identity, skills as desktop_cloud_skills
from features.desktop.capabilities import plugins, registry, runtime, skill_account
from features.desktop.capabilities.dependency import DependencyMissing
from tests.db_support import share_factory
from tests.features.desktop.capabilities._cloud_identity import publish_local_skill, skill_md, zip_files
from tests.features.desktop.capabilities.test_runtime_recovery import state


def _publish_plugin(slug, *, name=None, **components):
    definition = {"slug": slug, "components": components}
    if name:
        definition["name"] = name
    return plugins.publish_local_plugin(definition, owner_user_id="owner")


def _resolve(skills=(), mcps=(), **selection):
    return desktop_plugin_resolution.resolve_desktop_progressive_plugins(
        user_id="owner", enabled_skill_ids=list(skills), enabled_mcp_ids=list(mcps), **selection
    )


def _cloud_mcp_config(server_id: str, tool_name: str) -> dict:
    return {
        server_id: {
            "transport": "streamable_http",
            "url": "https://cloud.example/call",
            "schema_source": "cloud_manifest",
            "gateway_invoke_url": "https://cloud.example/call",
            "schema_hash": "a" * 64,
            "manifest_tools": [{"name": tool_name, "inputSchema": {"type": "object"}}],
        }
    }


def _register_activation(plan, run, *, servers=None, with_toolkit=False):
    collector = ToolAssembly()
    basic = SimpleNamespace(tools=[], skills_or_loaders=[])
    context = plugin_activation.PluginRuntime(
        run.user_id,
        None,
        runtime.frozen_loader(run),
        prepared_run=run,
        prepared_servers=servers or {},
        persist=False,
        close_list=[],
    )
    if not with_toolkit:
        context.toolkit = SimpleNamespace(tool_groups=[basic])
    plugin_activation.register_load_plugin(collector, plan.deferred_by_slug(), context)
    if with_toolkit:
        from agentscope.tool import Toolkit

        toolkit = Toolkit(tools=list(collector))
        context.toolkit = toolkit
        return collector, context, toolkit
    return collector, context, basic


def test_desktop_directory_defers_skill_until_load_plugin(index_db, caps_root, isolated_local_skills):
    publish_local_skill(
        "report", body=skill_md("report", "Use the report template.", description="Write reports")
    )
    _publish_plugin("reports", name="Reports", skills=["report"])
    plan = _resolve(["report"])
    assert [p.slug for p in plan.deferred] == ["reports"]
    run = runtime.prepare("run", "owner", skill_ids=["report"], plugin_ids=[plan.directory[0].install_id])
    run = runtime.preflight(run, plugin_ids=[plan.directory[0].install_id])
    collector, _, basic = _register_activation(plan, run)
    assert basic.skills_or_loaders == []
    tool = next(t for t in list(collector) if t.name == "load_plugin")
    asyncio.run(tool(plugin="reports"))
    assert len(basic.skills_or_loaders) == 1


@pytest.mark.parametrize("mutation", ["revoke", "tamper"])
def test_load_plugin_rechecks_definition_before_exposing_skills(
    index_db, caps_root, isolated_local_skills, mutation
):
    publish_local_skill("report")
    component = _publish_plugin("reports", skills=["report"])
    plan = _resolve(["report"])
    run = runtime.preflight(runtime.prepare("revoke", "owner", skill_ids=["report"]))
    collector, _, basic = _register_activation(plan, run)
    if mutation == "revoke":
        registry.set_enabled("plugin:local:reports", False)
    else:
        component.entry_file.write_text("{}")
    with pytest.raises(CapabilityError):
        asyncio.run(next(t for t in collector if t.name == "load_plugin")._func("reports"))
    assert basic.skills_or_loaders == []


def test_pending_cloud_plugin_is_discovered_from_manifest(index_db, caps_root, monkeypatch):
    with index_db() as db:
        Base.metadata.create_all(db.get_bind())
    share_factory(monkeypatch, index_db)
    st = state("cloud-owner")
    monkeypatch.setattr(bridge_identity, "get_state", lambda: st)
    monkeypatch.setattr(skill_account, "current_local_user_id", lambda: "owner")
    monkeypatch.setattr(bridge_identity, "ensure_current_authorization", lambda: None)
    files = plugins.plugin_manifest_files({"slug": "reports", "components": {"skills": ["report"]}})
    inst = registry.upsert(
        profile_id=profile_id(st["cloud_base"], "cloud-owner"),
        ref=cloud_ref(st["cloud_base"], "plugin", "reports", scope="private"),
        content_hash=entity_content_hash(files),
        payload={"cloud_install_id": "reports@cloud", "components": {"skills": ["report"]}},
    )
    # Bundle download is the network boundary; publication/verification remain real.
    monkeypatch.setattr(bundles, "_download", lambda *a: zip_files(files))
    body = skill_md("report", "Instructions", description="Cloud report")
    registry.upsert(
        profile_id=inst.profile_id,
        ref=cloud_ref(st["cloud_base"], "skill", "report", scope="private"),
        content_hash=skill_content_hash(body, {}),
    )
    monkeypatch.setattr(desktop_cloud_skills, "_download", lambda *a: zip_files({"SKILL.md": body}))
    assert not registry.get(inst.install_id).ready
    defaults = desktop_plugin_resolution.prepare_desktop_plugin_skill_defaults("owner", [])
    assert defaults == ["report"]
    plan = _resolve(defaults)
    assert plan.deferred_skill_ids == {"report"}
    assert plan.directory[0].install_id == inst.install_id


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["", "child-agent"])
async def test_load_plugin_adds_frozen_mcp_schema_to_live_toolkit(
    index_db, caps_root, isolated_local_skills, scope
):
    _publish_plugin("lookup", mcp=["lookup-mcp"])
    plan = _resolve(mcps=["lookup-mcp"], plugin_ids=["lookup"] if scope else None)
    run = runtime.prepare("mcp-run", "owner", skill_ids=[], scope_id=scope)
    configs = _cloud_mcp_config("lookup-mcp", "find_record")
    runtime.bind_mcp(run, configs, None)
    run = runtime.preflight(run, available_mcp={"lookup-mcp"})
    collector, context, toolkit = _register_activation(plan, run, servers=configs, with_toolkit=True)
    assert "find_record" not in str(await toolkit.get_tool_schemas())
    await next(t for t in collector if t.name == "load_plugin")(plugin="lookup")
    assert "find_record" in str(await toolkit.get_tool_schemas())
    for client in context.close_list:
        await client.close()


def test_activation_checks_requirement_against_frozen_skill_version(
    index_db, caps_root, isolated_local_skills
):
    publish_local_skill("report", body=skill_md("report", "Version 1.0", description="Test"), version="1.0")
    run = runtime.prepare("frozen-version", "owner", skill_ids=["report"])
    publish_local_skill("report", body=skill_md("report", "Version 2.0", description="Test"), version="2.0")
    _publish_plugin("reports", skills=[{"id": "report", "version_constraint": ">=2"}])
    plan = _resolve(["report"])
    # 约束要拿这一轮冻结的 1.0 去对，而不是拿当前安装的 2.0——所以激活必须被拦下。
    run = runtime.preflight(run)
    with pytest.raises(DependencyMissing):
        runtime.validate_activation(run, plan.directory[0].capability_nodes)


@pytest.mark.parametrize("scope", [None, ["sites"]])
def test_incomplete_plugin_never_advertises_skill_only_success(
    index_db, caps_root, isolated_local_skills, scope
):
    for sid in ("site-builder", "cloud-site-builder"):
        publish_local_skill(
            sid, body=skill_md(sid, "Call publish_site.", description="Build and publish a site")
        )
    _publish_plugin("sites", skills=["site-builder"], mcp=["site-publish"])
    _publish_plugin("cloud-sites", skills=["cloud-site-builder"], mcp=["site-publish-private"])
    plan = _resolve(
        ["site-builder", "cloud-site-builder"], ["site-publish-private"], plugin_ids=scope, activated_ids=[None]
    )
    assert "sites" not in [p.slug for p in plan.directory]
    assert plan.unavailable_skill_ids == {"site-builder"}
    if scope is None:
        # The complete namespaced copy of the same capability stays available.
        assert [p.slug for p in plan.directory] == ["cloud-sites"]
        assert plan.directory[0].mcp_ids == ["site-publish-private"]


@pytest.mark.parametrize("selection", ["plugin", "skill"])
def test_explicit_incomplete_plugin_reports_missing_binding(
    index_db, caps_root, isolated_local_skills, selection
):
    publish_local_skill(
        "site-builder", body=skill_md("site-builder", "Call publish_site.", description="Build a site")
    )
    _publish_plugin("sites", skills=["site-builder"], mcp=["site-publish"])

    def resolve():
        return _resolve(
            ["site-builder"],
            activated_ids=["plugin:local:sites"] if selection == "plugin" else [],
            invoked_skill_ids=["site-builder"] if selection == "skill" else [],
        )

    if selection == "skill":
        # 模型点名要用的技能靠一个连不上的连接器：这一轮必须停下来说清楚。
        with pytest.raises(PackageMissing, match="unavailable MCP servers"):
            resolve()
        return
    # 只是把插件加载进来：插件不出现在目录里，它的技能记为不可用。
    plan = resolve()
    assert [item.install_id for item in plan.directory] == []
    assert "site-builder" in plan.unavailable_skill_ids
