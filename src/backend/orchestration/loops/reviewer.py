"""Loop reviewer subagent — the autonomous loop's "output reviewer" (replaces script verification + self-reported text judgment).

Design motivation (see the lesson from trace 435be138): without a verify command, the old
evaluator degraded into an LLM reading the **worker's self-reported text summary** to
judge completion — if the worker said "I'm done" the evaluator believed it, scoring 5/5
even when the site hadn't actually changed. This module hands "judgment" to an
**independent, tool-equipped, read-only** subagent: it binds to the **same project
sandbox session** as the worker and personally opens the real produced files with
read/grep/glob/bash to verify, instead of trusting any self-reported text.

Key constraints:
  1. **Independent**: the reviewer and the evaluated worker are two agents with two
     contexts; the reviewer does not reuse the worker's conversation, receiving only
     "objective + current requirement + acceptance criteria", and gathers evidence from
     the environment itself.
  2. **Read-only**: the reviewer is a judge, not a player — the system prompt explicitly
     forbids modifying any file, allowing only reading/searching/running read-only
     commands. Whether it could write doesn't matter (the driver wouldn't accept its
     writes anyway); semantically it only verifies.
  3. **Look at real output**: the verdict must cite file contents / command output it
     **personally read** (the evidence field); a done with empty evidence, or one guessed
     purely from the requirement description, is always downgraded to continue.

Returns ``{verdict, criteria_hit, evidence, feedback}``, with verdict semantics aligned
to the old evaluate_iteration (done/continue/off_track/need_human), so the driver can
route on it directly.
"""

from __future__ import annotations
from core.harness import log_context

import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from core.harness.registry.capability_runtime import child_scope
from core.infra.logging import get_logger
from core.infra.json_output import parse_json_lenient as _parse_json_lenient
from orchestration.loops.constants import CONTINUE, DONE, NEED_HUMAN, OFF_TRACK

logger = get_logger(__name__)

EmitFn = Callable[[Dict[str, Any]], Awaitable[None]]

_VALID_VERDICTS = (DONE, CONTINUE, OFF_TRACK, NEED_HUMAN)


def loop_tool_result_limit() -> int:
    """Per-tool-result context cap (tokens) for loop worker/reviewer agents.

    Document-heavy loop workloads measured 650k–1M tokens per iteration under
    the general 20k cap (every round re-sends all accumulated tool results).
    6k keeps greps/summaries useful while cutting the quadratic growth ~3×;
    full content remains readable on demand from /workspace/.offload.
    """
    import os

    try:
        return max(1_000, int(os.getenv("LOOP_TOOL_RESULT_LIMIT", "6000")))
    except ValueError:
        return 6_000


