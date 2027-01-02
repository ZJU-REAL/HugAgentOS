"""Start a command's process and stop it with everything it started, on every platform."""

import asyncio
import os
import signal
import subprocess
from typing import Any, Dict, Optional

try:
    import resource
except ImportError:  # Windows does not provide the POSIX resource module.
    resource = None  # type: ignore[assignment]


async def spawn_subprocess(
    cmd: list, *, cwd: str, env: Dict[str, str], sandbox_launch, files, nproc_limit, native_group
):
    """Start one command with its limits, under the confinement the backend asked for."""
    if sandbox_launch is not None:
        cmd = [*sandbox_launch.argv_prefix, *cmd]
        env = {**env, **sandbox_launch.env}
        if sandbox_launch.spawn_plan is not None:
            return await spawn_with_sandbox_plan(
                sandbox_launch.spawn_plan, cmd, cwd=cwd, env=env, files=files
            )

    def _set_limits():
        # Keep the post-fork callback minimal: non-async-safe Python work in a
        # multi-threaded server's preexec_fn can deadlock before exec().
        resource.setrlimit(resource.RLIMIT_NPROC, (nproc_limit, nproc_limit))

    stdin_file, stdout_file, stderr_file = files
    options: Dict[str, Any] = {
        "stdin": stdin_file,
        "stdout": stdout_file,
        "stderr": stderr_file,
        "cwd": cwd,
        "env": env,
    }
    if os.name == "nt":
        # 桌面本机模式：服务自身没有控制台，被执行的命令若不显式禁用，会为每次
        # 执行新开一个黑色 cmd 窗口。
        options["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        )
    else:
        # Host-local quick installs intentionally pass no preexec_fn at all.
        options["preexec_fn"] = _set_limits if nproc_limit is not None else None
        # Give every execution its own process group for descendant cleanup.
        options["start_new_session"] = True

    if native_group:
        from .native_group import NativeGroupProcess, lifetime_command

        cmd, lifetime_confined = lifetime_command(
            cmd, sandbox_launch.argv_prefix if sandbox_launch is not None else ()
        )
        return NativeGroupProcess(
            subprocess.Popen(cmd, **options), lifetime_confined=lifetime_confined
        )
    return await asyncio.create_subprocess_exec(*cmd, **options)


async def spawn_with_sandbox_plan(plan: Dict[str, Any], cmd: list, *, cwd, env, files):
    """Start a command under the Windows sandbox plan the backend decided on.

    A plan we cannot apply is an error, never a reason to run the command unconfined. The
    import is local because the Docker image ships without ``oslayer`` and never gets a plan.
    """
    from core.workspace.sandbox.oslayer.windows_runtime import spawn_confined

    stdin_file, stdout_file, stderr_file = files
    return await spawn_confined(
        plan,
        cmd,
        cwd=cwd,
        env=env,
        stdin=stdin_file.fileno(),
        stdout=stdout_file.fileno(),
        stderr=stderr_file.fileno(),
    )


def subprocess_nproc_limit(cmd: list) -> Optional[int]:
    """The child process limit that is safe for the deployment profile.

    Linux accounts ``RLIMIT_NPROC`` against the real UID, not the process tree. The no-Docker
    profile shares its UID with everything the user runs, so a limit there stops bash from
    forking once their *total* reaches it. Docker has its own UID namespace plus a cgroup
    ``pids_limit``, so the defence in depth stays there.
    """
    if resource is None or os.name == "nt":
        return None
    if os.getenv("DEPLOY_PROFILE", "").strip().lower() == "local":
        return None

    # RLIMIT_AS stays unset: mmap-ing the shared objects of lxml/numpy needs lots of address space
    # ("failed to map segment from shared object"). So does RLIMIT_FSIZE: .NET startup would
    # trigger SIGXFSZ. Disk usage is bounded by the container's tmpfs size and mem_limit.
    return 128 if cmd and cmd[0] in {"node", "bash"} else 64


async def terminate_process_group(proc: Optional[Any]) -> None:
    """Kill and reap one execution process together with all descendants.

    ``proc`` is an asyncio child or the token-backed Windows process; only their common
    ``pid`` / ``returncode`` / ``kill`` / ``wait`` are used.
    """
    if proc is None:
        return
    if hasattr(proc, "group_stopped"):
        proc.kill()  # Exact unreaped group pin; never signal a recyclable numeric PID.
        await proc.wait()
        return
    if os.name == "nt":
        await _terminate_windows_tree(proc)
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        _kill(proc)
    if proc.returncode is None:
        await wait_for_process_exit(proc)


async def _terminate_windows_tree(proc: Any) -> None:
    # Once the leader has exited Windows may immediately recycle its PID;
    # taskkill on that stale PID could target an unrelated process. Timeout
    # and cancellation reach this branch while the leader is still alive.
    if proc.returncode is not None:
        return
    try:
        await asyncio.to_thread(
            subprocess.run,
            ["taskkill.exe", "/PID", str(proc.pid), "/T", "/F"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        _kill(proc)
    if proc.returncode is None:
        try:
            await asyncio.wait_for(proc.wait(), timeout=2)
        except asyncio.TimeoutError:
            _kill(proc)
            await proc.wait()


def _kill(proc: Any) -> None:
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass


async def wait_for_process_exit(proc: Any) -> int:
    """Wait until asyncio's child watcher has reaped the subprocess.

    ``Process.wait()`` can hang on some local runtimes when a very short-lived shell exits
    between waiter registration and the transport callback. Polling the return code avoids
    that without our own ``waitpid``.
    """
    while proc.returncode is None:
        await asyncio.sleep(0.02)
    return proc.returncode
