"""run_job 工具 —— 主对话智能体提交批量作业的唯一入口。

智能体先用 ``write`` 把一段作业脚本写进沙箱，再用 ``run_job`` 提交；脚本里的控制流都是
普通 Python，平台不需要知道任务在做什么。与 Bash / read / write / glob / grep 同级原生
注册，不走 catalog 开关，对话内默认可用。
"""

from __future__ import annotations

import asyncio
import base64
import json as _json
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from core.sandbox.permissions.dispatch_models import (
    LocalConfinementUnavailableError,
    PermissionEnforcementError,
    authorized_local_command,
)
from core.sandbox.permissions.tool_specs import job_command
from core.sandbox.constants import DEFAULT_JOB_INTERPRETER, JOB_LAUNCH_ACTIONS
from core.sandbox.workspace.resolution import quote_shell_path as _quote_path
from core.db.threads import run_db, run_in_session
from core.jobs import tool_queries

logger = logging.getLogger(__name__)

# 前台等待（wait=True）的硬上限。超过就把作业转后台，不再阻塞这一轮对话。
# 该等多久由模型判断，而它的估计经常偏乐观（实测把 265 项的模型分类作业当"小作业"阻塞了
# 5 分钟，用户看不到进度、插不上话、也没法取消），提示词拦不住，所以在机制上封顶。
FOREGROUND_WAIT_CAP_S = 90.0


def mark_wake_on_finish(job_id: str) -> None:
    """转后台后要有人叫醒会话播报终态，否则作业跑完没人吭声。"""
    try:
        from core.db.engine import SessionLocal
        from core.jobs.store import JobService

        with SessionLocal() as db:
            JobService(db).set_wake_on_finish(job_id, True)
    except Exception:  # noqa: BLE001 —— 叫醒是尽力而为，不该反过来弄挂工具调用
        logger.warning("[run_job] mark wake_on_finish failed job=%s", job_id, exc_info=True)


def detached_payload(job_id: str) -> Dict[str, Any]:
    """前台等超时 → 按后台语义返回（作业没停，只是不占着这一轮对话了）。"""
    mark_wake_on_finish(job_id)
    return {
        "ok": True,
        "job_id": job_id,
        "status": "started",
        "waited": False,
        "detached": True,
        "next": (
            f"作业比预期久（前台已等满 {int(FOREGROUND_WAIT_CAP_S)} 秒），"
            "**已自动转入后台继续跑，没有中断**。"
            "现在就结束这轮回复：告诉用户作业仍在进行、"
            "输入框上方的状态条会实时显示进度，期间可以继续聊别的、也可以随时取消。"
            "作业跑完会自动叫醒你播报，不要在这里轮询 action='status' 干等，"
            "也不要重新提交一遍（它还在跑）。"
        ),
    }


def _job_confinement(interpreter: str):
    """这次启动作业要带的 OS 沙箱；``None`` 表示不需要（容器部署，或用户选了「完全放开」）。

    作业脚本是模型写的，在本机就是一个普通进程，所以和 Bash 一样凭本次调用的票据换沙箱。
    """
    from core.sandbox import get_sandbox_provider

    authorization = authorized_local_command(job_command(interpreter))
    if authorization is None or not get_sandbox_provider().runs_on_host:
        return None
    access = authorization.access
    if authorization.confined and not (access.writable_roots and access.network_allowed):
        raise LocalConfinementUnavailableError(
            "批量作业要写工作目录并回连本机服务上报进度，当前「本地权限」不允许写入或联网，"
            "已拒绝执行。可在「设置 → 本地权限」调整后重试。"
        )
    return authorization.confine()


def _failure(error: str, **more: Any) -> Dict[str, Any]:
    return {"ok": False, "error": error, **more}


@dataclass(frozen=True)
class _StartRequest:
    """What one ``action='start'`` call asked for."""

    script_path: str
    name: str
    wait: bool
    interpreter: str
    max_calls: int
    max_seconds: int
    concurrency: int
    progress_wake_sec: int
    on_conflict: str

    @property
    def budget(self) -> Dict[str, Any]:
        limits = {"max_calls": self.max_calls, "max_seconds": self.max_seconds}
        return {"concurrency": self.concurrency, **{k: v for k, v in limits.items() if v}}


