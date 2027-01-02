"""Skill marketplace install and admin publishing."""
from __future__ import annotations
from features.marketplace import skill_catalog
from features.marketplace import skill_installation
from features.marketplace import skill_metadata
from features.marketplace import skill_publishing

from core.capabilities.skills import installation as package_installation

import json

import pytest
from fastapi import HTTPException

from core.capabilities.catalog.details import resolve_skill_detail
from core.foundation.db.models import AdminSkill
from core.foundation.infra.exceptions import BadRequestError
from features.marketplace.models import MarketplaceSubmission
from tests.db_support import memory_session


@pytest.fixture(autouse=True)
def _no_cache_refresh(monkeypatch):
    # ``skill_store.changed`` goes through the global loader/engine, not this test's database.
    from core.capabilities.skills.store import write as skill_store

    monkeypatch.setattr(skill_store, 'changed', lambda deleted=(): None)


@pytest.fixture
def db():
    with memory_session() as session:
        yield session








def test_user_install_is_namespaced_and_private(db):
    r = skill_installation.install_marketplace_skill(db, "diagram-design", owner_user_id="userA", secrets={})
    assert r["owner"] == "self" and r["action"] == "installed"
    row = db.query(AdminSkill).filter_by(skill_id=r["id"]).one()
    assert row.owner_user_id == "userA"
    assert row.is_enabled is True
    assert row.user_intro is None
    assert (
        resolve_skill_detail(row.user_intro, row.skill_content)
        == skill_catalog.get_marketplace_skill("diagram-design")["instructions"]
    )
    # frontmatter name is rewritten to the install id
    assert f"name: {r['id']}" in row.skill_content.split("---")[1]
    assert r["id"] != "diagram-design"  # private install carries a fingerprint suffix

    again = skill_installation.install_marketplace_skill(db, "diagram-design", owner_user_id="userA", secrets={})
    assert again["id"] == r["id"] and again["action"] == "updated"
    other = skill_installation.install_marketplace_skill(db, "diagram-design", owner_user_id="userB", secrets={})
    assert other["id"] != r["id"]
    assert db.query(AdminSkill).count() == 2








def _declare_secret(monkeypatch, *, required):
    """No shipped market skill needs credentials; declare one on diagram-design for the secrets path."""
    real = skill_metadata.read_manifest

    def fake(slug):
        m = real(slug)
        if m and slug == "diagram-design":
            m = dict(m)
            m["required_secrets"] = [{"key": "IMAGE_GEN_API_KEY", "label": "Key", "required": required}]
        return m

    monkeypatch.setattr(skill_metadata, 'read_manifest', fake)


def test_secrets_injection(db, monkeypatch):
    _declare_secret(monkeypatch, required=False)
    r = skill_installation.install_marketplace_skill(
        db, "diagram-design", owner_user_id="userA",
        secrets={"IMAGE_GEN_API_KEY": "sk-test-123"},
    )
    row = db.query(AdminSkill).filter_by(skill_id=r["id"]).one()
    assert "secrets.json" in (row.extra_files or {})
    assert json.loads(row.extra_files["secrets.json"])["IMAGE_GEN_API_KEY"] == "sk-test-123"
    assert "凭据配置" in row.skill_content


def test_missing_required_secret_rejected(db, monkeypatch):
    _declare_secret(monkeypatch, required=True)
    with pytest.raises(BadRequestError):
        skill_installation.install_marketplace_skill(db, "diagram-design", owner_user_id="userA", secrets={})


def test_annotate_installed_flags(db):
    skill_installation.install_marketplace_skill(db, "diagram-design", owner_user_id="userA", secrets={})
    items = skill_catalog.annotate_installed(skill_catalog.list_marketplace_skills(), db, owner_user_id="userA")
    by_slug = {it["slug"]: it for it in items}
    assert by_slug["diagram-design"]["installed"] is True
    # another, uninstalled skill is False
    other = next(
        slug for slug, item in by_slug.items()
        if slug != "diagram-design" and not item.get("builtin")
    )
    assert by_slug[other]["installed"] is False
    # Resident built-ins remain available to every user.
    items_b = skill_catalog.annotate_installed(skill_catalog.list_marketplace_skills(), db, owner_user_id="userB")
    assert all(it["installed"] is False for it in items_b if not it.get("builtin"))
    assert all(it["installed"] is True for it in items_b if it.get("builtin"))


def test_cross_owner_conflict_409(db):
    # Seed a global skill that occupies the namespace id userC's private install would use.
    install_id = "diagram-design-" + package_installation.owner_suffix("userC")
    db.add(AdminSkill(
        skill_id=install_id, skill_content="x", display_name="x", description="x",
        version="1", tags=[], allowed_tools=[], extra_files={}, dependencies={},
        is_enabled=True, owner_user_id=None,
    ))
    db.commit()
    with pytest.raises(HTTPException) as ei:
        skill_installation.install_marketplace_skill(db, "diagram-design", owner_user_id="userC", secrets={})
    assert ei.value.status_code == 409


def _zip_skill(name: str, *, description: str = "A test skill.") -> bytes:
    """A minimal skill zip, wrapped in an extra top-level directory."""
    import io
    import zipfile

    md = f"---\nname: {name}\ndescription: {description}\nversion: 1.2.3\n---\n\n# {name}\n\nbody\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{name}/SKILL.md", md)
    return buf.getvalue()




def test_admin_upload_reupload_updates_same_record(db):
    """An upload lands on the marketplace, never as a global skill; uploading again updates the same record."""
    first = skill_publishing.publish_skill_zip_to_marketplace(db, _zip_skill("dup-skill", description="v1"), category="文档处理")
    second = skill_publishing.publish_skill_zip_to_marketplace(db, _zip_skill("dup-skill", description="v2"), category="数据分析")
    assert second["action"] == "updated" and second["slug"] == first["slug"]
    assert db.query(AdminSkill).count() == 0
    assert "dup-skill" in {it["slug"] for it in skill_catalog.list_marketplace_skills(db)}
    rows = db.query(MarketplaceSubmission).filter(MarketplaceSubmission.skill_id == "dup-skill").all()
    assert len(rows) == 1 and rows[0].category == "数据分析"










def test_admin_publishing_rejects_bad_category(db):
    with pytest.raises(BadRequestError):
        skill_publishing.publish_skill_zip_to_marketplace(db, _zip_skill("cat-skill"), category="不存在的分类")
    with pytest.raises(BadRequestError):
        skill_publishing.publish_skill_to_marketplace(
            db, skill_id="x-skill", skill_content="---\nname: x-skill\ndescription: d\n---\n",
            display_name="X", description="d", version="1.0.0", tags=[], category="乱填",
        )
