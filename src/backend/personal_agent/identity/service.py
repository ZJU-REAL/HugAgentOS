"""Owner-scoped identity operations."""
from personal_agent.identity import capabilities
from personal_agent.constants import (
    APPROVAL_MODES, CAPABILITY_SELECTION_KEYS, DEFAULTS_VERSION, DEFAULT_CONCURRENCY, DEFAULT_NAME,
    MAX_CONCURRENCY, NAME_MAX_CHARS,
)
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
import uuid

from core.foundation.db.models import ChatSession

from personal_agent.models import PersonalAgent
from personal_agent.identity.config import update_config, validate_avatar

class IdentityService:
    def __init__(self, context):
        self.db, self.user_id = context.db, context.user_id

    def agent(self):
        return self.db.scalar(select(PersonalAgent).where(PersonalAgent.user_id == self.user_id))

    def ensure(self):
        row = self.agent()
        if row is None:
            # Catalog reads can seed system configuration through another DB
            # session. Finish them before taking SQLite's identity write lock.
            defaults = capabilities.default_capabilities(self.db, self.user_id)
            ident = uuid.uuid4().hex
            chat_id = "pa_chat_" + ident
            self.db.add(ChatSession(chat_id=chat_id, user_id=self.user_id, title=DEFAULT_NAME, extra_data={"personal_agent": True}))
            self.db.flush()
            row = PersonalAgent(id="pa_" + ident, user_id=self.user_id, chat_id=chat_id,
                                sandbox_session_id="pa_box_" + ident, config={"name": DEFAULT_NAME, "concurrency": DEFAULT_CONCURRENCY, "email_enabled": True,
                                **{key: value or [] for key, value in defaults.items()}, "defaults_version": DEFAULTS_VERSION})
            self.db.add(row)
            try:
                self.db.commit()
            except IntegrityError:
                self.db.rollback()
                row = self.agent()
                if row is None: raise
        elif (row.config or {}).get("defaults_version", 1) < DEFAULTS_VERSION:
            # Upgrade older identities once. A later user choice is never overwritten.
            # What is read is read before the row is locked; the lock keeps what other writers of the config add.
            old = row.config or {}
            name = None if "name" in old else self._legacy_name(row.id)
            defaults = {} if "capability_selection" in old else capabilities.default_capabilities(self.db, self.user_id)

            def upgrade(config):
                if config.get("defaults_version", 1) >= DEFAULTS_VERSION: return None
                if config.get("defaults_version", 1) < 4:
                    # Connectors are on by default; email still needs a connected account and approval to send.
                    config.update(email_enabled=True)
                if "capability_selection" not in config:
                    config.update({key: value for key, value in defaults.items() if value is not None})
                config["defaults_version"] = DEFAULTS_VERSION
                return config.setdefault("name", name) if name else None

            from personal_agent.scheduling.schedules import update_timed
            named = update_timed(self.db, self.user_id, upgrade)
            row = self.agent()
            if named: self._rename(row.id, named)
        self._schedule_proactive(row)
        self._sync_capabilities(row)
        from personal_agent import capability_sync
        capability_sync.check_builtins(row.id, self.user_id)
        return self.view(row)

    def _schedule_proactive(self, row):
        """Proactive checks are on for every agent: a new agent is scheduled for them here, and so is one
        that could not be before (paused, no permission, outside the rollout). There is no periodic scan
        for unscheduled agents; the ones nobody opens are seeded when the process starts (heartbeat.seed_all)."""
        from personal_agent.scheduling import heartbeat
        try:
            if heartbeat.seed_if_new(self.db, row): self.db.refresh(row)
        except Exception:  # noqa: BLE001 - scheduling the checks never stops the agent from being used
            self.db.rollback()

    def _sync_capabilities(self, row):
        try:
            available = capabilities.available_capabilities(self.db, self.user_id)
        except ValueError:
            return
        current = dict(row.config or {})
        capabilities.reconcile(current, available)
        if current == (row.config or {}): return
        update_config(self.db, self.user_id, lambda config: capabilities.reconcile(config, available))
        self.db.refresh(row)
        # A bound skill or plugin was revoked or came back: the workspace copy follows, off this request.
        from personal_agent import capability_sync
        capability_sync.request(self.user_id)

    def capability_options(self):
        from personal_agent.skills import builtin_skills
        return {**capabilities.available_capabilities(self.db, self.user_id),
                "builtin_skills": [{key: skill[key] for key in ("id", "name", "description")} for skill in builtin_skills()]}

    @staticmethod
    def _legacy_name(ident):
        """An unnamed agent keeps a name it gave itself in IDENTITY.md; the old placeholder becomes Hugo."""
        from personal_agent.workspace.files import WorkspaceUnavailable, read_text
        from personal_agent.workspace.persona import identity_name
        try: name = identity_name(read_text(ident, "IDENTITY.md"))
        except WorkspaceUnavailable: name = None
        return name if name and name != "Personal Agent" and len(name) <= NAME_MAX_CHARS else DEFAULT_NAME

    def view(self, row=None):
        row = row or self.agent()
        if row is None: return None
        return {"id": row.id, "chat_id": row.chat_id, "status": row.status,
                "computer_status": row.computer_status, "generation": row.generation,
                "config": {"thinking_effort": "fast", **(row.config or {})}}

    def configure(self, patch):
        self.ensure()
        allowed = {"concurrency", "email_enabled", "timezone", "name", "avatar", "heartbeat", "dreaming", "model_provider_id", "thinking_effort", "approval_mode", "skill_ids", "mcp_ids", "plugin_ids"}
        if set(patch) - allowed: raise ValueError("Unknown Personal Agent setting")
        if "approval_mode" in patch and patch["approval_mode"] not in APPROVAL_MODES: raise ValueError("Unknown approval mode")
        if "concurrency" in patch and (type(patch["concurrency"]) is not int or not 1 <= patch["concurrency"] <= MAX_CONCURRENCY):
            raise ValueError("Concurrency must be from 1 to " + str(MAX_CONCURRENCY))
        if "timezone" in patch:
            from personal_agent.scheduling.schedules import zone
            zone(patch["timezone"])
        if "name" in patch and (not isinstance(patch["name"], str) or not 1 <= len(patch["name"].strip()) <= NAME_MAX_CHARS):
            raise ValueError("Name must contain 1 to " + str(NAME_MAX_CHARS) + " characters")
        if "name" in patch: patch["name"] = patch["name"].strip()
        if "avatar" in patch: validate_avatar(patch["avatar"])
        if "thinking_effort" in patch and patch["thinking_effort"] not in {"fast", "low", "medium", "high", "xhigh", "max"}:
            raise ValueError("Invalid thinking effort")
        if "model_provider_id" in patch:
            # Empty means the platform default model.
            patch["model_provider_id"] = self._permitted_model(patch["model_provider_id"])
        choices = {key: patch.pop(key) for key in CAPABILITY_SELECTION_KEYS if key in patch}
        available = self.capability_options() if choices else None
        beat = patch.pop("heartbeat", None)
        dream = patch.pop("dreaming", None)
        if isinstance(dream, dict) and "model_provider_id" in dream:
            # The cheaper Dreaming model passes the same allowlist; empty means the agent's own model.
            dream = {**dream, "model_provider_id": self._permitted_model(dream["model_provider_id"])}

        def change(config):
            moved = "timezone" in patch and patch["timezone"] != config.get("timezone")
            config.update(patch)
            if moved and (config.get("heartbeat") or {}).get("next_run"):
                # The morning and evening times are in the owner's timezone: the scheduler looks again at once.
                import time
                config["heartbeat"] = {**config["heartbeat"], "next_run": time.time()}
            if dream is not None:
                from personal_agent.memory.dreaming.runs import validate as validate_dreaming
                config["dreaming"] = validate_dreaming(dream, config)
            if choices:
                capabilities.validate_selection(choices, available, capabilities.selection(config))
                config["capability_selection"] = {**capabilities.selection(config), **choices}
                capabilities.reconcile(config, available)
            if beat is not None:
                from personal_agent.scheduling.proactive_state import validate
                from personal_agent.channels.channel_bridge import connected_ids
                channels = connected_ids(self.db, self.user_id) if beat.get("channel_id") else ()
                # Merged under the row lock: the scheduler writes the state fields of the same object.
                config["heartbeat"] = validate(beat, config, channels=channels)
        # The proactive list (HEARTBEAT.md) is written once, when the scheduler first seeds the agent
        # looked at by the scheduler (heartbeat._look), never on a settings save: an emptied list is
        # how the user stops the checks. update_timed keeps next_due_at with the times that changed.
        from personal_agent.scheduling.schedules import update_timed
        update_timed(self.db, self.user_id, change)
        if choices:
            # The saved binding is copied into the workspace now, so the response shows how it went.
            from personal_agent import capability_sync
            capability_sync.sync(self.db, self.user_id)
        if dream is not None or "timezone" in patch:
            # The nightly slot moved: the Dreaming loop recomputes when it next has to wake.
            from personal_agent.memory.dreaming import wake
            wake.notify()
        if "name" in patch: self._rename(self.agent().id, patch["name"])
        return self.view(self.agent())

    def _permitted_model(self, value):
        """The model id, checked against the allowlist of the chat model picker; None when it is empty."""
        from core.foundation.auth.model_selection import resolve_user_model_provider_id
        wanted = (value or "").strip()
        model = resolve_user_model_provider_id(self.db, wanted, user_id=self.user_id) if wanted else None
        if wanted and model is None: raise ValueError("Model switching is not available to this user")
        return model

    def _rename(self, ident, name):
        """Carry the agent's name into the conversation title and IDENTITY.md."""
        from personal_agent.workspace.files import WorkspaceUnavailable
        from personal_agent.workspace.persona import sync_name
        self._title(name)
        try: sync_name(ident, name)
        except (WorkspaceUnavailable, OSError): pass

    def _title(self, name):
        """The agent's conversation carries its name as the title."""
        self.db.execute(update(ChatSession).where(ChatSession.chat_id == self.agent().chat_id).values(title=name))
        self.db.commit()

    def adopt_identity_name(self, content):
        """IDENTITY.md was edited by hand: its name line becomes the agent name. Settings is not rewritten back."""
        from personal_agent.workspace.persona import identity_name
        name = identity_name(content)
        if not name or len(name) > NAME_MAX_CHARS or name == (self.agent().config or {}).get("name"): return
        update_config(self.db, self.user_id, lambda config: config.update(name=name))
        self._title(name)
