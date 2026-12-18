"""Shadow re-run of a recorded task with draft skills or prompts.

A correction proposal is verified by asking the original question again with the draft
in place, through the same main-agent turn (``astream_chat_workflow``) a chat uses, so
the system prompt, skills and tools are assembled exactly as in production. What makes
it a shadow:

- the draft skills and prompts reach only this run (``core.harness.run_overrides``);
- tool calls go through a ``before_tool`` policy: a call whose arguments match a recorded
  call of the original run gets the recorded result; a new call to a read-only tool runs
  live; anything else is not executed and the model is told it was skipped;
- a question to the user (``ask_user_question``) is answered from the recording when the
  original run asked the same thing; otherwise the run cannot be verified;
- no chat, message, run, call-log or usage row is written: the run has no chat id, no
  durable run id, no tool-effect ledger and no call logs, so it never shows up in task
  monitoring or billing.

Like scheduled tasks (``orchestration.automations.automation_conversation``) the run is
unattended, but it does not go through run admission: nothing about it is persisted.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable, Literal, Optional

from sqlalchemy.orm import Session

from core.harness.hooks import (
    Decision,
    DecisionKind,
    FailureMode,
    HookSpec,
    HookStage,
    find_hook_paused,
)
from core.harness.events import freeze_value, thaw_value

logger = logging.getLogger(__name__)

SKIPPED_TEXT = "影子模式已跳过：该操作可能产生外部影响，本次复跑没有实际执行它。请基于已有信息继续完成回答。"
NO_ANSWER_TEXT = "影子模式无法获得用户的回答：原任务没有出现同样的提问。请基于已有信息继续完成回答。"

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
    }
)
#: Tools that only change this run's own state (no rows, files or messages elsewhere).
RUN_LOCAL_TOOLS = frozenset({"load_plugin"})
#: Tools that wait for a person.
INTERACTIVE_TOOLS = frozenset({"ask_user_question"})


@dataclass
class SkillDraft:
    skill_content: str
    extra_files: dict = field(default_factory=dict)


@dataclass
class RecordedCall:
    tool_name: str
    args: dict
    result: Any
    truncated: bool = False
    status: str = "success"
    error_message: Optional[str] = None


@dataclass
class ShadowResult:
    status: Literal["completed", "unverifiable", "failed"]
    answer: str
    reason: Optional[str]
    duration_ms: int
    # {tool_name, args, source: 'replayed'|'live'|'blocked'}
    tool_calls: list[dict] = field(default_factory=list)


# ── Recording ───────────────────────────────────────────────────────────────


def load_recorded_calls(db: Session, run_id: str) -> list[RecordedCall]:
    """Every tool call the run logged, in call order (``tool_call_logs``)."""
    from core.db.models import ChatRun, ToolCallLog
    from core.infra.exceptions import ResourceNotFoundError
    from core.runs.versions import run_window

    run = db.get(ChatRun, run_id)
    if run is None:
        raise ResourceNotFoundError("chat run", run_id)
    start, end = run_window(run)
    rows = (
        db.query(ToolCallLog)
        .filter(
            ToolCallLog.chat_id == run.chat_id,
            ToolCallLog.created_at >= start,
            ToolCallLog.created_at <= end,
        )
        .order_by(ToolCallLog.started_at.is_(None), ToolCallLog.started_at, ToolCallLog.created_at)
        .all()
    )
    return [
        RecordedCall(
            tool_name=row.tool_name,
            args=dict(row.tool_args or {}) if isinstance(row.tool_args, dict) else {},
            result=row.tool_result,
            truncated=bool(row.result_truncated),
            status=row.status or "success",
            error_message=row.error_message,
        )
        for row in rows
    ]


def load_run_context(db: Session, run_id: str) -> dict[str, Any]:
    """The original run's question and runtime context, for a faithful shadow run.

    ``{"question": str, "context": dict | None, "user_id": str}``; ``context`` is None when
    the run kept no recovery snapshot.
    """
    from core.db.models import ChatMessage, ChatRun
    from core.infra.exceptions import ResourceNotFoundError

    run = db.get(ChatRun, run_id)
    if run is None:
        raise ResourceNotFoundError("chat run", run_id)
    snapshot = run.recovery_snapshot or {}
    args = snapshot.get("worker_args") if isinstance(snapshot, dict) else None
    args = args if isinstance(args, dict) else {}
    question = str(args.get("raw_user_message") or args.get("effective_user_message") or "")
    if not question and run.user_message_id:
        message = db.get(ChatMessage, run.user_message_id)
        question = str(getattr(message, "content", "") or "")
    context = args.get("context") if isinstance(args.get("context"), dict) else None
    return {"question": question, "context": context, "user_id": run.user_id}


# ── Tool policy ─────────────────────────────────────────────────────────────


def _args_key(tool_name: str, args: Any) -> str:
    """Match on the same redacted form the call logs store."""
    from core.harness.log_context import sanitize_tool_args

    safe = sanitize_tool_args(args if isinstance(args, dict) else {})
    return tool_name + "\x00" + json.dumps(safe, sort_keys=True, ensure_ascii=False, default=str)


def _result_text(call: RecordedCall) -> str:
    result = call.result
    if call.truncated and isinstance(result, dict) and "_preview" in result:
        return str(result["_preview"]) + "\n…（录制结果过长，已截断）"
    if result is None:
        return call.error_message or ""
    if isinstance(result, str):
        return result
    return json.dumps(result, ensure_ascii=False, default=str)


def _response(text: str, *, error: bool = False) -> dict:
    return {
        "content": [{"type": "text", "text": text}],
        "state": "error" if error else "success",
        "metadata": {"shadow": True},
    }


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def _skill_dirs(skill_ids: list[str]) -> list[tuple[str, str]]:
    """``(skill_id, dir)`` for where this run's loader keeps the overridden skills."""
    from core.capabilities.skills.loader_factory import get_skill_loader

    dirs: list[tuple[str, str]] = []
    try:
        loader = get_skill_loader()
    except Exception:  # noqa: BLE001
        return dirs
    for skill_id in skill_ids:
        for resolve in (getattr(loader, "draft_dir", None), getattr(loader, "get_skill_dir", None)):
            if resolve is None:
                continue
            try:
                path = resolve(skill_id)
            except Exception:  # noqa: BLE001
                path = None
            if path:
                dirs.append((skill_id, str(path).replace("\\", "/").rstrip("/")))
    return dirs


