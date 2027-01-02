"""Version snapshots belonging to existing marketplace entries."""

import base64
import hashlib
import io
import json
import re
import uuid
import zipfile

from core.foundation.db.models import ContentBlock
from core.foundation.infra.time import utc_now
from fastapi import HTTPException
import features.marketplace.agent_catalog as market_owner_agent_catalog
import features.marketplace.skill_catalog as market_owner_skill_catalog
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

PREFIX = "market-version:"
POINTER = "market-active:"
_CONFLICT_MSG = "市场内容已变化，请刷新详情后重试"
_DETAIL_OVERRIDE_FIELDS = ("version", "instructions", "files", "system_prompt", "welcome_message", "suggested_questions", "bindings")


def key(kind, slug):
    return hashlib.sha256(f"{kind}:{slug}".encode()).hexdigest()


def state(db, kind, slug):
    row = db.get(ContentBlock, POINTER + key(kind, slug)) if db is not None else None
    return row.payload if row else None


def _native_row(db, kind, slug):
    """``(version, last change, row query)`` of the entry's own content; raises when there is none.

    The last two are None for entries shipped with the code.
    """
    from core.foundation.infra.exceptions import ResourceNotFoundError
    from features.marketplace import constants, skill_metadata, submission_workflow
    from features.marketplace.models import AgentMarketSubmission, MarketplaceSubmission, PluginMarketPackage

    if kind == "plugin":
        from core.capabilities.plugins.packaging import sources
        if sources.resolve_plugin_dir(slug) is not None:
            return native_plugin_source(db, slug)[0], None, None
        query = db.query(PluginMarketPackage).filter(PluginMarketPackage.slug == slug)
        found = query.with_entities(PluginMarketPackage.version, PluginMarketPackage.updated_at).first()
    else:
        shipped = (
            market_owner_agent_catalog.read_bundle(slug) if kind == "agent"
            else slug in constants.DEFAULT_SKILL_MARKET or skill_metadata.read_manifest(slug)
        )
        if shipped:
            native = (market_owner_agent_catalog.get_agent_detail(db, slug) if kind == "agent"
                      else market_owner_skill_catalog.get_marketplace_skill(slug, db))
            return native["version"], None, None
        model = AgentMarketSubmission if kind == "agent" else MarketplaceSubmission
        query = submission_workflow.approved_query(db, model, slug)
        found = query.with_entities(model.version, model.updated_at).first()
    if found is None:
        raise ResourceNotFoundError({"plugin": "plugin", "agent": "marketplace_agent"}.get(kind, "marketplace_skill"), slug)
    return found[0] or "1.0.0", found[1].isoformat() if found[1] else None, query


# What an installation of the entry is made of. A change to anything else (its category, a review
# note) does not make an online update outdated.
_CONTENT_FIELDS = {
    "plugin": ("package_b64",),
    "skill": ("skill_content", "extra_files"),
    "agent": ("name", "avatar", "description", "system_prompt", "welcome_message", "suggested_questions",
              "model_config_snapshot", "bindings_snapshot", "tags"),
}


def _native_fingerprint(kind, query):
    if query is None:
        return None
    row = query.first()
    if kind == "plugin":
        return hashlib.sha256(row.package_b64.encode()).hexdigest()
    return revision({name: getattr(row, name) for name in _CONTENT_FIELDS[kind]})


def _native_source(db, kind, slug) -> dict:
    """What a pointer remembers of the entry's own content, to notice when that is replaced."""
    if kind == "connector":
        return {}
    number, changed_at, query = _native_row(db, kind, slug)
    return {
        "source_version": number, "source_changed_at": changed_at,
        "source_fingerprint": _native_fingerprint(kind, query),
    }


def _is_current(db, kind, slug, value) -> bool:
    """Whether the active version still belongs on top of the entry's own content.

    The content itself is read only when the entry changed since the version was saved.
    """
    if kind == "connector":
        from features.marketplace.models import McpMarketItem, McpMarketVersion
        listed = value.get("listed") or db.get(ContentBlock, PREFIX + value["active"]).payload["detail"]
        number = db.query(McpMarketVersion.version).join(
            McpMarketItem, McpMarketItem.latest_version_id == McpMarketVersion.version_id,
        ).filter(McpMarketItem.slug == slug).scalar()
        return number == listed["version"]
    number, changed_at, query = _native_row(db, kind, slug)
    if value.get("source_version", number) != number:
        return False
    remembered = value.get("source_fingerprint")
    if not remembered or query is None or (changed_at and changed_at == value.get("source_changed_at")):
        return True
    return _native_fingerprint(kind, query) == remembered


