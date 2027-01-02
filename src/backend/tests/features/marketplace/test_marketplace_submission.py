"""Marketplace community publishing: user submission, admin review, browse and install."""
from __future__ import annotations
from features.marketplace import skill_catalog
from features.marketplace import skill_installation
from features.marketplace import skill_submissions

from core.capabilities.skills import installation as package_installation

import pytest
from fastapi import HTTPException

from core.foundation.db.models import AdminSkill
from features.marketplace.models import MarketplaceSubmission
from core.foundation.infra.exceptions import BadRequestError, ResourceNotFoundError
from tests.features.marketplace.test_marketplace_service import _no_cache_refresh, db  # noqa: F401


def _make_user_skill(
    db, skill_id: str, owner: str, *, user_intro: str | None = None
) -> AdminSkill:
    row = AdminSkill(
        skill_id=skill_id,
        skill_content=(
            f"---\nname: {skill_id}\ndescription: 测试用私有技能\n---\n\n# 正文\n\n做点事。\n"
        ),
        display_name="我的测试技能",
        description="测试用私有技能",
        user_intro=user_intro,
        version="1.0.0",
        tags=["测试"],
        extra_files={"scripts/run.py": "print('hi')\n"},
        is_enabled=True,
        owner_user_id=owner,
    )
    db.add(row)
    db.commit()
    return row


def test_submit_snapshot_and_slug_strips_fingerprint(db):
    suffix = package_installation.owner_suffix("userA")
    skill_id = f"my-skill-{suffix}"
    _make_user_skill(db, skill_id, "userA", user_intro="## 用户介绍\n\n这是完整介绍。")

    sub = skill_submissions.submit_to_marketplace(
        db, skill_id, owner_user_id="userA", submitter_name="张三", note="求上架", category="办公效率"
    )
    assert sub["slug"] == "my-skill"  # fingerprint suffix stripped
    assert sub["status"] == "pending"
    row = db.query(MarketplaceSubmission).filter_by(submission_id=sub["submission_id"]).one()
    assert "测试用私有技能" in row.skill_content
    assert row.extra_files == {"scripts/run.py": "print('hi')\n"}
    assert row.submitter_name == "张三"
    assert row.user_intro == "## 用户介绍\n\n这是完整介绍。"
    with pytest.raises(HTTPException) as duplicate:
        skill_submissions.submit_to_marketplace(db, skill_id, owner_user_id="userA", category="办公效率")
    assert duplicate.value.status_code == 409


def test_slug_collision_with_builtin_dir(db):
    # The preset directory already has diagram-design, so the community slug auto-avoids the collision
    _make_user_skill(db, "diagram-design", "userA")
    sub = skill_submissions.submit_to_marketplace(db, "diagram-design", owner_user_id="userA", category="办公效率")
    assert sub["slug"] == "diagram-design-2"


def test_submit_category_must_be_in_fixed_set(db):
    _make_user_skill(db, "cat-skill", "userA")
    with pytest.raises(BadRequestError):
        skill_submissions.submit_to_marketplace(db, "cat-skill", owner_user_id="userA", category="")
    with pytest.raises(BadRequestError):
        skill_submissions.submit_to_marketplace(db, "cat-skill", owner_user_id="userA", category="自定义分类")
    sub = skill_submissions.submit_to_marketplace(db, "cat-skill", owner_user_id="userA", category="研发效率")
    assert sub["category"] == "研发效率"
    # Changing the category during review is likewise constrained to the fixed set
    with pytest.raises(BadRequestError):
        skill_submissions.review_submission(db, sub["submission_id"], approve=True, category="乱填的")




def test_submit_requires_ownership(db):
    _make_user_skill(db, "owned-skill", "userA")
    with pytest.raises(ResourceNotFoundError):
        skill_submissions.submit_to_marketplace(db, "owned-skill", owner_user_id="userB", category="办公效率")




def test_withdraw_pending_ok_but_approved_blocked(db):
    _make_user_skill(db, "wd-skill", "userA")
    sub = skill_submissions.submit_to_marketplace(db, "wd-skill", owner_user_id="userA", category="办公效率")
    skill_submissions.withdraw_submission(db, sub["submission_id"], owner_user_id="userA")
    assert skill_submissions.list_my_submissions(db, "userA") == []

    sub2 = skill_submissions.submit_to_marketplace(db, "wd-skill", owner_user_id="userA", category="办公效率")
    skill_submissions.review_submission(db, sub2["submission_id"], approve=True)
    with pytest.raises(BadRequestError):
        skill_submissions.withdraw_submission(db, sub2["submission_id"], owner_user_id="userA")


def test_approve_publishes_and_later_rejection_takes_offline(db):
    _make_user_skill(db, "pub-skill", "userA")
    sub = skill_submissions.submit_to_marketplace(db, "pub-skill", owner_user_id="userA", submitter_name="张三", category="办公效率")

    # In the review queue, not in the marketplace, while pending
    assert [s["slug"] for s in skill_submissions.list_submissions(db, "pending")] == ["pub-skill"]
    assert all(it["slug"] != "pub-skill" for it in skill_catalog.list_marketplace_skills(db))

    skill_submissions.review_submission(db, sub["submission_id"], approve=True, category="数据分析")
    items = skill_catalog.list_marketplace_skills(db)
    pub = next(it for it in items if it["slug"] == "pub-skill")
    assert pub["source"] == "community"
    assert pub["author"] == "张三"
    assert pub["category"] == "数据分析"

    detail = skill_catalog.get_marketplace_skill("pub-skill", db)
    assert "做点事" in detail["instructions"]
    assert detail["files"] == [{"path": "scripts/run.py", "size": len("print('hi')\n")}]

    # Another user installs: sourced from the snapshot, carrying their own fingerprint
    r = skill_installation.install_marketplace_skill(db, "pub-skill", owner_user_id="userB")
    assert r["action"] == "installed"
    row = db.query(AdminSkill).filter_by(skill_id=r["id"]).one()
    assert row.owner_user_id == "userB"
    assert row.user_intro is None
    assert row.extra_files == {"scripts/run.py": "print('hi')\n"}
    assert skill_catalog.is_installed(db, "pub-skill", owner_user_id="userB") is True

    # Rejecting an approved entry takes it offline
    skill_submissions.review_submission(db, sub["submission_id"], approve=False, review_note="质量不达标")
    assert all(it["slug"] != "pub-skill" for it in skill_catalog.list_marketplace_skills(db))
    with pytest.raises(ResourceNotFoundError):
        skill_catalog.get_marketplace_skill("pub-skill", db)
    after = skill_submissions.get_submission(db, sub["submission_id"])
    assert (after["status"], after["review_note"]) == ("rejected", "质量不达标")




