"""Create, edit and resolve chat modes, including marketplace skill bindings."""
from __future__ import annotations

import logging
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.chat import mode_seed, mode_types, mode_validation
from core.chat.constants import RESERVED_SLUGS, SLUG_STANDARD, SLUG_TURBO
from core.db.constants import TOOL_SCOPE_ALL
from core.db.models.chat_mode import ChatMode
from core.infra.exceptions import BadRequestError, ResourceNotFoundError
from core.infra.time import utc_now
from core.llm import prompt_kinds

logger = logging.getLogger(__name__)

MARKET_PREFIX = "market:"


def _owner_or_global(col: Any, owner_user_id: Optional[str]) -> Any:
    return or_(col.is_(None), col == owner_user_id) if owner_user_id else col.is_(None)


class ChatModeService:
    def __init__(self, db: Session):
        self.db = db

    def _list(self, *conditions: Any) -> List[ChatMode]:
        return (
            self.db.query(ChatMode)
            .filter(ChatMode.deleted_at.is_(None), *conditions)
            .order_by(ChatMode.sort_order.asc(), ChatMode.created_at.asc())
            .all()
        )

    def list_for_user(self, user_id: Optional[str]) -> List[ChatMode]:
        """Return enabled official modes plus the user's own enabled private modes."""
        return self._list(_owner_or_global(ChatMode.owner_user_id, user_id), ChatMode.enabled.is_(True))

    def list_official(self) -> List[ChatMode]:
        """List all official modes (including disabled) for the admin console."""
        return self._list(ChatMode.owner_user_id.is_(None))

    def list_owned(self, user_id: str) -> List[ChatMode]:
        """List private modes owned by ``user_id``."""
        return self._list(ChatMode.owner_user_id == user_id)

    def resolve(self, slug: Optional[str], user_id: Optional[str]) -> mode_types.ChatModeSpec:
        """Resolve ``slug`` to a ``ChatModeSpec``, falling back to the standard mode."""
        wanted = (slug or "").strip()
        row = self._find_by_slug(wanted, user_id) if wanted and wanted != SLUG_STANDARD else None
        if row is None:
            if wanted and wanted != SLUG_STANDARD:
                logger.info("[chat_mode] slug=%s 不可用，回落标准模式", wanted)
            row = self._find_by_slug(SLUG_STANDARD, user_id)
        return self._spec_of(row) or mode_types.STANDARD_SPEC

    def _find_by_slug(self, slug: str, user_id: Optional[str]) -> Optional[ChatMode]:
        return (
            self.db.query(ChatMode)
            .filter(
                ChatMode.slug == slug,
                ChatMode.deleted_at.is_(None),
                ChatMode.enabled.is_(True),
                _owner_or_global(ChatMode.owner_user_id, user_id),
            )
            .order_by(ChatMode.owner_user_id.isnot(None).desc())
            .first()
        )

    @staticmethod
    def _spec_of(row: Optional[ChatMode]) -> Optional[mode_types.ChatModeSpec]:
        if row is None:
            return None
        return mode_types.ChatModeSpec(
            slug=row.slug,
            name=row.name,
            tool_scope=row.tool_scope or TOOL_SCOPE_ALL,
            mcp_server_ids=tuple(mode_validation.as_id_list(row.mcp_server_ids)),
            skill_ids=tuple(mode_validation.as_id_list(row.skill_ids)),
            plugin_ids=tuple(mode_validation.as_id_list(row.plugin_ids)),
            agent_ids=tuple(mode_validation.as_id_list(row.agent_ids)),
            manual_invoke_enabled=bool(row.manual_invoke_enabled),
            code_exec_enabled=bool(getattr(row, "code_exec_enabled", False)),
            max_iters=row.max_iters,
            default_effort=row.default_effort or "fast",
            effort_locked=bool(row.effort_locked),
            prompt_kind=row.prompt_kind,
            prompt_text=row.prompt_text,
        )

    def create(self, payload: Dict[str, Any], owner_user_id: Optional[str]) -> ChatMode:
        slug = mode_validation.normalize_slug(payload.get("slug"), payload.get("name"))
        if slug in RESERVED_SLUGS:
            raise BadRequestError(f"slug「{slug}」是内置模式保留字，请换一个")
        owner_cond = ChatMode.owner_user_id.is_(None) if owner_user_id is None else ChatMode.owner_user_id == owner_user_id
        if self.db.query(ChatMode).filter(ChatMode.slug == slug, owner_cond, ChatMode.deleted_at.is_(None)).first() is not None:
            raise BadRequestError(f"已存在同名模式「{slug}」")
        fields = mode_validation.writable_fields(payload, owner_user_id, creating=True)
        self._install_market_refs(fields, owner_user_id)
        row = ChatMode(id=f"mode_{uuid.uuid4().hex[:16]}", slug=slug, owner_user_id=owner_user_id, is_builtin=False, **fields)
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return row

    def update(self, mode_id: str, payload: Dict[str, Any], owner_user_id: Optional[str]) -> ChatMode:
        row = self._owned_row(mode_id, owner_user_id)
        fields = mode_validation.writable_fields(payload, owner_user_id, creating=False)
        self._install_market_refs(fields, owner_user_id)
        for key, value in fields.items():
            setattr(row, key, value)
        self.db.commit()
        self.db.refresh(row)
        return row

    def delete(self, mode_id: str, owner_user_id: Optional[str]) -> None:
        row = self._owned_row(mode_id, owner_user_id)
        if row.is_builtin:
            raise BadRequestError("内置模式不可删除，可以停用它")
        row.deleted_at = utc_now()
        self.db.commit()

    def _owned_row(self, mode_id: str, owner_user_id: Optional[str]) -> ChatMode:
        row = self.db.query(ChatMode).filter(ChatMode.id == mode_id, ChatMode.deleted_at.is_(None)).first()
        if row is None or row.owner_user_id != owner_user_id:
            raise ResourceNotFoundError("chat_mode", mode_id)
        return row

    def available_capabilities(self, owner_user_id: Optional[str]) -> Dict[str, Any]:
        """Full capability catalog (MCP, skills, plugins, sub-agents, and market items) for mode editing."""
        from core.capabilities.agents.edition import UserAgentService
        from core.db.models import AdminSkill

        svc = UserAgentService(self.db)
        resources = svc.list_available_resources(owner_user_id)

        plugin_component_skill_ids: set = set()
        try:
            from core.capabilities.plugins.management import builtin_plugin_component_ids
            from core.db.models import InstalledPlugin

            for prow in self.db.query(InstalledPlugin).filter(_owner_or_global(InstalledPlugin.owner_user_id, owner_user_id)).all():
                plugin_component_skill_ids.update(str(x) for x in ((prow.component_ids or {}).get("skills") or []))
            builtin_skill_ids, _ = builtin_plugin_component_ids()
            plugin_component_skill_ids.update(str(x) for x in builtin_skill_ids)
        except Exception:  # noqa: BLE001
            logger.debug("[chat_mode] 插件组件排除集读取失败", exc_info=True)

        installed_skill_ids = {str(item.get("id")) for item in (resources.get("skills") or []) if isinstance(item, dict)}
        skills = list(resources.get("skills") or [])
        try:
            listed = (
                AdminSkill.skill_id, AdminSkill.display_name, AdminSkill.description, AdminSkill.is_enabled,
            )
            for row in self.db.query(*listed).filter(_owner_or_global(AdminSkill.owner_user_id, owner_user_id)).all():
                if row.skill_id in installed_skill_ids or row.skill_id in plugin_component_skill_ids:
                    continue
                installed_skill_ids.add(row.skill_id)
                skills.append({
                    "id": row.skill_id,
                    "name": row.display_name,
                    "description": row.description or "",
                    "disabled_globally": not bool(row.is_enabled),
                })
        except Exception:  # noqa: BLE001
            logger.debug("[chat_mode] 全量技能清单读取失败，退回可用清单", exc_info=True)

        agents: List[Dict[str, Any]] = []
        try:
            rows = list(svc.list_admin()) + (list(svc.list_for_user(owner_user_id)) if owner_user_id else [])
            seen: set = set()
            for a in rows:
                aid = str(a.get("agent_id") or "")
                if aid and aid not in seen:
                    seen.add(aid)
                    agents.append({"id": aid, "name": a.get("name") or aid, "description": a.get("description") or ""})
        except Exception:  # noqa: BLE001
            logger.debug("[chat_mode] 子智能体清单读取失败", exc_info=True)

        market_skills, market_agents, market_plugins = self._market_options(
            owner_user_id, installed_skill_ids, {a["id"] for a in agents},
        )
        kinds: List[Dict[str, Any]] = []
        if owner_user_id is None:
            try:
                kinds = prompt_kinds.all_kinds(self.db)
            except Exception:  # noqa: BLE001
                logger.debug("[chat_mode] 提示词 kind 清单读取失败", exc_info=True)

        return {
            "prompt_kinds": kinds,
            "mcp": resources.get("mcp_servers") or [],
            "skills": skills,
            "plugins": resources.get("plugins") or [],
            "agents": agents,
            "market_skills": market_skills,
            "market_agents": market_agents,
            "market_plugins": market_plugins,
        }

    def _market_gate(self, owner_user_id: Optional[str]) -> Callable[[str, str], bool]:
        """Return ``allowed(kind, slug)`` for market items a mode may install."""
        from features.marketplace.install_permission import market_install_gate

        try:
            gate = market_install_gate(self.db, owner_user_id)
        except Exception:  # noqa: BLE001
            logger.warning("[chat_mode] 市场权限读取失败，私有模式不提供市场项", exc_info=True)
            return lambda kind, slug: False

        def allowed(kind: str, slug: str) -> bool:
            try:
                return gate(kind, slug)
            except Exception:  # noqa: BLE001
                return False

        return allowed

    def _collect_market(
        self,
        label: str,
        loader: Callable[[], Any],
        skip: Callable[[Dict[str, Any], str], bool],
        name_keys: Tuple[str, ...],
        desc_keys: Tuple[str, ...],
    ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        try:
            for item in loader() or []:
                slug = str(item.get("slug") or "")
                if not slug or item.get("market_enabled") is False or skip(item, slug):
                    continue
                name = next((item.get(k) for k in name_keys if item.get(k)), slug)
                desc = next((item.get(k) for k in desc_keys if item.get(k)), "")
                out.append({"id": f"{MARKET_PREFIX}{slug}", "name": name, "description": desc, "source": "market"})
        except Exception:  # noqa: BLE001
            logger.debug("[chat_mode] %s市场清单读取失败", label, exc_info=True)
        return out

    def _market_options(
        self, owner_user_id: Optional[str], installed_skill_ids: set, installed_agent_ids: set
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
        from core.harness.registry.marketplace_catalog import marketplace_catalog

        skills = self._collect_market(
            "技能", lambda: marketplace_catalog().list_marketplace_skills(self.db),
            lambda it, s: bool(it.get("builtin")) or s in installed_skill_ids,
            ("display_name",), ("summary",),
        )
        agents = self._collect_market(
            "子智能体", lambda: marketplace_catalog().list_marketplace_agents(self.db),
            lambda _it, _s: False, ("display_name", "name"), ("summary", "description"),
        )
        plugins = self._collect_market(
            "插件", lambda: marketplace_catalog().list_plugins(self.db, None),
            lambda it, _s: bool(it.get("installed")) or bool(it.get("required_secrets")),
            ("name",), ("description", "summary"),
        )
        allowed = self._market_gate(owner_user_id)
        keep = lambda kind, rows: [r for r in rows if allowed(kind, r["id"][len(MARKET_PREFIX):])]  # noqa: E731
        return keep("skill", skills), keep("agent", agents), keep("plugin", plugins)

    def _install_market_refs(self, out: Dict[str, Any], owner_user_id: Optional[str]) -> None:
        """Install referenced ``market:<slug>`` items in-place and substitute their installed IDs."""
        allowed = self._market_gate(owner_user_id)
        for key, kind in (("skill_ids", "skill"), ("agent_ids", "agent"), ("plugin_ids", "plugin")):
            ids = out.get(key)
            if not isinstance(ids, list) or not any(str(i).startswith(MARKET_PREFIX) for i in ids):
                continue
            resolved: List[str] = []
            for raw in ids:
                sid = str(raw)
                if not sid.startswith(MARKET_PREFIX):
                    resolved.append(sid)
                    continue
                slug = sid[len(MARKET_PREFIX):]
                if not allowed(kind, slug):
                    logger.warning("[chat_mode] 用户 %s 无权安装市场项 %s，已跳过", owner_user_id, sid)
                    continue
                try:
                    new_id = self._install_one_market_item(kind, slug, owner_user_id)
                    if new_id:
                        resolved.append(new_id)
                    else:
                        logger.warning("[chat_mode] 市场项 %s 安装后没拿到 id，跳过", sid)
                except Exception:  # noqa: BLE001
                    logger.warning("[chat_mode] 市场项 %s 安装失败，已跳过", sid, exc_info=True)
            out[key] = list(dict.fromkeys(resolved))

    def _install_one_market_item(self, kind: str, slug: str, owner_user_id: Optional[str]) -> str:
        if kind == "plugin":
            from core.capabilities.plugins.management import install_plugin

            return str(install_plugin(self.db, slug, owner_user_id=owner_user_id).get("install_id") or "")
        from core.harness.registry.marketplace_catalog import marketplace_catalog

        cat = marketplace_catalog()
        if kind == "skill":
            res = cat.install_marketplace_skill(self.db, slug, owner_user_id=owner_user_id)
            return str(res.get("skill_id") or res.get("id") or "")
        res = cat.install_marketplace_agent(self.db, slug, owner_user_id=owner_user_id)
        return str(res.get("agent_id") or res.get("id") or "")

    def ensure_builtins(self) -> None:
        """Idempotently seed the built-in standard and turbo modes."""
        existing = self._official_slugs()
        if {SLUG_STANDARD, SLUG_TURBO} <= existing:
            return
        try:
            with self.db.begin_nested():
                self._add_missing_builtins(existing)
        except IntegrityError:
            # Another first visitor seeded them in the meantime.
            if not {SLUG_STANDARD, SLUG_TURBO} <= self._official_slugs():
                raise
        self.db.commit()

    def _official_slugs(self) -> set[str]:
        return {
            slug
            for (slug,) in self.db.query(ChatMode.slug)
            .filter(ChatMode.owner_user_id.is_(None), ChatMode.deleted_at.is_(None))
            .all()
        }

    def _add_missing_builtins(self, existing: set[str]) -> None:
        if SLUG_STANDARD not in existing:
            self.db.add(ChatMode(
                id="mode_builtin_standard", slug=SLUG_STANDARD, name="标准模式",
                description="完整工具、技能与插件，思考强度可调，适合大部分任务",
                owner_user_id=None, is_builtin=True, enabled=True, sort_order=10,
                tool_scope=TOOL_SCOPE_ALL, mcp_server_ids=[], skill_ids=[], plugin_ids=[], agent_ids=[],
                manual_invoke_enabled=True, code_exec_enabled=True,
                max_iters=None, default_effort="fast", effort_locked=False, prompt_kind=None,
            ))
        if SLUG_TURBO not in existing:
            self.db.add(ChatMode(**mode_seed.turbo_seed_fields()))
