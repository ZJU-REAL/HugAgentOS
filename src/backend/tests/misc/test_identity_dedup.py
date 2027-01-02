"""同一个用户中心身份只能有一行影子用户：并发抢建的防护 + 存量重复行的合并。

历史上 ``users_shadow.user_center_id`` 只有普通索引，取用户又是"先查后建"。桌面壳
登录后一次性打出的那批桥接请求会同时插入，同一个人留下好几行；会话挂在 ``user_id``
上，认到哪一行就只看得见哪一行的会话——看起来就是"历史被清空了"。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from core.foundation.db.engine import Base
from core.foundation.db.upgrades.identity_dedup import merge_duplicate_user_shadows
from core.foundation.db.models import ChatSession, UserShadow
from core.foundation.db.repository import UserRepository
from core.foundation.auth.accounts.users import UserService

CENTER_ID = "cloud:example.test:443:42"
BASE = datetime(2026, 1, 1)


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'identity.db'}")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _add_shadow(db, user_id: str, created_at: datetime, center_id: str = CENTER_ID):
    db.add(
        UserShadow(
            user_id=user_id,
            username="tester",
            user_center_id=center_id,
            created_at=created_at,
        )
    )
    db.commit()


def _add_shadow_bypassing_constraint(db, user_id: str, created_at: datetime):
    """绕过唯一索引写入重复行，模拟约束上线前的存量数据。"""
    db.execute(text("DROP INDEX IF EXISTS uq_users_shadow_user_center_id"))
    db.commit()
    _add_shadow(db, user_id, created_at)


def test_unique_index_stops_a_second_row_for_the_same_identity(db):
    _add_shadow(db, "user_first", BASE)
    with pytest.raises(IntegrityError):
        _add_shadow(db, "user_second", BASE + timedelta(seconds=1))
    db.rollback()


def test_lookup_always_returns_the_earliest_row(db):
    """存量重复行还没合并时，查询也必须稳定落在同一行（最早建的那一行）。"""
    _add_shadow(db, "user_zzz_earliest", BASE)
    _add_shadow_bypassing_constraint(db, "user_aaa_later", BASE + timedelta(seconds=1))
    assert UserRepository(db).get_by_user_center_id(CENTER_ID).user_id == "user_zzz_earliest"


def test_racing_insert_reuses_the_winning_row(db, monkeypatch):
    """并发里输掉的那一方不再留下第二行，而是复用赢家。"""
    _add_shadow(db, "user_winner", BASE)

    service = UserService(db)
    calls = {"n": 0}
    real_lookup = service.repo.get_by_user_center_id

    def lookup_missing_once(center_id: str):
        calls["n"] += 1
        # 第一次假装查不到——正是并发下另一行还没提交时看到的景象。
        return None if calls["n"] == 1 else real_lookup(center_id)

    monkeypatch.setattr(service.repo, "get_by_user_center_id", lookup_missing_once)

    user = service.get_or_create_user_shadow(user_center_id=CENTER_ID, username="tester")
    assert user.user_id == "user_winner"
    assert db.query(UserShadow).filter(UserShadow.user_center_id == CENTER_ID).count() == 1


def test_merge_keeps_earliest_row_and_repoints_its_chats(db, tmp_path):
    _add_shadow(db, "user_keep", BASE)
    _add_shadow_bypassing_constraint(db, "user_dup1", BASE + timedelta(milliseconds=1))
    _add_shadow_bypassing_constraint(db, "user_dup2", BASE + timedelta(milliseconds=2))
    db.add(ChatSession(chat_id="chat_on_dup", user_id="user_dup1", title="本机会话"))
    db.add(ChatSession(chat_id="chat_on_keep", user_id="user_keep", title="另一条"))
    db.commit()

    backup_dir = tmp_path / "backups"
    report = merge_duplicate_user_shadows(db.get_bind(), backup_dir=backup_dir)
    db.expire_all()

    assert report["groups"] == 1
    assert report["removed_user_ids"] == ["user_dup1", "user_dup2"]
    assert report["repointed"]["chat_sessions"] == 1

    remaining = db.query(UserShadow).filter(UserShadow.user_center_id == CENTER_ID).all()
    assert [row.user_id for row in remaining] == ["user_keep"]
    owners = {row.chat_id: row.user_id for row in db.query(ChatSession).all()}
    assert owners == {"chat_on_dup": "user_keep", "chat_on_keep": "user_keep"}

    backups = list(backup_dir.glob("users_shadow_merge_*.json"))
    assert len(backups) == 1
    payload = json.loads(backups[0].read_text(encoding="utf-8"))
    removed = payload["removed_rows"]["users_shadow"]
    assert {row["user_id"] for row in removed} == {"user_dup1", "user_dup2"}


def test_merge_moves_the_access_revision_and_a_no_op_does_not(db, tmp_path):
    """合并改了会话等的归属，运行中的智能体要在下一次工具调用时重新核对授权。"""
    from core.foundation.db.revisions.access_revision import read_revision

    _add_shadow(db, "user_keep", BASE)
    before = read_revision(db)
    report = merge_duplicate_user_shadows(db.get_bind(), backup_dir=tmp_path / "backups")
    db.expire_all()
    assert read_revision(db) == before
    assert report["groups"] == 0 and not (tmp_path / "backups").exists()

    _add_shadow_bypassing_constraint(db, "user_dup", BASE + timedelta(seconds=1))
    merge_duplicate_user_shadows(db.get_bind(), backup_dir=tmp_path / "backups")
    db.expire_all()
    assert read_revision(db) != before


def test_merge_rolls_back_when_the_backup_cannot_be_written(db, tmp_path):
    """备份写不下去就整体回滚——宁可留着重复，也不无备份地删用户行。"""
    _add_shadow(db, "user_keep", BASE)
    _add_shadow_bypassing_constraint(db, "user_dup", BASE + timedelta(milliseconds=1))

    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")  # mkdir 会失败

    with pytest.raises(OSError):
        merge_duplicate_user_shadows(db.get_bind(), backup_dir=blocked / "backups")
    db.expire_all()

    assert db.query(UserShadow).filter(UserShadow.user_center_id == CENTER_ID).count() == 2


def test_merge_drops_rows_that_would_collide_on_a_per_user_table(db, tmp_path):
    """每用户一行的表（如本地账号）改指会撞唯一键：保留行那份才是在用的。"""
    from core.foundation.db.models import LocalUser

    _add_shadow(db, "user_keep", BASE)
    _add_shadow_bypassing_constraint(db, "user_dup", BASE + timedelta(milliseconds=1))
    db.add(LocalUser(user_id="user_keep", password_hash="keep"))
    db.add(LocalUser(user_id="user_dup", password_hash="dup"))
    db.commit()

    report = merge_duplicate_user_shadows(db.get_bind(), backup_dir=tmp_path / "backups")
    db.expire_all()

    assert report["dropped"]["local_users"] == 1
    rows = db.query(LocalUser).all()
    assert [(row.user_id, row.password_hash) for row in rows] == [("user_keep", "keep")]
    # 被删的那一行必须在备份里，不只是 users_shadow。
    payload = json.loads(Path(report["backup_path"]).read_text(encoding="utf-8"))
    assert payload["removed_rows"]["local_users"][0]["password_hash"] == "dup"


@pytest.fixture(params=["sqlite", "postgresql"])
def duplicated(request, tmp_path):
    """两个库各跑一遍；PostgreSQL 上没改指的级联外键会真的把行删掉。"""
    from tests.postgres_support import engine_for

    with engine_for(request.param, tmp_path) as engine:
        Base.metadata.create_all(engine)
        session = sessionmaker(bind=engine)()
        _add_shadow(session, "user_keep", BASE)
        _add_shadow_bypassing_constraint(session, "user_dup", BASE + timedelta(milliseconds=1))
        yield session
        session.close()


def test_merge_keeps_everything_the_duplicate_owned(duplicated, tmp_path):
    """归属列不叫 user_id 的内容（项目、渠道机器人、私有技能、授权）也要跟着改指，一样不少。"""
    from core.foundation.db import models
    from core.foundation.db.models import AdminSkill, CatalogOverride, Project
    from integrations.channels.models import ChannelConnection

    organization = hasattr(models, "Team")  # 社区版没有团队和知识库授权

    db = duplicated
    db.add_all([
        Project(project_id="p_keep", name="同名", kind="personal", owner_user_id="user_keep"),
        Project(project_id="p_dup", name="同名", kind="personal", owner_user_id="user_dup"),
        Project(project_id="p_other", name="另一个", kind="personal", owner_user_id="user_dup"),
        ChannelConnection(channel_id="bot", owner_user_id="user_dup", channel_type="slack",
                          app_id="app", config={}),
        AdminSkill(skill_id="mine", skill_content="x", display_name="mine", description="d",
                   version="1", owner_user_id="user_dup", created_by="user_dup"),
        CatalogOverride(user_id="user_keep", kind="skill", item_id="a", enabled=True),
        *(CatalogOverride(user_id="user_dup", kind="skill", item_id=item, enabled=False)
          for item in ("a", "b", "c")),
    ])
    if organization:
        db.add(models.Team(team_id="team", name="team", owner_user_id="user_dup"))
        db.add(models.KBGrant(resource_id="kb", resource_type="local", principal_type="user", principal_id="user_dup"))
    db.commit()

    report = merge_duplicate_user_shadows(db.get_bind(), backup_dir=tmp_path / "backups")
    db.expire_all()

    projects = {row.project_id: (row.owner_user_id, row.name) for row in db.query(Project)}
    assert set(projects) == {"p_keep", "p_dup", "p_other"}
    assert {owner for owner, _ in projects.values()} == {"user_keep"}
    assert projects["p_other"][1] == "另一个"
    assert db.query(ChannelConnection).one().owner_user_id == "user_keep"
    skill = db.query(AdminSkill).one()
    assert (skill.owner_user_id, skill.created_by) == ("user_keep", "user_keep")
    if organization:
        assert db.query(models.Team).one().owner_user_id == "user_keep"
        assert db.query(models.KBGrant).one().principal_id == "user_keep"
    # 只有真正相撞的那一条设置以保留行为准，另外两条留下。
    settings = {row.item_id: (row.user_id, row.enabled) for row in db.query(CatalogOverride)}
    assert settings == {"a": ("user_keep", True), "b": ("user_keep", False), "c": ("user_keep", False)}
    assert report["dropped"] == {"catalog_overrides": 1}


def test_merge_renames_a_project_that_collides_by_name(duplicated, tmp_path):
    from core.foundation.db.models import Project

    db = duplicated
    db.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_projects_personal_name ON projects (owner_user_id, name) "
        "WHERE kind = 'personal' AND deleted_at IS NULL"))
    db.commit()
    db.add_all([
        Project(project_id="p_keep", name="同名", kind="personal", owner_user_id="user_keep"),
        Project(project_id="p_dup", name="同名", kind="personal", owner_user_id="user_dup"),
    ])
    db.commit()
    report = merge_duplicate_user_shadows(db.get_bind(), backup_dir=tmp_path / "backups")
    db.expire_all()
    names = {row.project_id: row.name for row in db.query(Project)}
    assert names == {"p_keep": "同名", "p_dup": "同名 (user_dup)"}
    assert report["renamed"] == {"projects": 1}


def test_merge_refuses_to_drop_a_row_that_still_owns_others(duplicated, tmp_path):
    """删掉一行会级联删掉下级数据时，备份只含这一行，所以整体不合并。"""
    from core.foundation.db.models import LocalUser

    db = duplicated
    db.add_all([LocalUser(user_id="user_keep", password_hash="a"), LocalUser(user_id="user_dup", password_hash="b")])
    db.commit()
    db.execute(text(
        "CREATE TABLE child (id INTEGER PRIMARY KEY, account VARCHAR(64), "
        "FOREIGN KEY(account) REFERENCES local_users (user_id) ON DELETE CASCADE)"))
    db.execute(text("INSERT INTO child (id, account) VALUES (1, 'user_dup')"))
    db.commit()
    with pytest.raises(RuntimeError, match="child"):
        merge_duplicate_user_shadows(db.get_bind(), backup_dir=tmp_path / "backups")
    db.expire_all()
    assert db.query(UserShadow).count() == 2
    db.execute(text("DROP TABLE child"))
    db.commit()


def test_backup_directory_is_the_mounted_storage_on_a_server(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from core.foundation.config import settings as config
    from core.foundation.db.upgrades.identity_dedup import default_backup_dir

    monkeypatch.setenv("HUGAGENT_HOME", str(tmp_path / "home"))
    for local, expected in ((True, tmp_path / "home" / "backups"), (False, tmp_path / "storage" / "migration-backups")):
        monkeypatch.setattr(config, "settings", SimpleNamespace(
            deploy=SimpleNamespace(is_local=local), storage=SimpleNamespace(root=tmp_path / "storage")))
        assert default_backup_dir() == expected