def active(db, kind, slug):
    value = state(db, kind, slug)
    if not value or not _is_current(db, kind, slug, value):
        return None
    row = db.get(ContentBlock, PREFIX + value["active"])
    return row.payload if row else None


def forget(db, kind, slug):
    """Drop a deleted entry's versions, so that a new entry under the same slug starts clean.

    The caller commits.
    """
    row = db.get(ContentBlock, POINTER + key(kind, slug), populate_existing=True)
    if row is None:
        return
    owned = [PREFIX + ident for ident in {row.payload["active"], *row.payload["history"]}]
    db.query(ContentBlock).filter(ContentBlock.id.in_(owned)).delete(synchronize_session=False)
    db.delete(row)


def encode(files):
    return {name: base64.b64encode(raw).decode() for name, raw in files.items()}


def decode(snapshot):
    return {name: base64.b64decode(raw) for name, raw in snapshot["files"].items()}


def archive(files, wrapper=""):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for name, raw in sorted(files.items()):
            out.writestr(f"{wrapper}/{name}" if wrapper else name, raw)
    return buf.getvalue()


def revision(detail):
    return hashlib.sha256(json.dumps(detail, sort_keys=True, default=str).encode()).hexdigest()


def apply_active_versions(db, kind, items, *, id_key):
    """Show the active version on listed items; one query finds which of them have any."""
    pointers = {POINTER + key(kind, slug): slug for slug in (str(item.get(id_key)) for item in items)}
    if not pointers:
        return
    rows = db.query(ContentBlock.id, ContentBlock.payload).filter(ContentBlock.id.in_(list(pointers))).all()
    versioned = {pointers[row.id]: row.payload for row in rows}
    for item in items:
        slug = str(item.get(id_key))
        value = versioned.get(slug)
        if value and _is_current(db, kind, slug, value):
            # Pointers saved before they carried these fields: read the whole package once more.
            listed = value.get("listed") or _listed(db.get(ContentBlock, PREFIX + value["active"]).payload)
            item.update(listed)


def _listed(snapshot) -> dict:
    """The fields lists show, kept on the pointer so that listing never reads a package."""
    return {k: snapshot["detail"][k] for k in ("version", "skills_count") if k in snapshot["detail"]}


def revision_token(db, kind, slug, current):
    pointer = state(db, kind, slug) or {}
    return revision({"detail": current, "generation": pointer.get("generation"), "highest_version": pointer.get("highest_version")})


def native_plugin_source(db, slug):
    from core.capabilities.plugins.management.market_packages import market_row
    from core.capabilities.plugins.packaging import sources

    if (root := sources.resolve_plugin_dir(slug)) is not None:
        meta = sources.scan_native_manifest(root)
        if not meta:
            from core.capabilities.plugins.packaging.importer import normalize_plugin_dir
            return normalize_plugin_dir(root).version, None
        return meta.get("version") or "1.0.0", None
    row = market_row(db, slug)
    if row is None:
        from core.foundation.infra.exceptions import ResourceNotFoundError
        raise ResourceNotFoundError("plugin", slug)
    return row.version or "1.0.0", hashlib.sha256(row.package_b64.encode()).hexdigest()


def versions(db, kind, slug, current):
    value = state(db, kind, slug)
    if kind == "connector":
        from features.marketplace.models import McpMarketItem, McpMarketVersion
        rows = db.query(McpMarketVersion).filter_by(slug=slug).order_by(McpMarketVersion.created_at.desc()).all()
        item = db.get(McpMarketItem, slug)
        ordered = sorted(rows, key=lambda r: r.version_id != item.latest_version_id)
        return {
            "versions": [{"id": "mcp:" + r.version_id, "version": r.version, "current": r.version_id == item.latest_version_id} for r in ordered[:6]],
            "revision": revision_token(db, kind, slug, current),
            "highest_version": max((r.version for r in rows), key=version_order),
        }
    records = []
    if value:
        effective = active(db, kind, slug)
        if not effective:
            records = [{"id": "", "version": current["version"], "current": True}]
        seen = {r["version"] for r in records}
        for identity in [value["active"], *reversed(value["history"])]:
            number = db.get(ContentBlock, PREFIX + identity).payload["detail"]["version"]
            if number in seen:
                continue
            seen.add(number)
            records.append({"id": identity, "version": number, "current": bool(effective) and identity == value["active"]})
            if len(records) == 6:
                break
    else:
        records = [{"id": "", "version": current["version"], "current": True}]
    return {
        "versions": records, "revision": revision_token(db, kind, slug, current),
        "highest_version": max([value["highest_version"], current["version"]], key=version_order) if value else current["version"],
    }


