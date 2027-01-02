"""Regressions for desktop identity, explicit bindings and immutable runs."""
from features.desktop.bridge import identity as bridge_identity

import pytest
from features.desktop.capabilities import registry, manifest_order
from core.capabilities.reference import cloud_ref, profile_id
from tests.features.desktop.capabilities._cloud_identity import cloud_state, signed_token


def _ordered_skill_manifest(st, manifest):
    return manifest_order.stamp(manifest, manifest_order.begin("skill", bridge_identity.require_account_profile(st)))


state = cloud_state


def _zip(files):
    import io, zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, body in files.items():
            z.writestr(name, body)
    return buf.getvalue()


def _intent(monkeypatch, body="v1"):
    from core.capabilities.manifest_protocol import skill_content_hash

    st = state("a")
    monkeypatch.setattr(bridge_identity, 'get_state', lambda: st)
    profile = profile_id(st["cloud_base"], "a")
    inst = registry.upsert(
        profile_id=profile,
        ref=cloud_ref(st["cloud_base"], "skill", "example", scope="shared"),
        content_hash=skill_content_hash(body, {}),
    )
    return st, inst


@pytest.fixture
def durable_index(index_db, monkeypatch):
    from core.foundation.db.engine import Base
    from core.models.config import ModelConfigService

    with index_db() as db:
        Base.metadata.create_all(db.get_bind())
    monkeypatch.setattr(ModelConfigService, "_instance", None)
    monkeypatch.setattr('core.models.config.SessionLocal', index_db)
    return index_db


def _shell_id(center: str) -> str:
    """本机影子用户按壳的命名空间规则建档：cloud:<host>:<port>:<ucid>。"""
    from features.desktop.bridge.identity import shell_user_center_id

    return shell_user_center_id("https://cloud.example", center)


def _state_v2(uid, epoch=1, nonce="one"):
    token = signed_token(
        u="cloud-" + uid, c="center-" + uid, a=epoch, h="session-" + str(epoch), d="device", n=nonce,
    )
    return {"cloud_base": "https://cloud.example", "token": token}
