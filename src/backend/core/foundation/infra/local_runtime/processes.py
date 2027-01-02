"""Operating-system processes around the local sidecars: who holds a port, and orphans to clear.

崩溃或更新中断可能留下占用端口的旧 sidecar，不能直接复用。
macOS 上孤儿失去 TCC 责任进程后，受保护目录访问可能被静默拒绝，重置应用授权也无效。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
import time
from typing import List, Optional

from core.foundation.config.settings import settings
from core.foundation.infra.host_os.proc import no_window_kwargs
from core.foundation.infra.local_runtime import readiness
from core.foundation.infra.logging import get_logger

logger = get_logger(__name__)

_SIDECAR_CMD_MARKERS = (
    "-m extensions.mcp_servers.",
    "core.workspace.sandbox.runner.server:app",
)


def packaged_install_root() -> Optional[str]:
    """打包桌面形态的安装根指纹；开发形态返回 None（跳过清理）。

    打包形态下解释器路径形如 ``<config_dir>/local-server/releases/<hash>/venv/bin/python``：
    到 ``local-server`` 为止的前缀跨 release 稳定，且能与同机其它产品（不同 config_dir）区分开。
    """
    exe = sys.executable or ""
    seg = f"{os.sep}local-server{os.sep}"
    idx = exe.find(seg)
    if idx == -1:
        return None
    return exe[: idx + len(seg) - 1]


def find_stale_sidecar_pids(
    ps_output: str, *, root_marker: str, my_pid: int, fold_case: bool = False
) -> List[int]:
    """从 ``<pid> <command line>`` 表里挑出本安装根的遗留 sidecar 进程。

    命令行须同时含本安装根路径 + sidecar 模块指纹，避免误杀其它产品/其它安装的
    进程。Windows 的路径大小写不稳定，按 ``fold_case`` 折叠比较。
    """
    pids: List[int] = []
    marker = root_marker.casefold() if fold_case else root_marker
    for line in ps_output.splitlines():
        entry = line.strip()
        if not entry:
            continue
        pid_text, _, cmd = entry.partition(" ")
        try:
            pid = int(pid_text)
        except ValueError:
            continue
        if pid == my_pid:
            continue
        if marker not in (cmd.casefold() if fold_case else cmd):
            continue
        if not any(marker in cmd for marker in _SIDECAR_CMD_MARKERS):
            continue
        pids.append(pid)
    return pids


async def _capture_stdout(*argv: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        **no_window_kwargs(),
    )
    out, _ = await proc.communicate()
    return out.decode("utf-8", "replace")


async def process_table() -> str:
    """``<pid> <command line>`` 一行一个进程。Windows 没有 ps，走 CIM。"""
    if os.name == "nt":
        return await _capture_stdout(
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Get-CimInstance Win32_Process | ForEach-Object { '{0} {1}' -f $_.ProcessId, $_.CommandLine }",
        )
    return await _capture_stdout("/bin/ps", "-axo", "pid=,command=")


async def describe_port_owner(port: int) -> str:
    """占用 loopback 端口的进程描述（``pid name``），查不到时返回空串。"""
    try:
        if os.name == "nt":
            output = await _capture_stdout("netstat.exe", "-ano", "-p", "tcp")
            pid = listener_pid_from_netstat(output, port)
        else:
            output = await _capture_stdout("lsof", "-nP", "-t", f"-iTCP:{port}", "-sTCP:LISTEN")
            first = output.split()
            pid = int(first[0]) if first else None
        if pid is None:
            return ""
        for line in (await process_table()).splitlines():
            pid_text, _, cmd = line.strip().partition(" ")
            if pid_text == str(pid):
                return f"PID {pid}：{cmd.strip()[:160]}"
        return f"PID {pid}"
    except Exception:  # noqa: BLE001 — 诊断信息缺失不改变失败本身
        return ""


def listener_pid_from_netstat(output: str, port: int) -> Optional[int]:
    """从 ``netstat -ano`` 输出里取 loopback/任意地址上该端口的监听进程。"""
    suffix = f":{port}"
    for line in output.splitlines():
        fields = line.split()
        if len(fields) < 5 or fields[0].upper() != "TCP":
            continue
        if not fields[1].endswith(suffix) or fields[3].upper() != "LISTENING":
            continue
        try:
            return int(fields[4])
        except ValueError:
            continue
    return None


async def terminate_process_trees(pids: List[int]) -> None:
    """Windows 没有 SIGTERM；结束进程时连子进程树一起结束，MCP launcher 的
    子服务才不会变成下一次启动要清理的孤儿。"""
    for pid in pids:
        proc = await asyncio.create_subprocess_exec(
            "taskkill.exe",
            "/PID",
            str(pid),
            "/T",
            "/F",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            **no_window_kwargs(),
        )
        await proc.wait()


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def reap_stale_sidecars() -> None:
    """启动期一次性清掉上次会话遗留的孤儿 sidecar，再拉本会话自己的。

    两轮扫描：孤儿 MCP launcher 被 SIGTERM 时可能正好重拉子进程，第二轮兜住。
    结束后等当前品牌的 runner 端口释放，保证随后的自拉 runner 能绑定成功。
    """
    root = packaged_install_root()
    if not root:
        return
    reaped = 0
    for _attempt in range(2):
        try:
            table = await process_table()
        except Exception as exc:  # noqa: BLE001 — 清理失败只降级告警，不阻断启动
            logger.warning("stale_sidecar_scan_failed", error=str(exc))
            return
        victims = find_stale_sidecar_pids(
            table, root_marker=root, my_pid=os.getpid(), fold_case=os.name == "nt"
        )
        if not victims:
            break
        logger.warning("stale_sidecars_found", pids=victims, attempt=_attempt + 1)
        if os.name == "nt":
            await terminate_process_trees(victims)
            reaped += len(victims)
            continue
        for pid in victims:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and any(_pid_alive(p) for p in victims):
            await asyncio.sleep(0.2)
        for pid in victims:
            if _pid_alive(pid):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.kill(pid, signal.SIGKILL)
        reaped += len(victims)
    if reaped and settings.sandbox.provider == "script_runner":
        runner_port = readiness.script_runner_port()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and await readiness.tcp_port_ready(
            "127.0.0.1", runner_port
        ):
            await asyncio.sleep(0.2)
        logger.info("stale_sidecars_reaped", count=reaped)