def _touched_skill(args: Any, skill_ids: list[str], dirs: list[tuple[str, str]]) -> Optional[str]:
    """The overridden skill a call's arguments point into (a file, its directory or an ancestor)."""
    for text in _strings(args):
        norm = text.replace("\\", "/")
        parts = [p for p in norm.split("/") if p]
        for i in range(len(parts) - 1):
            if parts[i] == "skills" and parts[i + 1] in skill_ids:
                return parts[i + 1]
        if not norm.startswith("/"):
            continue
        stripped = norm.rstrip("/")
        for skill_id, directory in dirs:
            if stripped == directory or stripped.startswith(directory + "/"):
                return skill_id
            # A search rooted above the skill (Glob/Grep over the skills root) sees it too.
            if directory.startswith(stripped + "/"):
                return skill_id
    return None


class ShadowToolPolicy:
    """Decides replay / live / blocked for every tool call of one shadow run.

    A call into an overridden skill's files is never replayed: the recording holds the
    old skill, and the run exists to try the draft. Reads of it run live (and resolve to
    the draft); a recorded non-read-only call is still replayed, with a note.
    """

    def __init__(self, recorded: list[RecordedCall], overridden_skills: Iterable[str] = ()) -> None:
        self._recorded: dict[str, list[RecordedCall]] = defaultdict(list)
        for call in recorded:
            self._recorded[_args_key(call.tool_name, call.args)].append(call)
        self._used: dict[str, int] = defaultdict(int)
        self._skills = [str(s) for s in overridden_skills or ()]
        self._skill_dirs: Optional[list[tuple[str, str]]] = None
        self.journal: list[dict] = []
        self.unverifiable: list[str] = []
        self.notes: list[str] = []

    async def _overridden_skill(self, args: dict) -> Optional[str]:
        if not self._skills:
            return None
        if self._skill_dirs is None:
            self._skill_dirs = await asyncio.to_thread(_skill_dirs, self._skills)
        return _touched_skill(args, self._skills, self._skill_dirs)

    def _take(self, key: str) -> Optional[RecordedCall]:
        calls = self._recorded.get(key)
        if not calls:
            return None
        index = min(self._used[key], len(calls) - 1)
        self._used[key] += 1
        return calls[index]

    async def _read_only(self, toolkit: Any, name: str, args: dict) -> bool:
        if name in READ_ONLY_BUILTIN_TOOLS or name in RUN_LOCAL_TOOLS:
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

    def _record(self, name: str, args: dict, source: str, **extra: Any) -> None:
        self.journal.append({"tool_name": name, "args": args, "source": source, **extra})

    async def decide(self, toolkit: Any, name: str, args: dict) -> Optional[dict]:
        """A tool response to use instead of executing, or None to execute live."""
        key = _args_key(name, args)
        recorded = self._take(key)
        if name in INTERACTIVE_TOOLS:
            if recorded is not None:
                self._record(name, args, "replayed")
                return _response(_result_text(recorded), error=recorded.status != "success")
            self.unverifiable.append(f"复跑中向用户提出了原任务没有的问题（{name}），无法得知用户的回答")
            self._record(name, args, "blocked")
            return _response(NO_ANSWER_TEXT, error=True)
        read_only = await self._read_only(toolkit, name, args)
        skill = await self._overridden_skill(args)
        if skill is not None and read_only:
            # The recording read the old skill; the draft is what this run is for.
            self._record(name, args, "live", skill_override=skill)
            return None
        if skill is not None and recorded is not None:
            self.notes.append(f"{name} 涉及被替换的技能 {skill}，复跑沿用了它按旧版本执行时的录制结果")
        if recorded is not None and not (recorded.truncated and read_only):
            if recorded.truncated:
                self.notes.append(f"{name} 的录制结果被截断，复跑使用了截断后的内容")
            self._record(name, args, "replayed", truncated=recorded.truncated)
            return _response(_result_text(recorded), error=recorded.status != "success")
        if read_only:
            # New (or truncated-recording) read: run it for real; it changes nothing.
            self._record(name, args, "live")
            return None
        self._record(name, args, "blocked")
        return _response(SKIPPED_TEXT, error=True)

    def hook_specs(self, toolkit: Any) -> list[HookSpec]:
        async def before_tool(invocation):
            args = thaw_value(invocation.data.get("tool_args")) or {}
            response = await self.decide(toolkit, invocation.operation_name, args if isinstance(args, dict) else {})
            if response is None:
                return None
            return Decision(
                DecisionKind.REJECT,
                patch=freeze_value({"tool_response": response}),
                reason="shadow run",
            )

        return [
            HookSpec(
                name="shadow_tool_policy",
                stage=HookStage.BEFORE_TOOL,
                handler=before_tool,
                # Before every other tool hook: a replayed or skipped call is decided here.
                priority=-1000,
                timeout_ms=10_000,
                failure_mode=FailureMode.CLOSED,
                mutable_fields=frozenset({"tool_response"}),
            )
        ]


