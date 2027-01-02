"""Create provider volumes from authorized space grants."""

import base64
import hashlib
import json
import os
from contextlib import nullcontext

import core.foundation.db.engine as db_engine
from core.foundation.config.settings import settings
from core.workspace.files import storage
from core.workspace.files.constants import MOUNT_REVISION_TAG, SKILL_OWN_MOUNT, SKILL_SHARED_MOUNT
from core.workspace.files.spaces.access import SpaceGrant, fingerprint, resolve_grants
from core.workspace.files.spaces.leases import space_lock
from core.workspace.sandbox.spaces import transport


def mount_revision(grants):
    backend = os.getenv("STORAGE_TYPE", "local").lower()
    prefix = backend.upper()
    config = {
        name: os.getenv(name, "")
        for name in (
            prefix + "_ENDPOINT",
            prefix + "_BUCKET",
            prefix + "_REGION",
            prefix + "_ACCESS_KEY",
            prefix + "_SECRET_KEY",
            prefix + "_ACCESS_KEY_ID",
            prefix + "_ACCESS_KEY_SECRET",
            "OSS_KEY_PREFIX",
        )
    }
    if os.getenv("DEPLOY_PROFILE") == "kubernetes":
        config["mount_mode"] = os.getenv("HUGAGENT_SPACE_MOUNT_MODE", "csi")
        config["claim"] = os.getenv("HUGAGENT_SPACE_CLAIM", "")
    if backend == "local":
        config["path"] = str(settings.storage.root.resolve())
        config["host_path"] = settings.sandbox.opensandbox_host_storage_path
    payload = {"grants": fingerprint(grants), "backend": backend, "config": config}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).digest()
    return base64.b32encode(digest).decode("ascii").rstrip("=").lower()


def provider_volume(grant):
    """The provider volume for one grant, or None when the transport copies files."""
    return transport.get_space_transport().volume(grant)


def skill_mounts_enabled() -> bool:
    """Skills reach sandboxes as object-storage mounts: on the server, except in
    Kubernetes ``sync`` mode, which mounts nothing."""
    from core.capabilities.skills.store.publish import uses_published_skills

    if not uses_published_skills():
        return False
    if os.getenv("DEPLOY_PROFILE") == "kubernetes":
        return transport.kubernetes_mode() != "sync"
    return True


def skill_grants(actor) -> tuple:
    """Read-only mounts of the skills an account may read: shared ones and its own.

    Only where skills are mounted (``skill_mounts_enabled``); the file APIs
    never see these grants (``resolve_grants`` is unchanged).
    """
    from core.capabilities.skills.store import layout

    if not actor or str(actor).startswith("api_ak_") or not skill_mounts_enabled():
        return ()
    return (
        SpaceGrant(
            "skills-shared",
            "技能",
            "skills",
            actor,
            "view",
            layout.scope_prefix(None),
            SKILL_SHARED_MOUNT,
        ),
        SpaceGrant(
            "skills-own",
            "我的技能",
            "skills",
            actor,
            "view",
            layout.scope_prefix(actor),
            SKILL_OWN_MOUNT,
        ),
    )


def mount_grants(db, actor) -> tuple:
    """Everything mounted into an account's sandbox: its spaces and its skills."""
    return (*resolve_grants(db, actor), *skill_grants(actor))


def authorized_grants(actor, *, ordered):
    """The account's grants and their mount revision.

    A permission change closes the account's sandboxes and commits its grants while
    holding the account lock. A sandbox the controller already listed is closed by
    it, so a reused sandbox needs no ordering. A sandbox that may have been created
    during the change was missed by that listing; ``ordered=True`` reads under the
    lock, so the read either precedes the change (which then closes the sandbox) or
    sees its committed grants.
    """
    with space_lock(actor) if ordered else nullcontext(), db_engine.SessionLocal() as db:
        grants = mount_grants(db, actor)
    return grants, mount_revision(grants)


def provision_volumes(actor):
    """Volumes for a new sandbox, tagged with the revision they were built from.

    Runs without the account lock: the sandbox's first use checks it against
    ``authorized_grants(actor, ordered=True)``.
    """
    with db_engine.SessionLocal() as db:
        grants = mount_grants(db, actor)
    volumes = [volume for volume in map(provider_volume, grants) if volume is not None]
    local = os.getenv("STORAGE_TYPE", "local").lower() == "local"
    for grant in grants:
        # A mount needs its prefix to exist even when nothing is published yet.
        # Skill prefixes are never removed, so each is created once per process.
        if grant.kind == "skills" and grant.prefix in _SKILL_PREFIXES_MADE:
            continue
        if grant.writable or local or grant.kind == "skills":
            storage.get_storage().make_directory(grant.prefix)
            if grant.kind == "skills":
                _SKILL_PREFIXES_MADE.add(grant.prefix)
    return volumes, {MOUNT_REVISION_TAG: mount_revision(grants)}


_SKILL_PREFIXES_MADE: set[str] = set()
