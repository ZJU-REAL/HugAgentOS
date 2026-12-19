"""Desktop plugin activation keeps the prepared source and tool surface."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from core.capabilities.manifest_protocol import entity_content_hash, skill_content_hash
from core.capabilities.reference import cloud_ref, profile_id
from core.db.engine import Base
from core.harness.capability_errors import CapabilityError, PackageMissing
from core.llm.factory.tools.definitions import ToolAssembly
from core.llm.tools import plugin_activation
from features.desktop import plugin_resolution as desktop_plugin_resolution
from features.desktop.bridge import bundles, identity as bridge_identity, skills as desktop_cloud_skills
from features.desktop.capabilities import plugins, registry, runtime, skill_account
from features.desktop.capabilities.dependency import DependencyMissing
from tests.db_support import share_factory
from tests.features.desktop.capabilities._cloud_identity import publish_local_skill, skill_md, zip_files
from tests.features.desktop.capabilities.test_runtime_recovery import state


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
    context = {
        "prepared_run": run,
        "prepared_servers": servers or {},
        "persist": False,
        "loader": runtime.frozen_loader(run),
        "close_list": [],
    }
    if not with_toolkit:
        context["toolkit"] = SimpleNamespace(tool_groups=[basic])
    plugin_activation.register_load_plugin(collector, plan.deferred_by_slug(), context)
    if with_toolkit:
        from agentscope.tool import Toolkit

        toolkit = Toolkit(tools=list(collector))
        context["toolkit"] = toolkit
        return collector, context, toolkit
    return collector, context, basic


def test_desktop_directory_defers_skill_until_load_plugin(index_db, caps_root, isolated_local_skills):
    publish_local_skill(
        "report", body=skill_md("report", "Use the report template.", description="Write reports")
    )
    plugins.publish_local_plugin(
        {"slug": "reports", "name": "Reports", "components": {"skills": ["report"]}},
        owner_user_id="owner",
    )
    plan = desktop_plugin_resolution.resolve_desktop_progressive_plugins(
        user_id="owner", enabled_skill_ids=["report"], enabled_mcp_ids=[], plugin_ids=None
    )
    assert [p.slug for p in plan.deferred] == ["reports"]
    run = runtime.prepare("run", "owner", skill_ids=["report"], plugin_ids=[plan.directory[0].install_id])
    run = runtime.preflight(run, plugin_ids=[plan.directory[0].install_id])
    collector, _, basic = _register_activation(plan, run)
    assert basic.skills_or_loaders == []
    tool = next(t for t in list(collector) if t.name == "load_plugin")
    asyncio.run(tool(plugin="reports"))
    assert len(basic.skills_or_loaders) == 1


@pytest.mark.parametrize("bound", [False, True])
def test_partial_plugin_and_explicit_skill_preserve_selected_surface(
    index_db, caps_root, isolated_local_skills, bound
):
    for name in ["report", "chart"]:
        publish_local_skill(name)
    plugins.publish_local_plugin(
        {"slug": "reports", "components": {"skills": ["report", "chart"]}}, owner_user_id="owner"
    )
    args = dict(
        user_id="owner",
        enabled_skill_ids=["report"],
        enabled_mcp_ids=[],
        plugin_ids=["reports"] if bound else None,
    )
    plan = desktop_plugin_resolution.resolve_desktop_progressive_plugins(**args)
    assert plan.deferred_skill_ids == {"report"}
    run = runtime.prepare("partial", "owner", skill_ids=["report"])
    frozen = runtime.preflight(run)
    assert frozen.dependency_report["ready"]
    explicit = desktop_plugin_resolution.resolve_desktop_progressive_plugins(
        **args, invoked_skill_ids=["report"]
    )
    assert explicit.deferred_skill_ids == set()


@pytest.mark.parametrize("mutation", ["revoke", "tamper"])
def test_load_plugin_rechecks_definition_before_exposing_skills(
    index_db, caps_root, isolated_local_skills, mutation
):
    publish_local_skill("report")
    component = plugins.publish_local_plugin(
        {"slug": "reports", "components": {"skills": ["report"]}}, owner_user_id="owner"
    )
    plan = desktop_plugin_resolution.resolve_desktop_progressive_plugins(
        user_id="owner", enabled_skill_ids=["report"], enabled_mcp_ids=[]
    )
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
    plan = desktop_plugin_resolution.resolve_desktop_progressive_plugins(
        user_id="owner", enabled_skill_ids=defaults, enabled_mcp_ids=[]
    )
    assert plan.deferred_skill_ids == {"report"}
    assert plan.directory[0].install_id == inst.install_id


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["", "child-agent"])
async def test_load_plugin_adds_frozen_mcp_schema_to_live_toolkit(
    index_db, caps_root, isolated_local_skills, scope
):
    plugins.publish_local_plugin(
        {"slug": "lookup", "components": {"mcp": ["lookup-mcp"]}}, owner_user_id="owner"
    )
    plan = desktop_plugin_resolution.resolve_desktop_progressive_plugins(
        user_id="owner",
        enabled_skill_ids=[],
        enabled_mcp_ids=["lookup-mcp"],
        plugin_ids=["lookup"] if scope else None,
    )
    run = runtime.prepare("mcp-run", "owner", skill_ids=[], scope_id=scope)
    configs = _cloud_mcp_config("lookup-mcp", "find_record")
    runtime.bind_mcp(run, configs, None)
    run = runtime.preflight(run, available_mcp={"lookup-mcp"})
    collector, context, toolkit = _register_activation(plan, run, servers=configs, with_toolkit=True)
    assert "find_record" not in str(await toolkit.get_tool_schemas())
    await next(t for t in collector if t.name == "load_plugin")(plugin="lookup")
    assert "find_record" in str(await toolkit.get_tool_schemas())
    for client in context["close_list"]:
        await client.close()


def test_plugin_selected_skill_version_constraint_is_not_bypassed(
    index_db, caps_root, isolated_local_skills
):
    publish_local_skill("report", description="Test", version="1.0")
    plugins.publish_local_plugin(
        {"slug": "reports", "components": {"skills": [{"id": "report", "version_constraint": ">=2"}]}},
        owner_user_id="owner",
    )
    # 版本约束对不上：这个插件这一轮直接不出现，不影响别的能力。
    plan = desktop_plugin_resolution.resolve_desktop_progressive_plugins(
        user_id="owner", enabled_skill_ids=["report"], enabled_mcp_ids=[]
    )
    assert [item.install_id for item in plan.directory] == []


def test_activation_checks_requirement_against_frozen_skill_version(
    index_db, caps_root, isolated_local_skills
):
    publish_local_skill("report", body=skill_md("report", "Version 1.0", description="Test"), version="1.0")
    run = runtime.prepare("frozen-version", "owner", skill_ids=["report"])
    publish_local_skill("report", body=skill_md("report", "Version 2.0", description="Test"), version="2.0")
    plugins.publish_local_plugin(
        {"slug": "reports", "components": {"skills": [{"id": "report", "version_constraint": ">=2"}]}},
        owner_user_id="owner",
    )
    plan = desktop_plugin_resolution.resolve_desktop_progressive_plugins(
        user_id="owner", enabled_skill_ids=["report"], enabled_mcp_ids=[]
    )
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
    plugins.publish_local_plugin(
        {"slug": "sites", "components": {"skills": ["site-builder"], "mcp": ["site-publish"]}},
        owner_user_id="owner",
    )
    plugins.publish_local_plugin(
        {
            "slug": "cloud-sites",
            "components": {"skills": ["cloud-site-builder"], "mcp": ["site-publish-private"]},
        },
        owner_user_id="owner",
    )
    plan = desktop_plugin_resolution.resolve_desktop_progressive_plugins(
        user_id="owner",
        enabled_skill_ids=["site-builder", "cloud-site-builder"],
        enabled_mcp_ids=["site-publish-private"],
        plugin_ids=scope,
        activated_ids=[None],
    )
    assert "sites" not in [p.slug for p in plan.directory]
    assert plan.unavailable_skill_ids == {"site-builder"}
    if scope is None:
        assert [p.slug for p in plan.directory] == ["cloud-sites"]
        assert plan.directory[0].mcp_ids == ["site-publish-private"]


@pytest.mark.parametrize("selection", ["plugin", "skill"])
def test_explicit_incomplete_plugin_reports_missing_binding(
    index_db, caps_root, isolated_local_skills, selection
):
    publish_local_skill(
        "site-builder", body=skill_md("site-builder", "Call publish_site.", description="Build a site")
    )
    plugins.publish_local_plugin(
        {"slug": "sites", "components": {"skills": ["site-builder"], "mcp": ["site-publish"]}},
        owner_user_id="owner",
    )

    def resolve():
        return desktop_plugin_resolution.resolve_desktop_progressive_plugins(
            user_id="owner",
            enabled_skill_ids=["site-builder"],
            enabled_mcp_ids=[],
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


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["", "scheduled-task", "child-agent"])
async def test_available_namespaced_plugin_publishes_tools_after_activation(
    index_db, caps_root, isolated_local_skills, scope
):
    for key, mcp in (("sites", "site-publish"), ("sites-private", "site-publish-private")):
        publish_local_skill(key, body=skill_md(key, "Call publish_site.", description="Build a site"))
        plugins.publish_local_plugin(
            {"slug": key, "components": {"skills": [key], "mcp": [mcp]}}, owner_user_id="owner"
        )
    plan = desktop_plugin_resolution.resolve_desktop_progressive_plugins(
        user_id="owner",
        enabled_skill_ids=["sites", "sites-private"],
        enabled_mcp_ids=["site-publish-private"],
    )
    assert [p.slug for p in plan.directory] == ["sites-private"]
    selected = [sid for sid in ["sites", "sites-private"] if sid not in plan.unavailable_skill_ids]
    run = runtime.prepare("site-run", "owner", skill_ids=selected, scope_id=scope)
    configs = _cloud_mcp_config("site-publish-private", "publish_site")
    runtime.bind_mcp(run, configs, None)
    run = runtime.preflight(run, available_mcp=set(configs))
    collector, context, toolkit = _register_activation(plan, run, servers=configs, with_toolkit=True)
    assert "publish_site" not in str(await toolkit.get_tool_schemas())
    await next(t for t in collector if t.name == "load_plugin")(plugin="sites-private")
    assert "publish_site" in str(await toolkit.get_tool_schemas())
    for client in context["close_list"]:
        await client.close()


def test_shared_skill_remains_callable_via_complete_plugin(index_db, caps_root, isolated_local_skills):
    publish_local_skill("shared", body=skill_md("shared", "Instructions.", description="Shared skill"))
    for slug, mcp in (("broken", "missing-mcp"), ("working", "available-mcp")):
        plugins.publish_local_plugin(
            {"slug": slug, "components": {"skills": ["shared"], "mcp": [mcp]}}, owner_user_id="owner"
        )
    plan = desktop_plugin_resolution.resolve_desktop_progressive_plugins(
        user_id="owner",
        enabled_skill_ids=["shared"],
        enabled_mcp_ids=["available-mcp"],
        invoked_skill_ids=["shared"],
    )
    assert plan.unavailable_skill_ids == set()
    assert [p.slug for p in plan.directory] == ["working"]
    assert plan.activated_slugs == ["working"]


def test_explicit_mcp_only_plugin_cannot_vanish(index_db, caps_root, isolated_local_skills):
    plugins.publish_local_plugin({"slug": "lookup", "components": {"mcp": ["missing"]}}, owner_user_id="owner")
    # 插件要的连接器不存在：它这一轮不出现，而不是让整轮失败。
    plan = desktop_plugin_resolution.resolve_desktop_progressive_plugins(
        user_id="owner",
        enabled_skill_ids=[],
        enabled_mcp_ids=[],
        activated_ids=["plugin:local:lookup"],
    )
    assert [item.install_id for item in plan.directory] == []
