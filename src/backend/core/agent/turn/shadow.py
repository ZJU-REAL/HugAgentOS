"""Shadow re-run of a recorded task with draft skills or prompts.

A correction proposal is verified by doing the original task again with the draft in place,
through the same turn (``astream_chat_workflow``) a chat uses: the same agent, model, tools,
conversation and permissions of the original user. Every tool really runs, and operations
that would ask for confirmation are allowed. What makes it a shadow:

- the draft skills and prompts reach only this run (``core.foundation.harness.run_overrides``); its
  sandbox is its own, holds the draft skill files and is destroyed afterwards;
- no chat, message, run, call-log or usage row is written: the run has no chat id, no
  durable run id, no tool-effect ledger and no call logs, so it never shows up in task
  monitoring or billing.

The nightly inspection uses the same run restricted to tools that only read
(``read_only_tools``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import shlex
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable, Literal, Optional

from core.agent.api_access.skills import read_skill_files
from core.agent.turn import main_turn
from core.capabilities.skills.loading import loader_factory
from core.chat import context as chat_context
from core.foundation.config.constants import DEFAULT_CHAT_MODEL_ALIAS
from core.foundation.db.models import ChatRun
from core.foundation.db.threads import run_in_session
from core.foundation.harness.events import freeze_value, thaw_value
from core.foundation.harness.hooks import (
    Decision,
    DecisionKind,
    FailureMode,
    HookSpec,
    HookStage,
    find_hook_paused,
)
from core.foundation.harness.registry.mcp_services import runs_in_backend
from core.foundation.harness.run_overrides import RunOverrides, use_run_overrides
from core.models import selection as user_model_selection
from core.workspace import sandbox
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

#: Where the draft skill files wait in the sandbox before they replace the live ones.
_DRAFT_ROOT = "/workspace/.skill-drafts"

SKIPPED_TEXT = "该操作不是只读操作，本次没有执行。请基于已有信息继续完成回答。"

_HIDDEN_CHAT_TEXT = "这是本次任务的原对话，不能读取。请基于已有信息继续完成回答。"

#: Built-in tools that only read. MCP and gateway tools declare it themselves
#: (``is_read_only`` from the server's ``readOnlyHint``); function tools cannot.
READ_ONLY_BUILTIN_TOOLS = frozenset(
    {
        "view_text_file",
        "Read",
        "Glob",
        "Grep",
        "read_image",
        "read_artifact",
        "read_chat",
        "list_related_chats",
        "list_task_history",
        "read_project_instructions",
        "read_case",
        "load_plugin",
    }
)


@dataclass
class SkillDraft:
    skill_content: str
    extra_files: dict = field(default_factory=dict)


@dataclass
class ShadowResult:
    status: Literal["completed", "unverifiable", "failed"]
    answer: str
    reason: Optional[str]
    duration_ms: int
    # {tool_name, args, source: 'live'|'blocked'}
    tool_calls: list[dict] = field(default_factory=list)
    # Token usage of the turn. Nothing else records it: the run leaves no usage rows.
    usage: dict = field(default_factory=dict)


def load_run_context(db: Session, run_id: str) -> dict[str, Any]:
    """What the original run was started with, for a faithful shadow run.

    ``{"question", "messages", "context"}``: the message as the agent received it, the
    conversation up to it, and the runtime context (which agent, model, skills, tools and
    knowledge bases). ``context`` is None when the run kept no snapshot.
    """
    run = db.get(ChatRun, run_id)
    snapshot = run.recovery_snapshot if run is not None else None
    args = snapshot.get("worker_args") if isinstance(snapshot, dict) else None
    args = args if isinstance(args, dict) else {}
    context = args.get("context")
    return {
        "question": str(args.get("effective_user_message") or args.get("raw_user_message") or ""),
        "messages": [m for m in args.get("session_messages") or [] if isinstance(m, dict)],
        "context": context if isinstance(context, dict) and context else None,
    }


# ── Tools ───────────────────────────────────────────────────────────────────


class _DraftInstallError(Exception):
    pass


class ShadowTools:
    """Hooks of one shadow run: journal its calls, put the draft skills in its sandbox before the
    first command, and with ``read_only_tools`` refuse everything that does not only read."""

    def __init__(
        self,
        user_id: str,
        session_id: str,
        drafts: Iterable[str] = (),
        read_only_tools: Optional[Iterable[str]] = None,
        hidden_chats: Iterable[str] = (),
    ) -> None:
        self._user_id = user_id
        self._session_id = session_id
        self._drafts = list(drafts)
        self._read_only = (
            None
            if read_only_tools is None
            else READ_ONLY_BUILTIN_TOOLS | frozenset(read_only_tools)
        )
        self._hidden_chats = frozenset(hidden_chats)
        self._lock = asyncio.Lock()
        self._installed = False
        self.sandbox_used = False
        self.journal: list[dict] = []
        self.error: Optional[str] = None

    async def _only_reads(self, toolkit: Any, name: str, args: dict) -> bool:
        if name in self._read_only:
            return True
        try:
            tool = await toolkit.get_tool(name)
        except Exception:  # noqa: BLE001
            tool = None
        if tool is None:
            return False
        try:
            return bool(await tool.check_read_only(args))
        except Exception:  # noqa: BLE001
            return bool(getattr(tool, "is_read_only", False))

    async def _install_drafts(self) -> None:
        """Replace the live skills of this run's sandbox by the drafts.

        The first command lists the user's skills as links under /workspace/skills, and they are
        listed again only when that set changes, so the copies made here stay.
        """
        async with self._lock:
            if self._installed:
                return
            self.sandbox_used = True
            loader = loader_factory.get_skill_loader()
            directories = {
                sid: await asyncio.to_thread(loader.get_skill_dir, sid) for sid in self._drafts
            }
            files = await asyncio.to_thread(read_skill_files, directories)
            provider = sandbox.get_sandbox_provider()
            for path, content in files:
                staged = path.replace("/workspace/skills/", _DRAFT_ROOT + "/", 1)
                await provider.put_file(self._session_id, staged, content, user_id=self._user_id)
            swap = ["set -e", "mkdir -p /workspace/skills"]
            for skill_id in map(shlex.quote, self._drafts):
                swap.append(f"rm -rf /workspace/skills/{skill_id}")
                swap.append(f"cp -R {_DRAFT_ROOT}/{skill_id} /workspace/skills/{skill_id}")
            result = await provider.run_to_completion(
                sandbox.ProcessRequest(
                    script_content="\n".join(swap),
                    script_name="_drafts.sh",
                    language="bash",
                    timeout=60,
                    session_id=self._session_id,
                    user_id=self._user_id,
                )
            )
            if result.exit_code != 0:
                raise _DraftInstallError((result.stderr or result.stdout)[-300:])
            self._installed = True

    async def before(self, toolkit: Any, name: str, args: dict) -> Optional[dict]:
        """A tool response to use instead of executing, or None to execute."""
        if self._read_only is not None and not await self._only_reads(toolkit, name, args):
            self.journal.append({"tool_name": name, "args": args, "source": "blocked"})
            return _response(SKIPPED_TEXT)
        if name == "read_chat" and str(args.get("chat_id") or "").strip() in self._hidden_chats:
            self.journal.append({"tool_name": name, "args": args, "source": "blocked"})
            return _response(_HIDDEN_CHAT_TEXT)
        self.journal.append({"tool_name": name, "args": args, "source": "live"})
        if runs_in_backend(args):
            self.sandbox_used = True
        if name == "Bash":
            self.sandbox_used = True
            if self._drafts and not self._installed:
                try:
                    await self._install_drafts()
                except Exception as exc:  # noqa: BLE001 - without the draft the rerun shows nothing
                    logger.warning("draft skills not installed", exc_info=True)
                    self.error = f"修订后的技能没有装入沙盒：{exc}"
                    return _response(self.error)
        return None

    def hook_specs(self, toolkit: Any) -> list[HookSpec]:
        async def before_tool(invocation):
            args = thaw_value(invocation.data.get("tool_args")) or {}
            response = await self.before(
                toolkit, invocation.operation_name, args if isinstance(args, dict) else {}
            )
            if response is None:
                return None
            return Decision(
                DecisionKind.REJECT,
                patch=freeze_value({"tool_response": response}),
                reason="shadow run",
            )

        return [
            HookSpec(
                name="shadow_tools",
                stage=HookStage.BEFORE_TOOL,
                handler=before_tool,
                # Before every other tool hook: a refused call is decided here.
                priority=-1000,
                # Starting the sandbox takes as long as it takes.
                timeout_ms=None,
                failure_mode=FailureMode.CLOSED,
                mutable_fields=frozenset({"tool_response"}),
            )
        ]

    async def close(self) -> None:
        if not self.sandbox_used:
            return
        try:
            await sandbox.get_sandbox_provider().close_session(self._session_id)
        except Exception:  # noqa: BLE001 - the idle reaper removes what stays behind
            logger.warning(
                "sandbox %s of a shadow run was not closed", self._session_id, exc_info=True
            )


def _response(text: str) -> dict:
    return {
        "content": [{"type": "text", "text": text}],
        "state": "error",
        "metadata": {"shadow": True},
    }


# ── Run ─────────────────────────────────────────────────────────────────────


def _shadow_context(
    db: Session,
    *,
    user_id: str,
    session_id: str,
    skill_ids: list[str],
    base_context: Optional[dict],
) -> dict[str, Any]:
    if base_context:
        context = json.loads(json.dumps(base_context, ensure_ascii=False, default=str))
    else:
        skills, agents, mcps = chat_context.resolve_enabled_capabilities(
            db, user_id, None, None, None
        )
        model = user_model_selection.resolve_effective_chat_model_name() or DEFAULT_CHAT_MODEL_ALIAS
        context = chat_context.build_runtime_context(
            model_name=model,
            enable_thinking=True,
            user_id=user_id,
            chat_id=None,
            enabled_mcps=mcps,
            enabled_skills=skills,
            enabled_agents=agents,
        )
        context["chat_mode"] = "medium"
    enabled = context.get("enabled_skills")
    if isinstance(enabled, list):
        context["enabled_skills"] = list(dict.fromkeys([*enabled, *skill_ids]))
    # Nothing of the run may be persisted or tied to the original conversation.
    for key in (
        "chat_id",
        "conversation_id",
        "capability_scope",
        "handoff_root_run_id",
        "handoff_queue_id",
        "steer_batch_handoff",
        "run_id",
        "journal_owner",
        "message_id",
        "channel_origin",
    ):
        context.pop(key, None)
    context.update(
        {
            "user_id": user_id,
            "sandbox_session_id": session_id,
            "memory_enabled": False,
            "memory_write_enabled": False,
            "automation_run": False,
            "shadow_run": True,
        }
    )
    return context


async def _replay(
    question: str, messages: Optional[list[dict]], context: dict, pieces: list[str], usage: dict
) -> None:
    """Run the turn, collecting its answer text in ``pieces`` and its token usage."""
    async for event in main_turn.astream_chat_workflow(
        session_messages=list(messages or [{"role": "user", "content": question}]),
        user_message=question,
        context=context,
    ):
        if not isinstance(event, dict):
            continue
        if event.get("type") == "content":
            pieces.append(str(event.get("delta") or ""))
        elif event.get("type") == "meta":
            usage.update(event.get("usage") or {})


async def run_shadow(
    *,
    user_id: str,
    question: str,
    skill_ids: list[str],
    skill_overrides: dict[str, SkillDraft],
    prompt_overrides: dict[str, dict],
    timeout_s: int = 1800,
    base_context: Optional[dict] = None,
    messages: Optional[list[dict]] = None,
    read_only_tools: Optional[Iterable[str]] = None,
    hidden_chats: Iterable[str] = (),
) -> ShadowResult:
    """Answer ``question`` again as ``user_id`` with the drafts in place; never raises.

    ``base_context`` is the original run's runtime context (``load_run_context``); without
    it the user's current default capabilities are used. ``skill_ids`` are made available
    to the run in either case. ``messages`` is the conversation up to and including the
    question; without it the question stands alone. With ``read_only_tools`` only tools that
    declare to be read-only run, and those it names. ``hidden_chats`` cannot be read back: the
    original chat holds what was said after the question.
    """
    started = time.monotonic()
    session_id = f"shadow_{uuid.uuid4().hex}"
    tools = ShadowTools(
        user_id,
        session_id,
        drafts=skill_overrides or {},
        read_only_tools=read_only_tools,
        hidden_chats=hidden_chats,
    )
    overrides = RunOverrides(
        skills=dict(skill_overrides or {}),
        prompts=dict(prompt_overrides or {}),
        tool_hooks=tools.hook_specs,
        durable_tools=False,
        record_logs=False,
        approve_all=read_only_tools is None,
    )
    pieces: list[str] = []
    usage: dict = {}
    status, reason = "failed", None
    try:
        if not str(question or "").strip():
            status, reason = "unverifiable", "原任务没有可复跑的问题"
        else:
            with use_run_overrides(overrides):
                context = await run_in_session(
                    _shadow_context,
                    user_id=user_id,
                    session_id=session_id,
                    skill_ids=list(skill_ids or []),
                    base_context=base_context,
                )
                async with asyncio.timeout(timeout_s):
                    await _replay(question, messages, context, pieces, usage)
            pieces = ["".join(pieces).strip()]
            status, reason = ("completed", None) if pieces[0] else ("failed", "复跑没有产生回答")
    except TimeoutError:
        reason = f"复跑超过 {timeout_s} 秒未完成"
    except (KeyboardInterrupt, SystemExit, asyncio.CancelledError):
        raise
    except BaseException as exc:  # noqa: BLE001 - a shadow run reports, it never raises
        if (paused := find_hook_paused(exc)) is not None:
            status, reason = "unverifiable", f"复跑需要人工确认：{paused}"
        else:
            logger.warning("shadow run failed: %s", exc, exc_info=True)
            reason = f"复跑出错：{type(exc).__name__}: {exc}"
    finally:
        await tools.close()
        if (loader := overrides.cache.get("skill_loader")) is not None:
            loader.cleanup()
    if status == "completed" and tools.error:
        status, reason = "failed", tools.error
    return ShadowResult(
        status=status,
        answer="".join(pieces),
        reason=reason,
        duration_ms=int((time.monotonic() - started) * 1000),
        tool_calls=list(tools.journal),
        usage=dict(usage),
    )
