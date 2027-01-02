"""User-scoped installed application projection and exact package launch."""

from copy import deepcopy
from hashlib import sha256
from urllib.parse import quote

from features.workbench.protocol import validate_contributions
from features.workbench import origin
from core.foundation.db.models import InstalledPlugin
from core.capabilities.plugins.progressive_loading.models import visible_installations
from core.foundation.infra.time import as_utc
from features.workbench.installation_binding import device_records, exact as resolve, listed
from fastapi import HTTPException
from features.workbench.constants import WORKSPACE_CAPABILITIES


# install_id -> (owner scope, private copy of the stored contributions, their validation).
# Validation is a pure function of the contributions, so it reruns only when they change. A full
# listing drops the entries of its owner scopes that it no longer lists, so uninstalled
# install_ids do not accumulate.
_checked = {}


def checked(install_id, contributes, scope):
    """The validated contributions of one installation (shared: callers copy what they hand out).

    ``scope`` is the installation's owner (None for a global one) and only matters for eviction.
    """
    cached = _checked.get(install_id)
    if cached is None or cached[1] != contributes:
        # Validate a private copy: the result may share nested objects with its input, and the
        # caller's object (an ORM row's JSON, a manifest) can be changed after this call.
        snapshot = deepcopy(contributes)
        cached = (scope, snapshot, validate_contributions(snapshot, {"source": "plugin"}))
        _checked[install_id] = cached
    return cached[2]


def _forget_unlisted(scopes, listed):
    """Drop the memo entries of ``scopes`` whose installation a full listing no longer holds."""
    for install_id, (scope, _, _) in list(_checked.items()):
        if scope in scopes and install_id not in listed:
            _checked.pop(install_id, None)


def _scope(record, user_id):
    # Database rows carry their owner (None: global); device records belong to the listing user.
    return getattr(record, "owner_user_id", user_id)


def _declares(record, key, source):
    """Whether one of the record's stored application ids yields ``key`` (no validation needed:
    validation keeps ids, so every projected key comes from a stored id)."""
    apps = ((record.ui_contributions or {}).get("contributes") or {}).get("applications")
    return isinstance(apps, list) and any(
        isinstance(app, dict)
        and isinstance(app.get("id"), str)
        and application_key(record, app["id"], source) == key
        for app in apps
    )


def application_key(row, app_id, source):
    # created_at survives upgrades but changes on uninstall/reinstall.
    # Hash the full binding because raw IDs contain @ and can exceed key limits.
    stamp = as_utc(row.created_at).strftime("%Y%m%dT%H%M%S.%fZ")
    installation = sha256(row.install_id.encode()).hexdigest()
    return f"plugin:{source['kind']}:{source['id']}:{installation}:{stamp}:{app_id}"