@dataclass(frozen=True)
class _JobActions:
    """The run_job actions of one conversation: who runs them, where, and with which grants."""

    user_id: str
    chat_id: Optional[str]
    sandbox_session_id: Optional[str]
    allowed_tools: Optional[List[str]]
    model_name: Optional[str]
    model_provider_id: Optional[str]
    project_ctx: Optional[Dict[str, Any]]
    parent_runtime: Optional[Dict[str, Any]]

    async def start(self, request: _StartRequest, sandbox_launch) -> Dict[str, Any]:
        import core.jobs.runtime as job_runtime

        if not request.script_path:
            return _failure("script_path 必填：先用 write 把作业脚本写进沙箱")
        if not self.sandbox_session_id:
            return _failure("当前会话没有可用沙箱，无法提交作业")
        if blocked := await self._resolve_conflict(request.on_conflict):
            return blocked
        script, unreadable = await self._read_script(request.script_path, sandbox_launch)
        if unreadable is not None:
            return unreadable
        try:
            job_id = await job_runtime.start_job(
                user_id=self.user_id,
                chat_id=self.chat_id,
                name=request.name or "批量作业",
                script_path=request.script_path,
                script_text=script,
                session_id=self.sandbox_session_id,
                budget=request.budget,
                start_params={
                    "allowed_tools": list(self.allowed_tools or []),
                    "model_name": self.model_name,
                    "model_provider_id": self.model_provider_id,
                    "project_ctx": self.project_ctx,
                    "parent_runtime": self.parent_runtime,
                    # wait=False 时作业跑完没人叫醒本会话 → 打标，让驱动在终态入队一轮续跑
                    "wake_on_finish": not request.wait,
                    # 中途进度播报间隔（秒）；0 = 只在终态叫一次
                    "progress_wake_sec": max(0, int(request.progress_wake_sec)),
                },
                interpreter=request.interpreter or DEFAULT_JOB_INTERPRETER,
                sandbox_launch=sandbox_launch,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[run_job] start failed: %s", exc)
            return _failure(f"作业启动失败: {exc}")
        if request.wait:
            return await self._wait_for_result(job_id, sandbox_launch)
        return {
            "ok": True,
            "job_id": job_id,
            "status": "started",
            "waited": False,
            "next": (
                "作业已在后台开始。**现在就结束这轮回复**：告诉用户作业已提交、"
                "输入框上方的状态条会实时显示进度（几分之几、失败数、已运行多久），"
                "期间可以继续聊别的、也可以点状态条上的按钮取消。"
                "作业跑完和中途都会自动叫醒你播报，不要在这里轮询 action='status' 干等。"
            ),
        }

    async def _resolve_conflict(self, on_conflict: str) -> Optional[Dict[str, Any]]:
        """Stop the chat's running job (``replace``), or say why a second one is refused.

        本会话已有在跑的作业时**默认**拦一道：被进度唤醒后"改个脚本再交一份"很自然，
        但旧作业不会自己消失，两份会双倍烧预算、双份叫醒会话，用户也分不清哪份算数。
        确实要叠加或换新版本时用 on_conflict 明说，让它是显式选择而不是意外。
        """
        import core.jobs.runtime as job_runtime

        policy = (on_conflict or "block").strip().lower()
        if not self.chat_id or policy == "parallel":
            return None
        live_id, live_name = await run_in_session(tool_queries.live_job, self.chat_id)
        if not live_id:
            return None
        if policy == "replace":
            await job_runtime.cancel_job(live_id, user_id=self.user_id)
            logger.info("[run_job] replaced live job %s in chat %s", live_id, self.chat_id)
            return None
        return _failure(
            f"本会话已有在跑的作业 {live_id}（{live_name}）。三条路选一条："
            "① 想用新脚本取代它 → 再调一次本工具并带 on_conflict='replace'"
            "（自动停掉旧作业再提交新的）；"
            f"② 旧作业只是中断、脚本没问题 → run_job(action='resume', job_id='{live_id}')"
            "断点续跑，已完成的项不会重做；"
            "③ 确实需要两份同时跑 → on_conflict='parallel'。"
            "默认拦下只是为了让叠加成为显式选择，不是不让跑。",
            job_id=live_id,
            hint="on_conflict=replace|parallel",
        )

    async def _read_script(
        self, script_path: str, sandbox_launch
    ) -> tuple[str, Optional[Dict[str, Any]]]:
        """The script's text, or the failure to report.

        既做存在性校验，也作为 job 的审计快照与 resume 依据。
        ⚠️ 必须走 base64，不能直接 `cat`：沙箱 execute 回传的 stdout 会丢换行。
        """
        import core.jobs.files as job_files

        quoted = _quote_path(script_path)
        try:
            code, out, err = await job_files._sbx_bash(
                f"base64 -w0 {quoted} 2>/dev/null || base64 -i {quoted}",
                session_id=self.sandbox_session_id,
                user_id=self.user_id,
                timeout=30,
                sandbox_launch=sandbox_launch,
            )
        except Exception as exc:  # noqa: BLE001
            return "", _failure(f"读取脚本失败: {exc}")
        if code != 0 or not (out or "").strip():
            return "", _failure(f"脚本不存在或为空: {script_path} {(err or '')[:200]}")
        try:
            script = base64.b64decode("".join((out or "").split())).decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            return "", _failure(f"脚本解码失败: {exc}")
        if not script.strip():
            return "", _failure(f"脚本为空: {script_path}")
        return script, None

    async def _wait_for_result(self, job_id: str, sandbox_launch) -> Dict[str, Any]:
        """Hold the turn until the job ends or the foreground cap passes, then report it."""
        import core.jobs.runtime as job_runtime

        done = await job_runtime.run_and_wait(
            job_id, chat_id=self.chat_id, detach_after=FOREGROUND_WAIT_CAP_S
        )
        if done.get("status") == "detached":
            return await run_db(detached_payload, job_id)
        stats, usage = await run_in_session(tool_queries.finished_job, job_id)
        payload = {
            "ok": done.get("status") == "completed",
            "job_id": job_id,
            "status": done.get("status"),
            "stats": stats,
            "usage": usage,
        }
        if done.get("error"):
            payload["error"] = done["error"]
        if stats.get("remaining", 0) > 0:
            payload["note"] = (
                f"仍有 {stats['remaining']} 项未完成——必须如实告知用户并给出未覆盖清单与"
                f"续跑方式（run_job action=resume job_id={job_id}），不得当作已完成。"
            )
        # 脚本崩溃时把 runner 日志尾巴带回来，省一轮排查
        if done.get("status") == "failed" and self.sandbox_session_id:
            await self._attach_runner_log(payload, job_id, sandbox_launch)
        return payload

    async def _attach_runner_log(self, payload, job_id: str, sandbox_launch) -> None:
        import core.jobs.files as job_files

        try:
            log = await job_files.read_runner_log(
                job_id,
                user_id=self.user_id,
                session_id=self.sandbox_session_id,
                sandbox_launch=sandbox_launch,
            )
            payload["runner_log"] = log[-1500:]
        except Exception as fallback_error:  # noqa: BLE001
            from core.infra.failures import record_best_effort_failure

            record_best_effort_failure("jobs.tool_operations:runner_log", fallback_error)

    async def export(self, job_id: str, *, status: str, dest_path: str) -> Dict[str, Any]:
        """Write the ledger to a JSONL file in the sandbox.

        台账在 DB，逐项结果**不进对话上下文**——所以导出的方式是写成沙箱里的
        JSONL 文件，之后用 Bash/python 处理（写 Excel、跑校验、喂评审）。
        """
        import core.jobs.files as job_files

        if not self.sandbox_session_id:
            return _failure("当前会话没有可用沙箱")
        ledger = await run_in_session(tool_queries.ledger_rows, job_id, self.user_id, status)
        if "error" in ledger:
            return ledger
        rows = ledger["rows"]
        dest = dest_path or f"jobs/{job_id}_ledger.jsonl"
        body = "\n".join(_json.dumps(row, ensure_ascii=False) for row in rows)
        # 成功与否只认沙箱里读回的真实字节数（大命令会静默失败，见 write_sandbox_file），
        # 绝不用 Python 侧的行数报平安。
        try:
            written, detail = await job_files.write_sandbox_file(
                dest, body, session_id=self.sandbox_session_id, user_id=self.user_id
            )
        except Exception as exc:  # noqa: BLE001
            return _failure(f"导出失败: {exc}")
        if not written:
            return _failure(f"导出失败（落盘未通过校验）: {detail}")
        return {
            "ok": True,
            "job_id": job_id,
            "path": dest,
            "rows": len(rows),
            "bytes": detail,
            "stats": ledger["stats"],
            "hint": "每行一个 JSON：{key, status, payload, result, review, attempts}。"
            "用 Bash/python 读这个文件写产物，不要把逐项内容读回对话。",
        }

    async def cancel(self, job_id: str) -> Dict[str, Any]:
        import core.jobs.runtime as job_runtime

        ok = await job_runtime.cancel_job(job_id, user_id=self.user_id)
        return {"ok": ok, "job_id": job_id, "status": "cancelled" if ok else "unknown"}

    async def resume(self, job_id: str, *, wait: bool, sandbox_launch) -> Dict[str, Any]:
        import core.jobs.runtime as job_runtime

        resumed = await job_runtime.resume_job(
            job_id, user_id=self.user_id, chat_id=self.chat_id, sandbox_launch=sandbox_launch
        )
        if not resumed.get("ok"):
            return {"ok": False, "error": resumed.get("error")}
        if not wait:
            return {"ok": True, "job_id": job_id, "status": "running", "waited": False}
        done = await job_runtime.run_and_wait(
            job_id, chat_id=self.chat_id, detach_after=FOREGROUND_WAIT_CAP_S
        )
        if done.get("status") == "detached":
            return await run_db(detached_payload, job_id)
        return {
            "ok": done.get("status") == "completed",
            "job_id": job_id,
            "status": done.get("status"),
            "stats": await run_in_session(tool_queries.job_stats, job_id),
        }


def job_operations(
    *,
    user_id: str,
    chat_id: Optional[str],
    sandbox_session_id: Optional[str],
    allowed_tools: Optional[List[str]] = None,
    model_name: Optional[str] = None,
    model_provider_id: Optional[str] = None,
    project_ctx: Optional[Dict[str, Any]] = None,
    parent_runtime: Optional[Dict[str, Any]] = None,
):
    """Build scoped job operations.

    ``parent_runtime`` 保存主智能体的能力配置；每个 agent() 使用独立上下文派生实例。
    ``allowed_tools`` 保留脚本显式选择 MCP 的权限检查。
    """
    actions = _JobActions(
        user_id=user_id,
        chat_id=chat_id,
        sandbox_session_id=sandbox_session_id,
        allowed_tools=allowed_tools,
        model_name=model_name,
        model_provider_id=model_provider_id,
        project_ctx=project_ctx,
        parent_runtime=parent_runtime,
    )

    async def run_job(
        action: str = "start",
        script_path: str = "",
        name: str = "",
        job_id: str = "",
        wait: bool = False,
        # 默认必须是**带三方库**的那个解释器：沙箱里裸 python3 连 openpyxl/pandas 都没有，
        # 作业脚本第一行 import 就会失败。$PY_BIN 取不到时才退回 python3。
        interpreter: str = DEFAULT_JOB_INTERPRETER,
        max_calls: int = 0,
        max_seconds: int = 0,
        concurrency: int = 8,
        dest_path: str = "",
        status: str = "",
        progress_wake_sec: int = 300,
        on_conflict: str = "block",
    ) -> Dict[str, Any]:
        act = (action or "start").strip().lower()
        sandbox_launch = None
        if act in JOB_LAUNCH_ACTIONS:
            try:
                sandbox_launch = await asyncio.to_thread(_job_confinement, interpreter)
            except (PermissionEnforcementError, LocalConfinementUnavailableError) as exc:
                return _failure(str(exc), blocked=True)
        if act == "start":
            request = _StartRequest(
                script_path=script_path,
                name=name,
                wait=wait,
                interpreter=interpreter,
                max_calls=max_calls,
                max_seconds=max_seconds,
                concurrency=concurrency,
                progress_wake_sec=progress_wake_sec,
                on_conflict=on_conflict,
            )
            return await actions.start(request, sandbox_launch)

        if not job_id:
            return _failure(f"action={act} 需要 job_id")
        # job_id 容错 + 找不到时把本会话的作业列出来：模型凭记忆抄 id 时漏过 "job_" 前缀，
        # 只回「job 不存在」它就把 568 次子调用整个重跑一遍。错误信息必须自带下一步。
        job_id, missing = await run_in_session(tool_queries.resolve_job, job_id, user_id, chat_id)
        if missing is not None:
            return missing
        if act == "status":
            return await run_in_session(tool_queries.job_status, job_id, user_id)
        if act == "export":
            return await actions.export(job_id, status=status, dest_path=dest_path)
        if act == "cancel":
            return await actions.cancel(job_id)
        if act == "resume":
            return await actions.resume(job_id, wait=wait, sandbox_launch=sandbox_launch)
        return _failure(f"未知 action: {act}")

    return run_job