def _build_review_prompt(
    *,
    objective: str,
    requirement_desc: str,
    acceptance_criteria: List[str],
    worker_summary: str,
    second_pass: bool,
    machine_evidence: str = "",
) -> str:
    criteria = (
        "\n".join(f"- {c}" for c in acceptance_criteria) or "- （无显式验收标准，按需求描述核验）"
    )
    parts = [
        "你是一个自主循环的**独立产出评审员**。你不是执行者，是裁判。",
        "你和刚才干活的执行 agent 是**两个人**——你**绝不能**采信它自报的"
        "「我已完成 / 我加上了 / 我优化了」之类的话。你的唯一职责是：**亲自打开当前"
        "项目里产出的真实文件**（用你可用的只读工具：ls / read / grep / glob 等），"
        "核对下面这条需求到底有没有真正落地。",
        "\n## ⛔ 只读约束\n你**禁止**创建、修改、删除任何文件，也不要发布/构建改动。"
        "只允许读取、检索、运行**只读**命令来取证。",
        f"\n## 总目标\n{objective}",
        f"\n## 本轮要核验的需求（**你的判定单位**）\n{requirement_desc}",
        f"\n## 全局验收标准（整个任务的最终标准，仅作参照）\n{criteria}\n"
        "⚠️ 判定纪律：done/continue 只针对**本轮需求**——本轮需求描述的产出有确凿证据即"
        "判 done。全局标准里未被本轮需求覆盖的项（通常由其他需求承载）**不构成**本轮"
        "continue 的理由；只有当本轮需求本身就是最终交付（或明确引用了某条全局标准）时，"
        "才逐条核对对应标准。",
    ]
    if machine_evidence.strip():
        parts.append(
            "\n## 机检结果（driver 亲自执行的只读命令，**可信的客观证据**）\n"
            f"{machine_evidence.strip()[:600]}\n"
            "机检只证明命令层面的达标（存在/数量/构建），内容质量与语义仍需你亲自核验。"
        )
    if worker_summary.strip():
        parts.append(
            "\n## 执行 agent 的自述（**仅作线索，不是证据**）\n"
            f"{worker_summary.strip()[:1200]}\n"
            "⚠️ 上面是它自己说的，可能夸大或与实际文件不符。你必须去文件里亲自验证。"
        )
    parts.append(
        "\n## 取证步骤\n"
        "⚠️ 大文件纪律：超过 3 万字符的文件禁止整读——用 `wc -m`、`grep -n/-c`、"
        "`head`/`tail`/`sed -n 'a,bp'` 统计与抽样取证（如：验证 20 章 → `grep -c '^# 第'`；"
        "验证字数 → `wc -m`；抽查内容 → 读 2-3 个代表性片段）。证据引用片段即可，不需要全文。\n"
        "1. 先 `ls` / glob 摸清项目里有哪些相关文件（HTML/JS/CSS/组件/数据等）。\n"
        "2. 打开与本需求直接相关的文件，读它的真实内容。\n"
        "3. 对照验收标准逐条判断：内容里是否**确实**出现了需求要求的东西"
        "（如某个功能模块、某段文案、某种交互/布局），还是只是被声称做了。\n"
        "4. 如需求涉及「能跑/能构建/能通过」，在可用工具范围内用只读手段验证"
        "（如 grep 关键实现、通读关键文件）。\n"
        "5. 如验收标准涉及「已注册为可下载 artifact / sandbox_get_artifact /"
        " pin_to_workspace 交付」：注册状态存在平台注册表里，沙箱文件系统查**不**到——"
        "从执行 agent 自述中找到它报告的 file_id（找线索不算采信），用 `read_artifact`"
        " 工具读取该 file_id：**能成功读到内容即证明已注册**（该工具直接读平台注册表），"
        "顺带核验内容是否符合要求；读取失败或没有任何 file_id 线索才判未注册。"
    )
    if second_pass:
        parts.append(
            "\n## ⚠️ 二次复核\n这是对「已判定完成」的**独立复核**。请以更严格的标准重新取证，"
            "只要有一条验收标准无法从真实文件里找到确凿证据，就判 continue。"
        )
    parts.append(
        "\n## 输出（严格 JSON，不要多余文字）\n"
        '{"verdict": "done|continue|off_track|need_human", '
        '"progress": true|false, '
        '"criteria_hit": ["已确凿满足的验收标准原文", ...], '
        '"evidence": "你**亲自读到**的文件路径 + 关键内容片段/命令输出，作为判定依据", '
        '"feedback": "若未完成：具体还差什么、下一轮该改哪个文件的什么；若完成：一句话结论"}\n'
        "判定纪律：**本轮需求描述的每一项产出都能被你引用到的真实证据支撑时**才输出 done；"
        "证据不足、找不到对应产出、或只有自报没有实物，一律 continue（绝不放水）。"
        "criteria_hit 只列本轮证据顺带确凿满足的全局标准，列不满不影响 done。\n"
        "progress 的判定：verdict 为 continue 时，本轮相对上一轮是否有**你亲自证实的实质推进**"
        "（新增了相关文件、既有产出明显增长、又落地了需求的一部分）→ true；"
        "原地打转、产出没变化、或你无法从证据确认有推进 → false。"
        "大体量需求（如长文档逐章撰写）健康推进多轮是正常的——只要每轮确有新产出就如实标 true。"
    )
    return "\n".join(parts)


