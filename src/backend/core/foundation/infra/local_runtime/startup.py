"""No-Docker local profile: in-process supervision of the MCP + sandbox sidecars.

In the compose deployment the MCP servers run in the dedicated ``mcp`` container
and the code-execution sidecar runs in ``script-runner``. The local/quick-install
profile has neither, so on startup we spawn both as **child subprocesses** bound to
loopback, and reap them on shutdown. Only active when ``DEPLOY_PROFILE=local``.

- MCP launcher: ``python -m extensions.mcp_servers._launcher``, which self-supervises one
  streamable-http server per port, reached at ``127.0.0.1:<port>`` (``MCP_HOST=127.0.0.1``).
- Script runner: the ``core/workspace/sandbox/runner`` FastAPI app on the loopback port
  configured by ``SANDBOX_RUNNER_URL``, a pure host subprocess executor.

These sidecars are part of the local product's readiness contract: on failure the API
lifespan aborts instead of reporting a misleading healthy desktop service with missing tools.
"""

from __future__ import annotations

import asyncio
import os
import sys

from core.foundation.config.settings import settings
from core.foundation.infra.constants import SANDBOX_RUNNER_TOKEN_ENV
from core.foundation.infra.local_runtime import processes, readiness, runner_auth
from core.foundation.infra.local_runtime.supervisor import supervisor
from core.foundation.infra.logging import get_logger
from extensions.mcp_servers._ports import PORTS, package_name

logger = get_logger(__name__)

# These back the three plugins installed on the first zero-state boot. Deliberately
# independent from ``_ports.PORTS``: if a CE packaging overlay drops one registration
# (it happened to site_publish), startup must fail visibly instead of omitting the tool.
_REQUIRED_PLUGIN_MCP_TOOLS = {
    "automation_task": "list_scheduled_tasks",
    "skill_manager": "list_skills",
    "site_publish": "publish_site",
}


def cloud_serves_tools() -> bool:
    """混合模式（桌面壳注入了桥接密钥）下，工具全部来自云端 capability manifest：
    本机执行面只负责本地项目的代码执行，不运行任何内置 MCP。"""
    from core.foundation.harness.registry.host_runtime import requires_remote_execution

    return requires_remote_execution()


async def _verify_required_plugin_tools(ports: dict[str, int]) -> None:
    """Assert that every default plugin MCP exposes its contract tool."""
    missing_registrations = set(_REQUIRED_PLUGIN_MCP_TOOLS) - set(ports)
    if missing_registrations:
        raise RuntimeError("默认插件缺少 MCP 端口注册：" + ", ".join(sorted(missing_registrations)))

    async def _verify(server_id: str, expected_tool: str) -> None:
        names = await readiness.list_mcp_tool_names(server_id, ports[server_id])
        if expected_tool not in names:
            raise RuntimeError(f"MCP {server_id} 已监听但缺少必需工具 {expected_tool}")

    await asyncio.gather(
        *(
            _verify(server_id, expected_tool)
            for server_id, expected_tool in _REQUIRED_PLUGIN_MCP_TOOLS.items()
        )
    )


