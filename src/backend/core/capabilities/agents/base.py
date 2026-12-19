"""CRUD, versioning and permission checks for user-defined agents."""

from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from core.capabilities.agents import available_resources, version_history
from core.capabilities.constants import DEFAULT_AGENT_VERSION, VERSIONED_FIELDS
from core.db.models import UserAgent
from core.db.repository import AuditLogRepository, UserAgentRepository
from core.harness.registry.build_governance import ensure_ontology_build_valid

logger = logging.getLogger(__name__)

MAX_USER_AGENTS = 20
MAX_CHANGE_HISTORY = 30
NON_VERSIONED_FIELDS = {"is_enabled"}
EDITABLE_WITHOUT_BUILD = frozenset({"is_enabled", "name"})


def desktop_store() -> bool:
    from core.harness.registry.run_capabilities import has_run_capabilities

    return has_run_capabilities()


def edit_needs_build_permission(db: Session, user_id: str, data: Dict[str, Any]) -> bool:
    if not set(data) - EDITABLE_WITHOUT_BUILD:
        return False
    from core.auth.capabilities import resolve_user_capabilities

    return not resolve_user_capabilities(db, str(user_id)).get("can_add_agent")


def require_edit_permission(db: Session, user_id: str, data: Dict[str, Any]) -> None:
    from core.infra.exceptions import AccessDeniedError

    if edit_needs_build_permission(db, user_id, data):
        raise AccessDeniedError(
            message="管理员未开放自建子智能体功能：只能开关或重命名已有的子智能体",
            reason="can_add_agent_disabled",
        )