# ── Run ─────────────────────────────────────────────────────────────────────


def _shadow_context(
    db: Session, *, user_id: str, skill_ids: list[str], base_context: Optional[dict]
) -> dict[str, Any]:
    from core.chat.context import build_runtime_context, resolve_enabled_capabilities
    from core.config.settings import DEFAULT_CHAT_MODEL_ALIAS
    from core.models import selection as user_model_selection

    if base_context:
        context = json.loads(json.dumps(base_context, ensure_ascii=False, default=str))
    else:
        skills, agents, mcps = resolve_enabled_capabilities(db, user_id, None, None, None)
        model = user_model_selection.resolve_effective_chat_model_name() or DEFAULT_CHAT_MODEL_ALIAS
        context = build_runtime_context(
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
        "run_id",
        "journal_owner",
        "message_id",
        "sandbox_session_id",
        "channel_origin",
        "project_id",
    ):
        context.pop(key, None)
    context.update(
        {
            "user_id": user_id,
            "memory_enabled": False,
            "memory_write_enabled": False,
            "automation_run": False,
            "shadow_run": True,
        }
    )
    return context


async def run_shadow(
    *,
    user_id: str,
    question: str,
    skill_ids: list[str],
    skill_overrides: dict[str, SkillDraft],
    prompt_overrides: dict[str, dict],
    recorded_calls: list[RecordedCall],
    timeout_s: int = 1800,
    base_context: Optional[dict] = None,
) -> ShadowResult:
    """Answer ``question`` again as ``user_id`` with the drafts in place; never raises.

    ``base_context`` is the original run's runtime context (``load_run_context``); without
    it the user's current default capabilities are used. ``skill_ids`` are made available
    to the run in either case.
    """
    from core.agent_runtime.runner import astream_chat_workflow
    from core.db.threads import run_in_session
    from core.harness.run_overrides import RunOverrides, use_run_overrides
    from core.infra.model_output import strip_think_blocks

    started = time.monotonic()
    policy = ShadowToolPolicy(list(recorded_calls or []), overridden_skills=list(skill_overrides or {}))
    overrides = RunOverrides(
        skills=dict(skill_overrides or {}),
        prompts=dict(prompt_overrides or {}),
        tool_hooks=policy.hook_specs,
        durable_tools=False,
        record_logs=False,
        answers_user_questions=True,
    )

    def result(status, answer, reason):
        if status == "completed" and policy.unverifiable:
            status, reason = "unverifiable", "；".join(policy.unverifiable)
        if policy.notes and status != "failed":
            reason = "；".join([*([reason] if reason else []), *policy.notes])
        return ShadowResult(
            status=status,
            answer=answer,
            reason=reason,
            duration_ms=int((time.monotonic() - started) * 1000),
            tool_calls=list(policy.journal),
        )

    if not str(question or "").strip():
        return result("unverifiable", "", "原任务没有可复跑的问题")
    pieces: list[str] = []
    try:
        with use_run_overrides(overrides):
            context = await run_in_session(
                _shadow_context, user_id=user_id, skill_ids=list(skill_ids or []), base_context=base_context
            )
            async with asyncio.timeout(timeout_s):
                async for event in astream_chat_workflow(
                    session_messages=[{"role": "user", "content": question}],
                    user_message=question,
                    context=context,
                ):
                    if isinstance(event, dict) and event.get("type") == "content":
                        pieces.append(str(event.get("delta") or ""))
    except TimeoutError:
        return result("failed", strip_think_blocks("".join(pieces)), f"复跑超过 {timeout_s} 秒未完成")
    except BaseException as exc:  # noqa: BLE001 - a shadow run reports, it never raises
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        if isinstance(exc, asyncio.CancelledError):
            raise
        paused = find_hook_paused(exc)
        if paused is not None:
            return result("unverifiable", strip_think_blocks("".join(pieces)), f"复跑需要人工确认：{paused}")
        logger.warning("shadow run failed: %s", exc, exc_info=True)
        return result("failed", strip_think_blocks("".join(pieces)), f"复跑出错：{type(exc).__name__}: {exc}")
    finally:
        loader = overrides.cache.get("skill_loader")
        if loader is not None:
            loader.cleanup()
    answer = strip_think_blocks("".join(pieces)).strip()
    if not answer:
        return result("failed", "", "复跑没有产生回答")
    return result("completed", answer, None)