async def _start_script_runner(py: str) -> None:
    """Code-execution sidecar — host subprocess executor on the branded loopback
    port from SANDBOX_RUNNER_URL. Only started when script_runner is the selected
    provider (default)."""
    if settings.sandbox.provider != "script_runner":
        return
    # 本机形态下 sidecar 监听的是回环口，同机任何进程都够得着——包括刚被 OS 沙箱
    # 关起来的那条命令（回环在沙箱里依然可达）。没有这个密钥，它再调一次 /processes/start
    # 就能拿到一个不带任何约束的子进程，等于从自己所在的沙箱里走出来。密钥经环境变量
    # 交给 sidecar，用户命令那一侧用的是白名单 env，拿不到它。
    os.environ[SANDBOX_RUNNER_TOKEN_ENV] = runner_auth.ensure_token()
    runner_port = readiness.script_runner_port()
    # 清理后目标端口仍有监听者 → 是外部程序在占用。若照常 spawn，自拉的 runner 会绑定
    # 失败退出，而下面的端口就绪检查会把占用者的应答当作启动成功——执行面被静默接到
    # 失控进程上。宁可启动失败并说清原因。
    if await readiness.tcp_port_ready("127.0.0.1", runner_port):
        owner = await processes.describe_port_owner(runner_port)
        await supervisor.stop()
        raise RuntimeError(
            f"{runner_port} 端口已被其它程序占用（{owner or '占用者未知'}），"
            "无法启动本机代码执行服务——请退出占用该端口的程序后重启客户端"
        )
    argv = [py, "-m", "uvicorn", "core.workspace.sandbox.runner.server:app"]
    argv += ["--host", "127.0.0.1", "--port", str(runner_port), "--log-level", "warning"]
    runner = await supervisor.spawn("script_runner", argv)
    if runner is None:
        await supervisor.stop()
        raise RuntimeError("无法启动本机代码执行服务")
    # 绑定失败时进程会立刻退出，但 spawn 只看拉起瞬间；显式等端口就绪，让问题在启动期
    # 暴露，而不是等到用户第一次执行命令。
    runner_deadline = asyncio.get_event_loop().time() + readiness.ready_timeout_seconds()
    # Wait for an HTTP response before closing the probe. A bare connect-and-close
    # can abort Windows AcceptEx and leave the new runner unable to accept.
    while not await readiness.http_port_ready("127.0.0.1", runner_port):
        if runner.returncode is not None:
            await supervisor.stop()
            raise RuntimeError(
                f"本机代码执行服务启动即退出（exit={runner.returncode}）——"
                "多为运行环境/依赖问题，请把安装日志末尾的报错反馈"
            )
        if asyncio.get_event_loop().time() > runner_deadline:
            await supervisor.stop()
            raise RuntimeError(
                f"本机代码执行服务未就绪（127.0.0.1:{runner_port}）——" "端口可能被其它程序占用"
            )
        # The whole server waits here before it opens its port.
        await asyncio.sleep(0.05)


async def start_local_sidecars() -> None:
    """Spawn the script_runner sidecar, plus the MCP launcher for local-only installs."""
    if not settings.deploy.is_local:
        return
    supervisor.shutting_down = False
    py = sys.executable or "python"

    if cloud_serves_tools():
        # 壳孵化的执行面（混合模式）由壳按安装根回收整棵进程树，不用在这里清孤儿。
        await _start_script_runner(py)
        supervisor.start_watchdog()
        logger.info(
            "local_sidecars_ready",
            mode="cloud_tools",
            sidecars=[label for label, _ in supervisor.procs],
        )
        return

    # 独立本机形态没有壳，服务非正常退出后遗留的子进程只能在这里扫。先清孤儿，避免下面的
    # 端口就绪检查把它当作自己拉起的进程「收养」（孤儿跑旧代码 + macOS TCC 归因已断裂）。
    await processes.reap_stale_sidecars()

    from extensions.mcp_servers._launcher import PORTS as launcher_ports

    launchable_ports = {
        server_id: port
        for server_id, port in PORTS.items()
        if launcher_ports.get(package_name(server_id)) == port
    }
    missing_required = set(_REQUIRED_PLUGIN_MCP_TOOLS) - set(launchable_ports)
    if missing_required:
        raise RuntimeError(
            "默认插件 MCP 未进入本地启动清单：" + ", ".join(sorted(missing_required))
        )

    # 1) MCP launcher — one streamable-http server per port, self-supervised.
    launcher = await supervisor.spawn(
        "mcp_launcher", [py, "-m", "extensions.mcp_servers._launcher"]
    )
    if launcher is None:
        raise RuntimeError("无法启动 MCP 服务管理进程")

    await _start_script_runner(py)

    # Hold uvicorn's lifespan (and so the /health the desktop shell reads) until the
    # sidecars behind the advertised default plugins are genuinely usable.
    try:
        await readiness.wait_for_mcp_ports(
            launcher, launchable_ports, timeout=readiness.ready_timeout_seconds()
        )
        await _verify_required_plugin_tools(launchable_ports)
        logger.info(
            "local_mcp_sidecars_ready",
            servers=len(launchable_ports),
            required_plugins=sorted(_REQUIRED_PLUGIN_MCP_TOOLS),
        )
    except BaseException:
        await supervisor.stop()
        raise

    supervisor.start_watchdog()
