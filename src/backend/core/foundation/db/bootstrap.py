"""Create or reconcile the database schema at startup.

Servers of the enterprise edition migrate with Alembic; the community edition and every
SQLite database are brought up to date here.
"""

import logging
import os
from pathlib import Path

from core.foundation.config.settings import settings
from core.foundation.db import models  # noqa: F401  registers every table
from core.foundation.db.edition import ce_reconcile_schema
from core.foundation.db.engine import Base, engine
from core.foundation.db.upgrades.audio_model_upgrade import reconcile_audio_model_type
from core.foundation.db.upgrades.batch_retirement import retire_batch_execution
from core.foundation.db.upgrades.data_repair import run_data_repairs_once
from core.foundation.db.upgrades.identity_dedup import merge_duplicate_user_shadows
from core.foundation.db.upgrades.local_personal_file_upgrade import (
    reconcile_local_personal_filenames,
)
from core.foundation.db.upgrades.local_personal_inbox_upgrade import reconcile_local_personal_inbox
from core.foundation.db.upgrades.local_schema_upgrade import (
    reconcile_local_chat_sequences,
    reconcile_local_task_numbers,
)
from core.foundation.db.upgrades.prompt_pool_upgrade import move_prompt_pool_to_rows
from core.foundation.db.upgrades.read_state_seed import seed_read_states
from core.foundation.db.upgrades.resource_owner_upgrade import reconcile_resource_owners
from core.foundation.db.upgrades.site_storage_retirement import retire_site_storage
from core.foundation.db.upgrades.skill_versions_upgrade import (
    ensure_schema,
    seed_initial_skill_versions,
)
from sqlalchemy import inspect

logger = logging.getLogger(__name__)


def _merge_duplicate_identities() -> None:
    """合并历史遗留的重复影子用户。

    桌面本机库没有 alembic，只能挂在启动上；必须跑在调和器建索引之前，因为还有重复行时
    ``users_shadow.user_center_id`` 的唯一索引建不起来。这一步永远不能拦住启动：合并失败就
    带着重复继续跑，索引随后被跳过，下次启动再试。
    """
    try:
        report = merge_duplicate_user_shadows(engine)
        if report.get("groups"):
            logger.warning("Duplicate user shadows merged: %s", report)
    except Exception as error:  # noqa: BLE001 - 启动路径，任何失败都只记录
        logger.error("Duplicate user shadow merge failed, leaving rows untouched: %s", error)


# What ``init_db`` last reconciled in this process: ``hugagent serve`` reconciles before
# importing the app, whose lifespan would otherwise do the very same schema again.
_reconciled_schema: tuple | None = None


def _schema_fingerprint() -> tuple:
    from core.foundation.harness.registry.extension_points import registration_state

    return (
        str(engine.url),
        tuple(sorted(Base.metadata.tables)),
        tuple(registration_state().schema_callbacks),
    )


def remember_reconciled_schema() -> None:
    """Record that ``init_db`` just completed for the current models and schema hooks."""
    global _reconciled_schema
    _reconciled_schema = _schema_fingerprint()


def schema_already_reconciled() -> bool:
    """True when this process already reconciled exactly this schema (no new models or hooks)."""
    return _reconciled_schema is not None and _reconciled_schema == _schema_fingerprint()


def init_db():
    """Initialize or reconcile the database schema for the active edition."""
    # SQLite schemas are evolved here rather than by Alembic. When this run creates the
    # chat read-position table, seed it the way the chatread01 migration does.
    sqlite = engine.dialect.name == "sqlite"
    tables = set(inspect(engine).get_table_names()) if sqlite else set()
    if "batch_plans" in tables:
        with engine.begin() as connection:
            retire_batch_execution(connection)
    if settings.deploy.is_local and sqlite:
        _upgrade_local_tables()
    _create_schema()
    if sqlite:
        _repair_sqlite_data()
    if "chat_sessions" in tables and "chat_read_states" not in tables:
        with engine.begin() as connection:
            seeded = seed_read_states(connection)
        logger.info("Chat read positions seeded for %d existing chats", seeded)


def _upgrade_local_tables() -> None:
    """What a desktop database needs before missing tables and columns are added."""
    from core.foundation.harness.registry.extension_points import initialize_local_schema

    reconcile_audio_model_type(engine)
    reconcile_resource_owners(engine)
    directory = settings.storage.root / "migration-backups"
    directory = Path(os.getenv("SITE_STORAGE_BACKUP_DIR", str(directory)))
    retire_site_storage(engine, directory)
    initialize_local_schema()


def _create_schema() -> None:
    if settings.edition.edition == "ce":
        from core.foundation.db.upgrades.ontology_retirement import has_ontology_data, retire_ontology

        # Local SQLite has no Alembic: retire ontology data here (ce_0035 elsewhere).
        with engine.begin() as connection:
            if has_ontology_data(connection):
                logger.info("Ontology data retired: %s", retire_ontology(connection))
        if settings.deploy.is_local:
            _repair_local_rows()
        report = ce_reconcile_schema(engine)
        if any(report.values()):
            logger.info("CE database schema reconciled: %s", report)
        if not settings.deploy.is_local:
            return
        # Needs the router columns the reconciler just added (ce_0037's data half).
        inbox_report = reconcile_local_personal_inbox(engine)
        if any(inbox_report.values()):
            logger.info("Local personal inbox reconciled: %s", inbox_report)
        # 本机库再补一次全量 create_all：EE 风格树（如 HugAgentOS）在 CE 运行时下仍会触达团队等
        # EE 查询，空表让其返回空结果而不是 "no such table"。表集合由 core.foundation.db.models 门面决定
        # （CE overlay 只导出社区模型），共享引擎不得直接依赖 edition_ee 包。
    Base.metadata.create_all(bind=engine)


def _repair_local_rows() -> None:
    """本机库的数据修复都在这里，且都排在 schema 调和之前。"""
    _merge_duplicate_identities()
    file_report = reconcile_local_personal_filenames(engine)
    if file_report["renamed"]:
        logger.info("Local historical personal filenames repaired: %s", file_report)
    local_report = reconcile_local_chat_sequences(engine)
    if any(local_report.values()):
        logger.info("Local database compatibility schema reconciled: %s", local_report)
    task_report = reconcile_local_task_numbers(engine)
    if any(task_report.values()):
        logger.info("Local task numbers reconciled: %s", task_report)


def _repair_sqlite_data() -> None:
    """SQLite skips alembic, so data copies that ship as migrations run here once."""
    with engine.begin() as connection:
        if run_data_repairs_once(connection):
            logger.info("One-time data repairs applied")
    with engine.begin() as connection:
        moved = move_prompt_pool_to_rows(connection)
    if moved:
        logger.info("Prompt version pool moved to row storage: %d versions", moved)
    with engine.begin() as connection:
        ensure_schema(connection)
        seeded = seed_initial_skill_versions(connection)
    if seeded:
        logger.info("Skill version history started for %d skills", seeded)