def _store_snapshot(db, history, digests, payload) -> str:
    """Store a package, or return the stored one with the same content."""
    digest = revision([payload["detail"]["version"], payload["files"]])
    if (known := next((ident for ident, held in digests.items() if held == digest), None)) is not None:
        return known
    ident = str(uuid.uuid4())
    db.add(ContentBlock(id=PREFIX + ident, payload=payload, updated_by="admin"))
    history.append(ident)
    digests[ident] = digest
    return ident


def save(db, kind, slug, snapshot, expected, target=None):
    """Atomically compare source + pointer; immutable snapshots and active content."""
    from features.marketplace.versions.archive import fail
    from features.marketplace.versions.sources import activate, capture, connector_snapshot, lock_source, source_detail

    pointer_id = POINTER + key(kind, slug)
    db.expire_all()
    row = db.query(ContentBlock).filter_by(id=pointer_id).populate_existing().with_for_update().first()
    lock_source(db, kind, slug)
    actual = source_detail(db, kind, slug)
    if revision_token(db, kind, slug, actual) != expected:
        raise HTTPException(409, _CONFLICT_MSG)
    old = dict(row.payload) if row else None
    history = list(old["history"]) if old else []
    digests = dict(old.get("digests") or {}) if old else {}
    highest = versions(db, kind, slug, actual)["highest_version"]
    native_number = actual.get("native_version", actual["version"])
    if not target and version_order(snapshot["detail"]["version"]) <= version_order(highest):
        raise HTTPException(409, "市场版本已变化，请刷新详情后重试")
    if kind != "connector" and (not old or not _is_current(db, kind, slug, old)):
        _store_snapshot(db, history, digests, capture(db, kind, slug))
    if target:
        if kind == "connector" and target.startswith("mcp:"):
            snapshot = connector_snapshot(db, slug, target[4:])
            chosen = _store_snapshot(db, history, digests, snapshot)
        else:
            if not old or target not in history:
                fail("所选历史版本不存在")
            snapshot, chosen = db.get(ContentBlock, PREFIX + target).payload, target
    else:
        chosen = _store_snapshot(db, history, digests, snapshot)
    payload = {
        "generation": str(uuid.uuid4()), "active": chosen, "history": history, "digests": digests,
        "listed": _listed(snapshot), "source_version": native_number, **_native_source(db, kind, slug),
        "highest_version": highest if target else snapshot["detail"]["version"],
    }
    try:
        if row:
            changed = db.execute(
                update(ContentBlock)
                .where(ContentBlock.id == pointer_id, ContentBlock.payload["generation"].as_string() == old.get("generation"))
                .values(payload=payload, updated_at=utc_now()),
                execution_options={"synchronize_session": False},
            ).rowcount
            if changed != 1:
                raise HTTPException(409, _CONFLICT_MSG)
            db.expire(row)
        else:
            db.add(ContentBlock(id=pointer_id, payload=payload, updated_by="admin"))
        db.flush()
        activate(db, kind, slug, snapshot)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, _CONFLICT_MSG) from None
    except Exception:
        db.rollback()
        raise
    return versions(db, kind, slug, source_detail(db, kind, slug))


def detail(db, kind, slug, native):
    result = {**native, "source_revision": revision(native), "native_version": native["version"]}
    if snapshot := active(db, kind, slug):
        result.update({k: snapshot["detail"][k] for k in _DETAIL_OVERRIDE_FIELDS if k in snapshot["detail"]})
    return result


def version_order(number):
    match = re.fullmatch(r"[Vv]?(\d+)(?:\.(\d+))?(?:\.(\d+))?", number or "")
    return tuple(int(p or 0) for p in match.groups()) if match else (0, 0, 0)
