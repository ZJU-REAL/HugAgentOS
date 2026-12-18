"""Workspace and plan reminders operate on plain context snapshots."""
import logging
import time
from collections.abc import Mapping
from core.harness.events import thaw_value
from core.harness.hooks import Decision, FailureMode, HookSpec, HookStage
from core.harness.context_items import reminder_item
from core.llm.runtime.hooks_constants import FILE_ID_RE, PIN_HINT_SKIP_TOOLS
from core.llm.runtime.message_compat import flatten_tool_output
from core.chat.plan_progress import plan_is_unfinished
from core.llm.tools.plan_update import PLAN_TOOLS, replay_plan_calls

logger = logging.getLogger(__name__)


def content_blocks(context, kind):
    for message in context:
        if not isinstance(message, Mapping):
            continue
        for block in message.get("content") or ():
            if isinstance(block, Mapping) and block.get("type") == kind:
                yield block


def append_reminder(invocation, text, origin):
    return Decision.modify({"context_items": [*invocation.data.get("context_items", ()),
                                              reminder_item(text, origin)]})


class WorkspacePinHook:
    """Track the file_ids this run's tools return and nudge the agent to deliver them.

    file_ids are collected per executed tool call (AFTER_TOOL), so tool results replayed
    from earlier turns are never counted as this run's output.
    """

    def __init__(self):
        self.seen = set()
        self.last_signature = ""

    def reset(self, invocation):
        self.seen.clear()
        self.last_signature = ""
        return Decision()

    def observe_tool(self, invocation):
        if invocation.operation_name in PIN_HINT_SKIP_TOOLS:
            return Decision()
        text = flatten_tool_output((invocation.data.get("tool_result") or {}).get("content"))
        if '"file_id"' in text:
            self.seen.update(FILE_ID_RE.findall(text))
        return Decision()

    def finish(self, invocation):
        runtime = invocation.data.get("runtime", {})
        # The fallback covers an agent that forgot to deliver. Once it chose files with
        # pin_to_workspace, its selection stands: the files it left out are drafts.
        if runtime.get("finish_pins_completed") or runtime.get("agent_pinned"):
            return Decision()
        remaining = sorted(self.seen - set(runtime.get("pinned_file_ids") or ()))
        return Decision.modify({"pin_file_ids": remaining}) if remaining else Decision()

    def __call__(self, invocation):
        if invocation.operation_name != "agent_reasoning":
            return Decision()
        unpinned = self.seen - set(invocation.data["runtime"].get("pinned_file_ids") or ())
        signature = ",".join(sorted(unpinned))
        if not unpinned or signature == self.last_signature:
            return Decision()
        preview = sorted(unpinned)[:6]
        rendered = ", ".join(preview)
        if len(unpinned) > len(preview):
            rendered += f", …(+{len(unpinned) - len(preview)} 个)"
        self.last_signature = signature
        return append_reminder(invocation,
            f"沙盒里有 {len(unpinned)} 个 file_id 还没 pin：[{rendered}]。"
            "若是给用户的最终产物，必须调 `pin_to_workspace(file_ids=[...])` 才能交付。",
            "harness:workspace_pin")


def replay_plan(context):
    """Replay every plan tool call (update_plan / wrap_up) in the context, in order, into the checklist.

    Returns ``(plan, last_call_id)``; calls that do not resolve are skipped, exactly as the
    tool skips them. The id of the latest plan tool call is the stale clock's fingerprint.
    """
    blocks = [b for b in content_blocks(context or (), "tool_call") if b.get("name") in PLAN_TOOLS]
    plan = replay_plan_calls((b.get("name"), thaw_value(b.get("input"))) for b in blocks)
    last_id = (str(blocks[-1].get("id") or "") or f"#{len(blocks)}") if blocks else None
    return plan, last_id


class PlanStaleHook:
    def __init__(self, interval=10):
        self.interval = max(1, int(interval))
        self.since_last = 0
        self.fingerprint = None

    def __call__(self, invocation):
        if invocation.operation_name != "agent_reasoning":
            return Decision()
        plan, fingerprint = replay_plan(invocation.data.get("context"))
        if not plan:
            return Decision()
        if fingerprint != self.fingerprint:
            self.fingerprint, self.since_last = fingerprint, 0
            return Decision()
        steps = plan.get("steps") or []
        if not plan_is_unfinished(plan):
            return Decision()
        self.since_last += 1
        if self.since_last < self.interval:
            return Decision()
        done = sum(step.get("status") == "completed" for step in steps)
        checklist = "\n".join(f"  {i}. [{step.get('status', 'pending')}] {step.get('title', '')}"
                              for i, step in enumerate(steps, 1))
        text = PLAN_REMINDER.format(done=done, total=len(steps), rounds=self.since_last, checklist=checklist)
        self.since_last = 0
        return append_reminder(invocation, text, "harness:plan_stale")