class UserAgentBaseService:
    """Service for user agent CRUD and permission checks."""

    def __init__(self, db: Session):
        self.db = db
        self.repo = UserAgentRepository(db)

    def list_for_user(self, user_id: str) -> List[Dict[str, Any]]:
        rows = self._apply_user_switches([self._serialize(a) for a in self.repo.list_for_user(user_id)], user_id)
        if desktop_store():
            from core.harness.registry.local_publication import local_publication

            return local_publication().merge_visible_agents(user_id, rows)
        return rows

    def list_admin(self) -> List[Dict[str, Any]]:
        return [self._serialize(a) for a in self.repo.list_admin()]

    def _require_agent(self, agent_id: str) -> UserAgent:
        agent = self.repo.get_by_id(agent_id)
        if not agent:
            raise LookupError(f"Agent {agent_id} not found")
        return agent

    def get_by_id(self, agent_id: str, user_id: Optional[str] = None) -> Dict[str, Any]:
        agent = self.repo.get_by_id(agent_id)
        if not agent:
            if (stored := self._stored_account_agent(agent_id, user_id)) is not None:
                return stored.to_serialized()
            raise LookupError(f"Agent {agent_id} not found")
        if user_id and not self._is_accessible(agent, user_id):
            raise PermissionError("No access to this agent")
        row = self._serialize(agent)
        return self._apply_user_switches([row], user_id)[0] if user_id else row

    def _apply_user_switches(self, rows: List[Dict[str, Any]], user_id: str) -> List[Dict[str, Any]]:
        if not any(row.get("owner_type") == "admin" for row in rows):
            return rows
        from core.auth.users import UserService

        disabled = UserService(self.db).get_disabled_admin_subagent_ids(str(user_id))
        for row in rows:
            if row.get("owner_type") == "admin" and row.get("agent_id") in disabled:
                row["is_enabled"] = False
        return rows

    def set_admin_agent_enabled_for_user(self, agent_id: str, user_id: str, enabled: bool) -> Dict[str, Any]:
        agent = self.repo.get_by_id(agent_id)
        if not agent or agent.owner_type != "admin" or not self._is_accessible(agent, user_id):
            raise LookupError(f"Admin agent {agent_id} not found")
        from core.auth.users import UserService

        UserService(self.db).set_admin_subagent_enabled(str(user_id), agent_id, enabled)
        return self.get_by_id(agent_id, user_id=user_id)

    def get_raw_by_id(self, agent_id: str, user_id: Optional[str] = None) -> UserAgent:
        agent = self.repo.get_by_id(agent_id)
        if not agent:
            if (stored := self._stored_account_agent(agent_id, user_id)) is not None:
                return stored  # type: ignore[return-value]
            raise LookupError(f"Agent {agent_id} not found")
        if user_id and not self._is_accessible(agent, user_id):
            raise PermissionError("No access to this agent")
        return agent

    @staticmethod
    def _stored_account_agent(agent_id: str, user_id: Optional[str] = None):
        if not desktop_store():
            return None
        from core.harness.registry.execution_account import account_authorized_for
        from core.harness.registry.local_publication import local_publication

        return local_publication().account_agent_definition(agent_id) if account_authorized_for(user_id) else None

    def _project_to_store(self, agent: UserAgent) -> None:
        if desktop_store():
            from core.harness.registry.local_publication import local_publication

            local_publication().publish_local_agent(self._serialize(agent))

    @staticmethod
    def _remove_from_store(agent_id: str) -> None:
        if desktop_store():
            from core.harness.registry.local_publication import local_publication

            local_publication().remove_local_agent(agent_id)

    def _validate_build(self, data: Dict[str, Any], ontology_tags: List[str], agent: Optional[UserAgent] = None) -> None:
        get = (lambda k: data.get(k, getattr(agent, k))) if agent is not None else data.get
        ensure_ontology_build_valid(
            self.db, asset_type="subagent",
            name=str(get("name") or ""), description=str(get("description") or ""),
            instructions=str(get("system_prompt") or ""),
            mcp_server_ids=list(get("mcp_server_ids") or []),
            skill_ids=list(get("skill_ids") or []),
            plugin_ids=list(get("plugin_ids") or []),
            ontology_tags=ontology_tags,
        )

    def create(
        self,
        user_id: Optional[str],
        operator_name: Optional[str],
        owner_type: str,
        data: Dict[str, Any],
        scope_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        data = dict(data)
        incoming_extra = dict(data.get("extra_config") or {})
        ontology_tags = list(data.pop("ontology_tags", incoming_extra.get("ontology_tags") or []) or [])
        incoming_extra["ontology_tags"] = ontology_tags
        data["extra_config"] = incoming_extra
        self._validate_build(data, ontology_tags)
        self._validate_create_scope(user_id, owner_type, scope_id)

        agent_id = f"ua_{uuid.uuid4().hex[:16]}"
        creation_history = [{
            "version": DEFAULT_AGENT_VERSION, "timestamp": self._now_iso(),
            "content": "创建了子智能体", "operator_name": operator_name or user_id or "未知用户", "details": [],
        }]
        extra_config = self._merge_extra_config(
            current_extra=None, incoming_extra=incoming_extra,
            version=DEFAULT_AGENT_VERSION, change_history=creation_history,
        )
        record = {
            "agent_id": agent_id, "owner_type": owner_type,
            **self._owner_fields(user_id, owner_type, scope_id),
            "created_by": user_id, **data, "extra_config": extra_config,
        }
        agent = self.repo.create(record)
        self._project_to_store(agent)
        self._audit(user_id, "agent.create", agent_id, {"owner_type": owner_type, "name": data.get("name")})
        return self._serialize(agent)

    def update(
        self,
        agent_id: str,
        user_id: Optional[str],
        operator_name: Optional[str],
        owner_type: str,
        data: Dict[str, Any],
    ) -> Dict[str, Any]:
        agent = self._require_agent(agent_id)
        self._check_ownership(agent, user_id, owner_type)

        data = dict(data)
        current_extra, incoming_extra = dict(agent.extra_config or {}), dict(data.get("extra_config") or {})
        ontology_tags = list(
            data.pop("ontology_tags", incoming_extra.get("ontology_tags", current_extra.get("ontology_tags") or [])) or []
        )
        incoming_extra["ontology_tags"] = ontology_tags
        if "extra_config" in data or ontology_tags != list(current_extra.get("ontology_tags") or []):
            data["extra_config"] = incoming_extra
        self._validate_build(data, ontology_tags, agent=agent)

        changed_fields = self._collect_changed_fields(agent, data)
        versioned_fields = [f for f in changed_fields if f not in NON_VERSIONED_FIELDS]
        changed_labels = [VERSIONED_FIELDS[f] for f in changed_fields]
        next_version = self._read_version(current_extra)
        change_history = self._read_change_history(current_extra)

        if changed_labels:
            change_summary = self._build_change_summary(changed_fields, data)
            change_details = self._build_change_details(agent, changed_fields, data)
            if versioned_fields:
                next_version = self._increment_version(next_version)
            change_history.append({
                "version": next_version, "timestamp": self._now_iso(),
                "content": change_summary, "operator_name": operator_name or user_id or "未知用户",
                "details": change_details,
            })
            change_history = change_history[-MAX_CHANGE_HISTORY:]

        payload = {
            **data,
            "extra_config": self._merge_extra_config(
                current_extra=current_extra, incoming_extra=incoming_extra,
                version=next_version, change_history=change_history,
            ),
        }
        agent = self.repo.update(agent_id, payload)
        self._project_to_store(agent)
        audit_details: Dict[str, Any] = {"fields": list(data.keys())}
        if changed_labels:
            audit_details.update({"change_summary": change_summary, "version": next_version})
        self._audit(user_id, "agent.update", agent_id, audit_details)
        return self._serialize(agent)

    def delete(self, agent_id: str, user_id: Optional[str], owner_type: str) -> bool:
        agent = self._require_agent(agent_id)
        self._check_ownership(agent, user_id, owner_type)
        ok = self.repo.delete(agent_id)
        if ok:
            self._remove_from_store(agent_id)
        self._audit(user_id, "agent.delete", agent_id)
        return ok

    def toggle_enabled(self, agent_id: str) -> Dict[str, Any]:
        agent = self._require_agent(agent_id)
        agent = self.repo.update(agent_id, {"is_enabled": not agent.is_enabled})
        self._project_to_store(agent)
        return self._serialize(agent)

    def list_available_resources(self, owner_user_id: Optional[str] = None) -> Dict[str, Any]:
        return available_resources.list_available_resources(self, owner_user_id)

    def _ontology_tag_options(self) -> List[Dict[str, Any]]:
        from core.harness.registry.build_governance import list_asset_tag_options

        return list_asset_tag_options(self.db, "subagent")

    def _validate_create_scope(self, user_id: Optional[str], owner_type: str, scope_id: Optional[str]) -> None:
        if owner_type == "user":
            if not user_id:
                raise ValueError("user_id required for user agents")
            if self.repo.count_user_agents(user_id) >= MAX_USER_AGENTS:
                raise ValueError(f"Maximum {MAX_USER_AGENTS} agents per user reached")
            return
        if owner_type != "admin":
            raise ValueError(f"Unsupported agent owner type: {owner_type}")

    @staticmethod
    def _owner_fields(user_id: Optional[str], owner_type: str, scope_id: Optional[str]) -> Dict[str, Any]:
        return {"user_id": user_id if owner_type == "user" else None}

    def _is_accessible(self, agent: UserAgent, user_id: str) -> bool:
        return (agent.owner_type == "admin" and agent.is_enabled) or (agent.owner_type == "user" and agent.user_id == user_id)

    def _check_ownership(self, agent: UserAgent, user_id: Optional[str], owner_type: str) -> None:
        if owner_type == "admin":
            if agent.owner_type != "admin":
                raise PermissionError("Admin can only modify admin agents")
            return
        if not (agent.owner_type == "user" and agent.user_id == user_id):
            raise PermissionError("You can only modify your own agents")

    @classmethod
    def _serialize(cls, agent: UserAgent) -> Dict[str, Any]:
        extra = agent.extra_config or {}
        return {
            "agent_id": agent.agent_id, "owner_type": agent.owner_type, "user_id": agent.user_id,
            **cls._serialize_scope(agent),
            "name": agent.name, "avatar": agent.avatar, "description": agent.description,
            "system_prompt": agent.system_prompt, "welcome_message": agent.welcome_message,
            "suggested_questions": agent.suggested_questions or [],
            "mcp_server_ids": agent.mcp_server_ids or [], "skill_ids": agent.skill_ids or [],
            "plugin_ids": agent.plugin_ids or [], "kb_ids": agent.kb_ids or [],
            "model_provider_id": agent.model_provider_id,
            "temperature": float(agent.temperature) if agent.temperature is not None else None,
            "max_tokens": agent.max_tokens, "max_iters": agent.max_iters, "timeout": agent.timeout,
            "is_enabled": agent.is_enabled, "sort_order": agent.sort_order,
            "source_market_slug": agent.source_market_slug,
            "ontology_tags": list(extra.get("ontology_tags") or []), "extra_config": extra,
            "version": cls._read_version(extra), "change_history": cls._read_change_history(extra),
            "created_at": agent.created_at.isoformat() if agent.created_at else None,
            "updated_at": agent.updated_at.isoformat() if agent.updated_at else None,
            "created_by": agent.created_by,
        }

    @staticmethod
    def _serialize_scope(agent: UserAgent) -> Dict[str, Any]:
        return {}

    def _audit(self, user_id: Optional[str], action: str, resource_id: str, details: Dict = None) -> None:
        try:
            AuditLogRepository(self.db).create({
                "user_id": user_id, "action": action, "resource_type": "user_agent",
                "resource_id": resource_id, "details": details or {}, "status": "success",
            })
        except Exception as exc:
            logger.warning("Audit log failed: %s", exc)

    _normalize_value = staticmethod(version_history.normalize_value)
    _now_iso = staticmethod(version_history.now_iso)
    _collect_changed_fields = classmethod(version_history.collect_changed_fields)
    _build_change_summary = staticmethod(version_history.build_change_summary)
    _build_change_details = classmethod(version_history.build_change_details)
    _stringify_detail_value = staticmethod(version_history.stringify_detail_value)
    _normalize_change_details = staticmethod(version_history.normalize_change_details)
    _normalize_version = staticmethod(version_history.normalize_version)
    _merge_extra_config = staticmethod(version_history.merge_extra_config)

    @staticmethod
    def _read_version(extra_config: Optional[Dict[str, Any]]) -> str:
        return version_history.read_version(UserAgentBaseService, extra_config)

    @staticmethod
    def _read_change_history(extra_config: Optional[Dict[str, Any]]) -> List[Dict[str, str]]:
        return version_history.read_change_history(UserAgentBaseService, extra_config)

    @staticmethod
    def _increment_version(version: str) -> str:
        return version_history.increment_version(UserAgentBaseService, version)