async def review_requirement(
    *,
    objective: str,
    requirement_desc: str,
    acceptance_criteria: List[str],
    worker_summary: str,
    session_id: str,
    user_id: str,
    machine_evidence: str = "",
    project_ctx: Optional[Dict[str, Any]] = None,
    chat_id: Optional[str] = None,
    model_name: Optional[str] = None,
    second_pass: bool = False,
    requirement_id: Optional[str] = None,
    emit: Optional[EmitFn] = None,
    capability_scope: str = "",
) -> Dict[str, Any]:
    """Spawn a review sub-agent that personally verifies whether the current requirement is truly delivered.

    This is a **first-class platform sub-agent** (on par with call_subagent / plan_mode):
      - Deterministically triggered by the driver (not the worker) — keeping maker≠checker (the Codex/Claude Code goal-mode consensus);
      - Gets the same tool surface as other built-in sub-agents; its prompt keeps it from modifying files;
      - Bound to the **same** ``session_id`` + ``project_ctx`` as the worker — so it reads exactly the project files the
        worker actually changed (where the site source lives);
      - Writes ``subagent_call_logs`` (type=loop_reviewer) + ``subagent_scope`` so its internal tool calls are attributed to this
        review record, auditable under "Config console → Sub-agent call logs";
      - ``emit`` optionally sends ``loop_review_started`` / ``loop_review_result`` events to the loop SSE stream (observability).

    Returns ``{verdict, criteria_hit, evidence, feedback}``; on any exception/parse failure conservatively continue (never misjudge as done).
    """
    from core.llm.factory import create_agent_executor
    from core.llm.mcp.manager import close_clients
    from core.llm.runtime.streaming import StreamingAgent
    from core.harness import log_writer as log_writer

    phase = "复核" if second_pass else "核验"
    if emit:
        try:
            await emit(
                {
                    "type": "loop_review_started",
                    "requirement_id": requirement_id,
                    "second_pass": second_pass,
                }
            )
        except Exception:  # noqa: BLE001
            pass

    # First-class sub-agent call log (best-effort, never blocks the review).
    _t0 = time.monotonic()
    sub_log_id = await log_writer.start_subagent_log(
        {
            "subagent_name": f"循环评审员（{phase}）",
            "subagent_type": "loop_reviewer",
            "user_id": user_id,
            "chat_id": chat_id,
            "model": model_name,
            "input_messages": {
                "requirement_id": requirement_id,
                "requirement": requirement_desc,
                "acceptance_criteria": acceptance_criteria,
                "second_pass": second_pass,
            },
        }
    )
    tool_calls = 0

    async def _finish(status: str, *, output: str = "", error: Optional[str] = None) -> None:
        try:
            await log_writer.finish_subagent_log(
                sub_log_id,
                status=status,
                output_content=output or None,
                tool_calls_count=tool_calls,
                error_message=error,
                duration_ms=int((time.monotonic() - _t0) * 1000),
            )
        except Exception:  # noqa: BLE001
            pass

    prompt = _build_review_prompt(
        objective=objective,
        requirement_desc=requirement_desc,
        acceptance_criteria=acceptance_criteria,
        worker_summary=worker_summary,
        second_pass=second_pass,
        machine_evidence=machine_evidence,
    )
    try:
        # Reuse the platform-registered builtin reviewer (builtin.reviewer) —
        # same construction path as call_subagent: its DB-managed system prompt
        # (Config console → prompt management → subagents/reviewer) and
        # max_iters govern here too, instead of a second
        # hand-rolled reviewer definition. The spec lives in a static module
        # tuple, so it is always present; a prompt-load failure raises into the
        # except below (spawn failed → conservative continue).
        from core.capabilities.agents.builtin import build_builtin_runtime_profile, get_builtin_subagent

        _spec = get_builtin_subagent("builtin.reviewer")
        agent, clients = await create_agent_executor(
            user_agent=build_builtin_runtime_profile(_spec, None),
            current_user_id=user_id,
            model_name=model_name,
            # 评审模型可在「模型管理 → 角色分配 → 自主循环评审与规划」独立配置；
            # 显式 model_name（evaluator_model）优先，角色未配置回落 main_agent。
            model_role="loop_reviewer",
            sandbox_session_id=session_id,  # key: same sandbox as the worker → reads real output
            project_ctx=project_ctx,  # key: scope to the project folder (where site source lives)
            chat_id=chat_id,
            enabled_skill_ids=[],  # pure verification, load no business skills
            isolated=True,  # independent MCP client, avoid cross-task cancel-scope
            # Same tight tool-result cap as the loop worker: the reviewer greps
            # the same huge draft files, and evidence only needs excerpts.
            tool_result_limit=loop_tool_result_limit(),
            capability_scope=capability_scope,
        )
    except (
        Exception
    ) as exc:  # noqa: BLE001 - a reviewer agent that won't start must not drag down the loop
        logger.warning("[loop-review] spawn reviewer failed: %s", exc)
        await _finish("failed", error=str(exc)[:200])
        return {
            "verdict": CONTINUE,
            "criteria_hit": [],
            "evidence": "",
            "feedback": "评审子智能体启动失败，保守继续。",
        }

    sa = StreamingAgent(agent, clients)
    text = ""
    # The review phase can also stream for minutes with no sandbox calls —
    # same keepalive as the worker phase so the shared session survives it.
    from core.sandbox.sessions.keepalive import start_session_keepalive

    _keepalive_task = start_session_keepalive(session_id)
    try:
        # The reviewer's stream is **not forwarded** to the user bubble — it's an internal judge, only its final text verdict is collected.
        # subagent_scope attributes the reviewer's internal read/grep/... tool calls to this sub-agent log (auditable).
        # source stays "subagent": tool_call_logs rejects other values, and the linked review record says which kind.
        with log_context.subagent_scope(sub_log_id):
            async for et, payload in sa.stream(
                [{"role": "user", "content": prompt}],
                {
                    "user_id": user_id,
                    "model_name": model_name or "",
                    "enable_thinking": False,
                    "chat_mode": "medium",
                },
            ):
                if et == "text_delta":
                    text += payload
                elif et == "tool_call":
                    tool_calls += 1
                elif et == "error":
                    logger.warning("[loop-review] reviewer stream error: %s", payload)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[loop-review] reviewer run failed: %s", exc)
    finally:
        _keepalive_task.cancel()
        await close_clients(clients)

    async def _return(result: Dict[str, Any], *, log_status: str = "success") -> Dict[str, Any]:
        await _finish(
            log_status,
            output=(result.get("verdict", "") + " | " + result.get("feedback", ""))[:2000],
        )
        if emit:
            try:
                await emit(
                    {
                        "type": "loop_review_result",
                        "requirement_id": requirement_id,
                        "second_pass": second_pass,
                        "verdict": result.get("verdict"),
                        "evidence": (result.get("evidence") or "")[:600],
                    }
                )
            except Exception:  # noqa: BLE001
                pass
        return result

    obj = _parse_json_lenient(text)
    if not isinstance(obj, dict) or obj.get("verdict") not in _VALID_VERDICTS:
        # One cheap no-tools reformat attempt before giving up: an unparseable
        # verdict used to burn an ENTIRE extra iteration (~30 min worker rerun +
        # ~700k tokens on the 200-page workload) just to re-ask the same
        # question. The reviewer already did the evidence work — only its final
        # serialization failed, so a single fast-model reformat of its own
        # words usually recovers the verdict for the cost of one small call.
        try:
            from orchestration.loops.requirements import _judge_once

            _reformatted = await _judge_once(
                "把下面这段评审结论改写成严格 JSON（只输出 JSON，不要任何多余文字），"
                'schema: {"verdict": "done|continue|off_track|need_human", '
                '"progress": true|false, "criteria_hit": ["..."], '
                '"evidence": "...", "feedback": "..."}。'
                "verdict/progress 必须忠实于原文的判断，不得自行改判；原文没有明确判断时 "
                "verdict 用 continue、progress 用 false。\n\n---\n" + text[:6000],
                model_name=model_name,
                user_id=user_id,
                capability_scope=child_scope(capability_scope, "loop-model", "review-format"),
            )
            obj = _parse_json_lenient(_reformatted)
        except Exception as exc:  # noqa: BLE001 — the rescue call must never break the review
            logger.warning("[loop-review] verdict reformat rescue failed: %s", exc)
            obj = None
        if isinstance(obj, dict) and obj.get("verdict") in _VALID_VERDICTS:
            logger.info("[loop-review] verdict recovered via reformat rescue")
        else:
            # Still unparseable → conservatively continue (never misjudge as done).
            logger.info("[loop-review] unparseable verdict, defaulting continue")
            return await _return(
                {
                    "verdict": CONTINUE,
                    "criteria_hit": [],
                    "evidence": text[:400],
                    "progress": False,
                    "feedback": "评审未给出可解析的结论，保守继续。",
                }
            )
    # evidence fallback: done but no evidence given → downgrade to continue (prevent empty-evidence leniency).
    evidence = str(obj.get("evidence", "") or "").strip()
    if obj["verdict"] == DONE and not evidence:
        return await _return(
            {
                "verdict": CONTINUE,
                "criteria_hit": obj.get("criteria_hit", []),
                "evidence": "",
                "progress": False,
                "feedback": "评审判定完成但未给出文件证据，视为未确证，继续。",
            }
        )
    return await _return(
        {
            "verdict": obj["verdict"],
            "criteria_hit": obj.get("criteria_hit", []) or [],
            "evidence": evidence,
            # Material-progress affirmation (missing/parse-failure → False, i.e. the
            # historical behavior). The driver's stagnation cap only counts rounds
            # WITHOUT affirmed progress — so a mega-requirement (e.g. a 20-chapter
            # body written chapter-by-chapter) healthily spanning many rounds is no
            # longer blocked as "stagnating" at the attempt cap.
            "progress": bool(obj.get("progress")),
            "feedback": str(obj.get("feedback", "") or "").strip(),
        }
    )
