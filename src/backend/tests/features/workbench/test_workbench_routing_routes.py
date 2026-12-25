"""WB08 public HTTP boundary: exact installation, disabled discovery and declared views."""
from urllib.parse import quote
from tests.features.workbench.test_workbench_plugin_routes import client, upload
from tests.features.workbench.workbench_plugin_support import act_as, plugin_items, ui_of

def test_disabled_deep_link_retains_safe_reason_without_changing_directory(client):
    installed = upload(client)
    item = plugin_items(client)[0]
    path = "/v1/workbench/applications/" + quote(item["applicationKey"], safe="")
    assert client.patch("/v1/plugins/installed/" + installed + "/enable", json={"enabled": False}).status_code == 200
    assert plugin_items(client) == []
    response = client.get(path)
    assert response.status_code == 200
    assert response.json()["data"]["availability"] == {"available": False, "reason": "app_disabled"}
    assert client.post(path + "/launch").status_code == 404
    act_as(client, "other", "other")
    assert client.get(path).status_code == 404

def test_secondary_module_launch_is_limited_to_this_application_views(client):
    def _add_modules(manifest):
        ui = ui_of(manifest)
        for mid in ("detail", "unlisted"):
            ui["modules"].append({"id": mid, "surface": "workspace", "entry": f"web/{mid}.html", "grants": []})
        ui["applications"][0]["views"] = [
            {"id": "details", "title": "Details", "path": "details", "moduleId": "detail"}
        ]

    upload(client, mutate_manifest=_add_modules, assets={
        "web/detail.html": "<h1>Details</h1>", "web/unlisted.html": "<h1>Other</h1>",
    })
    item = plugin_items(client)[0]
    path = "/v1/workbench/applications/" + quote(item["applicationKey"], safe="") + "/launch"
    response = client.post(path, params={"moduleId": "detail"})
    assert response.status_code == 200, response.text
    launch = response.json()["data"]
    assert launch["module"]["id"] == "detail"
    assert "<h1>Details</h1>" in client.get(launch["assetPath"]).text
    assert client.post(path, params={"moduleId": "unlisted"}).status_code == 404
    assert client.post(path, params={"moduleId": "../detail"}).status_code == 404