def items(db, user_id, include_disabled=False, key=None):
    """The user's plugin applications; ``key`` limits resolution to the installation declaring it."""
    source = origin.current(db)
    records = visible_installations(db, user_id)
    from features.desktop.capabilities import device_catalog

    if device_catalog.active():
        records = []
    devices = device_records(db, user_id) if source["kind"] == "local" else []
    represented = {record.represented_install_id for record in devices}
    records = [row for row in records if row.install_id not in represented] + devices
    if key is None:
        _forget_unlisted({None, user_id}, {record.install_id for record in records})
    records = [
        record
        for record in records
        if record.ui_contributions
        and record.ui_contributions.get("version") == 3
        and (key is None or _declares(record, key, source))
    ]
    # One key names one installation; a listing resolves its records together.
    resolved = listed(db, user_id, records) if key is None else None
    result = []
    for record in records:
        try:
            if resolved is None:
                selected = resolve(db, record.slug, user_id, record.install_id)
            else:
                selected = resolved[record.install_id]
                if isinstance(selected, HTTPException):
                    raise selected
        except HTTPException as error:
            if include_disabled and error.detail == "plugin_not_enabled":
                disabled = checked(
                    record.install_id,
                    record.ui_contributions.get("contributes"),
                    _scope(record, user_id),
                )
                for declaration in disabled["applications"]:
                    result.append(
                        {
                            "applicationKey": application_key(record, declaration["id"], source),
                            "revision": getattr(record, "version", "")
                            or (getattr(record, "import_report", None) or {}).get(
                                "package_revision", ""
                            ),
                            "enabled": False,
                            "origin": source,
                            "declaration": deepcopy(declaration),
                        }
                    )
            continue
        valid = checked(
            selected.install_id, selected.ui.get("contributes"), _scope(record, user_id)
        )
        for declaration in valid["applications"]:
            available_capabilities = WORKSPACE_CAPABILITIES
            if not declaration.get("lifecycle", {}).get("stateSchemaVersion"):
                available_capabilities = available_capabilities - {"state.load", "state.save"}
            result.append(
                {
                    "applicationKey": application_key(record, declaration["id"], source),
                    "revision": selected.revision,
                    "enabled": True,
                    "origin": source,
                    "unavailableReason": origin.execution_reason(declaration, source)
                    or (
                        "host_incompatible"
                        if set(declaration.get("compatibility", {}).get("requiredCapabilities", []))
                        - available_capabilities
                        else None
                    ),
                    "binding": {
                        "installId": selected.install_id,
                        "packageRevision": selected.revision,
                        "slug": selected.slug,
                        "executionScope": source["kind"],
                        "origin": source,
                    },
                    "declaration": deepcopy(declaration),
                }
            )
    return result


def launch(db, user_id, item, module_id=None):
    binding = item["binding"]
    source = origin.current(db)
    if binding.get("origin") != source or binding["executionScope"] != source["kind"]:
        raise HTTPException(409, detail={"code": "origin_mismatch"})
    selected = resolve(db, binding["slug"], user_id, binding["installId"])
    if selected.revision != binding["packageRevision"]:
        raise HTTPException(409, detail={"code": "revision_conflict"})
    valid = checked(selected.install_id, selected.ui.get("contributes"), user_id)
    app = next((a for a in valid["applications"] if a["id"] == item["declaration"]["id"]), None)
    if app is None:
        raise HTTPException(409, detail={"code": "host_incompatible"})
    allowed = {app["target"]["moduleId"]} | {
        view["moduleId"] for view in app.get("views", []) if view.get("moduleId")
    }
    module_id = module_id or app["target"]["moduleId"]
    if module_id not in allowed:
        raise HTTPException(404, detail={"code": "app_view_not_found"})
    module = deepcopy(next(m for m in valid["modules"] if m["id"] == module_id))
    from core.capabilities.plugin_resources.installation import safe_path

    target = safe_path(selected.package, module["entry"])
    if not target.is_file():
        raise HTTPException(404, detail={"code": "package_asset_missing"})
    return {
        "applicationKey": item["applicationKey"],
        "revision": selected.revision,
        "target": deepcopy(app["target"]),
        "binding": binding,
        "module": module,
        "assetPath": "/v1/workbench/applications/"
        + quote(item["applicationKey"], safe="")
        + "/packages/"
        + quote(selected.revision, safe="")
        + "/web/"
        + module["entry"][4:],
        "context": {
            "applicationKey": item["applicationKey"],
            "installId": selected.install_id,
            "packageRevision": selected.revision,
            "origin": source,
            "executionScope": source["kind"],
        },
    }


def administrative_items(db):
    source = origin.current(db)
    result = []
    for row in db.query(InstalledPlugin).all():
        ui = row.ui_contributions or {}
        if ui.get("version") != 3:
            continue
        for declaration in checked(row.install_id, ui.get("contributes"), row.owner_user_id)[
            "applications"
        ]:
            result.append(
                {
                    "applicationKey": application_key(row, declaration["id"], source),
                    "revision": 1,
                    "enabled": True,
                    "declaration": deepcopy(declaration),
                }
            )
    return result