class PlanStartHook:
    """Once per run: a long-running task that never built a checklist is told to build one.

    Judged only on this run's own tool calls (AFTER_TOOL), never on replayed history; it stays
    quiet while an unfinished plan from earlier in the context is still in play, so it never
    overlaps the stale reminder.
    """

    def __init__(self, min_tools=3, min_seconds=60, clock=time.monotonic):
        self.min_tools = min_tools
        self.min_seconds = min_seconds
        self.clock = clock
        self.reset(None)

    def reset(self, invocation):
        self.tool_calls = set()
        self.planned = False
        self.sent = False
        self.started = self.clock()
        return Decision()

    def observe_tool(self, invocation):
        if invocation.operation_name in PLAN_TOOLS:
            self.planned = True
            return Decision()
        call_id = str(((invocation.data.get("metadata") or {}).get("tool_call_id")) or "")
        self.tool_calls.add(call_id or f"#{len(self.tool_calls)}")
        return Decision()

    def __call__(self, invocation):
        if invocation.operation_name != "agent_reasoning" or self.sent or self.planned:
            return Decision()
        if len(self.tool_calls) < self.min_tools and self.clock() - self.started < self.min_seconds:
            return Decision()
        plan, _ = replay_plan(invocation.data.get("context"))
        if plan_is_unfinished(plan):
            return Decision()
        self.sent = True
        logger.info("[plan_start] reminder sent (tool_calls=%d, elapsed=%.0fs)",
                    len(self.tool_calls), self.clock() - self.started)
        return append_reminder(invocation, PLAN_START_REMINDER, "harness:plan_start")


def workspace_pin_hooks(*, allow_finish=False):
    policy = WorkspacePinHook()
    specs = (HookSpec("workspace_pin_reset", HookStage.BEFORE_RUN, policy.reset, failure_mode=FailureMode.OPEN),
            HookSpec("workspace_pin_collect", HookStage.AFTER_TOOL, policy.observe_tool,
                     failure_mode=FailureMode.OPEN),
            HookSpec("workspace_pin", HookStage.TRANSFORM_CONTEXT, policy, priority=200,
                     failure_mode=FailureMode.OPEN, mutable_fields=frozenset({"context_items"})))
    if allow_finish:
        specs += (HookSpec("finish_pin_guard", HookStage.BEFORE_FINISH, policy.finish,
                           failure_mode=FailureMode.OPEN, mutable_fields=frozenset({"pin_file_ids"})),)
    return specs


def plan_stale_hook():
    return HookSpec("plan_stale", HookStage.TRANSFORM_CONTEXT, PlanStaleHook(), priority=600,
                    failure_mode=FailureMode.OPEN, mutable_fields=frozenset({"context_items"}))


def plan_hooks():
    """Plan-bar reminders for the main agent: stale-plan nudge plus the one-time "build a plan"."""
    start = PlanStartHook()
    return (plan_stale_hook(),
            HookSpec("plan_start_reset", HookStage.BEFORE_RUN, start.reset, failure_mode=FailureMode.OPEN),
            HookSpec("plan_start_collect", HookStage.AFTER_TOOL, start.observe_tool,
                     failure_mode=FailureMode.OPEN),
            HookSpec("plan_start", HookStage.TRANSFORM_CONTEXT, start, priority=600,
                     failure_mode=FailureMode.OPEN, mutable_fields=frozenset({"context_items"})))

PLAN_REMINDER = ('`update_plan` 已经 {rounds} 轮没有用过了，计划栏停在 {done}/{total}：\n{checklist}\n\n'
                 '如果有步骤其实已经做完，在下一个工具调用里一起用 `update_plan` 补上进度'
                 '（advance=true，或 done=[序号…]）；清单不再符合正在做的事就传 steps 重写。'
                 '仅在确实相关时才使用，不适用就忽略，不要为了回应它而打断手上的工作。不要向用户提起这条提醒。')

PLAN_START_REMINDER = ('这个任务已经执行了一段时间，请在下一个工具调用里一起用 update_plan 建计划清单'
                       '（传 steps，并行发出，不要单独调用）。如果任务马上就要完成，忽略这条提醒。'
                       '不要向用户提起这条提醒。')
