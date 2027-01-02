"""Plugin UI contribution contract: fail-soft validation, credential-free projection, bounded proxy."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from core.foundation.infra.exceptions import BadRequestError
from features.workbench.constants import VIEW_KINDS
from features.workbench.protocol import UI_VERSION
from features.workbench.ui import data_proxy as proxy
from features.workbench.ui.contract import (
    find_data_source,
    find_module,
    normalize_ui,
    public_contributions,
)

IKC_MANIFEST = (
    Path(__file__).resolve().parents[3]
    / "extensions/plugins/marketplace/industry-knowledge-center/plugin.json"
)


def _minimal_ui(**contributes):
    return {"version": 1, "contributes": contributes}


def test_future_version_is_ignored_wholesale():
    ui, dropped = normalize_ui({"version": UI_VERSION + 1, "contributes": {"tool_meta": []}})
    assert ui is None
    assert any("契约版本" in d["reason"] for d in dropped)


def test_one_bad_entry_does_not_take_the_good_ones_down():
    good = {
        "tool": "good_tool",
        "view": "list",
        "map": {
            "items": "$.items[]",
            "nested": "$.a.b.c",
            # Anything outside the documented pointer forms is discarded, not evaluated.
            "evil": "$.items[0]; fetch('//x')",
            "alsoEvil": "${constructor}",
        },
    }
    ui, dropped = normalize_ui(
        _minimal_ui(tool_views=[good, {"tool": "bad_tool", "view": "not-a-view"}])
    )
    (view,) = ui["contributes"]["tool_views"]
    assert view["tools"] == ["good_tool"]
    assert view["map"] == {"items": "$.items[]", "nested": "$.a.b.c"}
    assert len(dropped) == 1 and "未知 view 类型" in dropped[0]["reason"]


def test_module_entry_stays_inside_web_dir_and_grants_are_known():
    grants = ["data_source:ds", "theme", "chat.send", "eval.anything", "fs.read"]
    ui, dropped = normalize_ui(
        _minimal_ui(
            modules=[
                {"id": "escape", "entry": "web/../../../etc/passwd", "surface": "canvas"},
                {"id": "outside", "entry": "assets/index.html", "surface": "canvas"},
                {"id": "ok", "entry": "web/x/index.html", "surface": "canvas", "grants": grants},
            ]
        )
    )
    (module,) = ui["contributes"]["modules"]
    assert module["id"] == "ok" and module["grants"] == ["data_source:ds", "chat.send"]
    assert len(dropped) == 2


def test_public_projection_strips_credentials():
    params = {"q": {"type": "string", "required": True}}
    source = {
        "id": "ds",
        "url": "{config.industry.url}/x",
        "auth": {"header": "Authorization", "value": "Bearer {config.industry.auth_token}"},
        "params_schema": params,
    }
    ui, _ = normalize_ui(_minimal_ui(data_sources=[source]))
    public = public_contributions(ui, slug="p")
    assert public["contributes"]["data_sources"] == [
        {"id": "ds", "method": "POST", "params_schema": params}
    ]
    assert "config.industry" not in json.dumps(public)


def _icons(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "icon" and isinstance(value, str):
                yield value
            yield from _icons(value)
    elif isinstance(node, list):
        for item in node:
            yield from _icons(item)


def test_industry_plugin_declaration_is_consistent_with_its_package():
    extension = json.loads(IKC_MANIFEST.read_text(encoding="utf-8"))["extensions"]["org.hugagent"]
    ui, dropped = normalize_ui(extension["ui"])
    assert dropped == [], f"declaration has rejected entries: {dropped}"
    assert find_data_source(ui, "node_companies") is not None
    contributes = ui["contributes"]
    # Node drill-down only works for the tool whose ids the upstream recognises.
    action = contributes["canvas_views"][0]["actions"][0]
    assert action["enabled_for_tools"] == ["get_chain_information"]

    declared = {t["name"] for server in extension["mcp"].values() for t in server.get("tools", [])}
    referenced = {m["tool"] for m in contributes["tool_meta"]}
    for kind, key in [
        ("tool_views", "tools"),
        ("canvas_views", "auto_open_on_tools"),
        ("modules", "for_tools"),
    ]:
        for entry in contributes[kind]:
            referenced.update(entry.get(key) or [])
    assert referenced <= declared

    for asset in {find_module(ui, "chain-overview")["entry"], *_icons(ui)}:
        assert (IKC_MANIFEST.parent / asset).is_file(), f"asset missing from package: {asset}"


def test_params_are_clamped_defaulted_and_unknown_keys_dropped():
    schema = {
        "chainId": {"type": "string", "required": True},
        "pageNum": {"type": "integer", "default": 1, "min": 1, "max": 100},
        "pageSize": {"type": "integer", "default": 10},
    }
    out = proxy.validate_params(schema, {"chainId": "c1", "pageNum": 9999, "smuggled": "x"})
    assert out == {"chainId": "c1", "pageNum": 100, "pageSize": 10}
    with pytest.raises(BadRequestError):
        proxy.validate_params(schema, {})


@pytest.mark.parametrize(
    "url,status",
    [
        ("{config.industry.url}/x", 503),  # unconfigured credentials
        ("http://example.com/x", 400),  # plain HTTP outside the admin allowlist
        ("https://169.254.169.254/latest/meta-data/", 400),
    ],
)
async def test_proxy_refuses_unconfigured_and_untrusted_targets(monkeypatch, url, status):
    monkeypatch.setattr(proxy, "_config_value", lambda key: "")
    monkeypatch.setattr(proxy, "_configured_hosts", lambda slug: set())
    source = {"id": "ds", "url": url, "method": "GET", "params_schema": {}}
    with pytest.raises(proxy.PluginDataSourceError) as excinfo:
        await proxy.call_data_source(source, {}, slug="p")
    assert excinfo.value.status_code == status


async def test_admin_configured_host_may_be_internal(monkeypatch):
    """On-prem deployments legitimately sit on private addresses."""
    monkeypatch.setattr(proxy, "_configured_hosts", lambda slug: {"10.0.0.5"})
    await proxy._check_target("http://10.0.0.5/api/x", "p")


def test_backend_view_kinds_match_the_frontend_registry():
    """A kind missing on either end silently never renders; no type check sees the drift."""
    registry = Path(__file__).resolve().parents[4] / "frontend/src/plugin-ui/registry.ts"
    if not registry.is_file():
        pytest.skip("frontend registry not present in this tree")
    source = registry.read_text(encoding="utf-8")
    body = source.split("VIEW_REGISTRY: Record<ViewKind, ViewEntry> = {", 1)[1].split("\n};", 1)[0]
    assert set(re.findall(r"^\s*'?([a-z-]+)'?\s*:\s*\{", body, re.M)) == set(VIEW_KINDS)
